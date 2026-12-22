"""Group extraction: one shared window, one job per saved search.

The group is deliberately thin: it stores the shared window/settings and is the
id its jobs point at. Status, counts and rows are always derived from those
jobs, so a group can never claim more than its runs actually did.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, group_merge, s3, signing
from app.database import get_db
from app.deps import get_current_user
from app.models import ExtractionGroup, IndexTarget, Job, Last9Credential, User
from app.routers.jobs import (
    MAX_BATCH_ITEMS,
    _DOWNLOADABLE,
    _new_job_row,
    _resolve_batch_plans,
    _to_out,
)
from app.schemas import (
    GroupCreate,
    GroupDetail,
    GroupRerun,
    GroupStatus,
    GroupSummary,
    GroupUpdate,
)

router = APIRouter(prefix="/groups", tags=["groups"])
public_router = APIRouter(prefix="/groups", tags=["groups"])

ACTIVE_STATUSES = ("queued", "running", "paused")


def _group_status(jobs: list[Job]) -> GroupStatus:
    statuses = [job.status for job in jobs]
    if any(s in ("running", "paused") for s in statuses):
        return "running"
    if any(s == "queued" for s in statuses):
        return "queued"
    if statuses and all(s == "failed" for s in statuses):
        return "failed"
    if statuses and all(s == "canceled" for s in statuses):
        return "canceled"
    if any(s in ("failed", "canceled") for s in statuses):
        return "partial"
    return "completed"


def _summary(group: ExtractionGroup, jobs: list[Job]) -> GroupSummary:
    merge_output = bool(getattr(group, "merge_output", False))
    merged_ready = (
        merge_output
        and bool(jobs)
        and not any(j.status in ACTIVE_STATUSES for j in jobs)
        and any(j.output_file_path for j in jobs)
    )
    return GroupSummary(
        id=group.id,
        name=group.name,
        status=_group_status(jobs),
        created_by=group.created_by,
        created_at=group.created_at,
        start_epoch=group.start_epoch,
        end_epoch=group.end_epoch,
        chunk_hours=group.chunk_hours,
        id_batch_size=group.id_batch_size,
        output_format=group.output_format,
        is_preview=bool(group.is_preview),
        merge_output=merge_output,
        merged_url=signing.make_group_download_url(group.id) if merged_ready else None,
        parent_group_id=group.parent_group_id,
        total_jobs=len(jobs),
        completed=sum(1 for job in jobs if job.status == "completed"),
        failed=sum(1 for job in jobs if job.status == "failed"),
        canceled=sum(1 for job in jobs if job.status == "canceled"),
        running=sum(1 for job in jobs if job.status in ("running", "paused")),
        queued=sum(1 for job in jobs if job.status == "queued"),
        rows_written=sum(int(job.rows_written or 0) for job in jobs),
    )


def _jobs_for(db: Session, group_id: int) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.group_id == group_id).order_by(Job.id)))


def _detail(db: Session, group: ExtractionGroup) -> GroupDetail:
    jobs = _jobs_for(db, group.id)
    cred_ids = {job.credential_id for job in jobs}
    labels: dict[int, str] = {}
    if cred_ids:
        labels = dict(
            db.execute(
                select(Last9Credential.id, Last9Credential.label).where(
                    Last9Credential.id.in_(cred_ids)
                )
            ).all()
        )
    return GroupDetail(
        **_summary(group, jobs).model_dump(),
        # Only a job that has reached a downloadable state can have an output
        # file on disk. Queued/running jobs used to stat five paths each on every
        # 4-second poll, against the volume that also hosts pgdata.
        jobs=[
            _to_out(
                job,
                credential_label=labels.get(job.credential_id),
                check_files=job.status in _DOWNLOADABLE,
            )
            for job in jobs
        ],
    )


def _get_or_404(db: Session, group_id: int) -> ExtractionGroup:
    group = db.get(ExtractionGroup, group_id)
    if group is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "group not found")
    return group


def _resolve_sources(db: Session, jobs: list[Job]) -> list[tuple[Job, int]]:
    """Pin each job to an index and credential that still exist, or 422.

    Re-running a historical job is only safe while its source is still there;
    the alternative is a queued job that fails a minute later with an opaque
    reference error.

    Looked up in two queries rather than one or two per job: a ten-search group
    used to cost ~20 round trips before anything was queued.
    """
    index_ids: set[int] = set()
    for job in jobs:
        for iid in job.index_target_ids or [job.index_target_id]:
            if iid:
                index_ids.add(iid)
    indexes = {
        idx.id: idx
        for idx in db.execute(
            select(IndexTarget).where(IndexTarget.id.in_(index_ids))
        ).scalars()
    }
    credential_ids = {job.credential_id for job in jobs if job.credential_id}
    credential_ids |= {idx.credential_id for idx in indexes.values() if idx.credential_id}
    credentials = set(
        db.execute(
            select(Last9Credential.id).where(Last9Credential.id.in_(credential_ids))
        ).scalars()
    )

    plans: list[tuple[Job, int]] = []
    for job in jobs:
        label = (job.filter_spec or {}).get("label") or f"job {job.id}"
        job_index_ids = job.index_target_ids or [job.index_target_id]
        if any(indexes.get(iid) is None for iid in job_index_ids):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"index for {label} no longer exists",
            )
        idx = indexes[job_index_ids[0]]
        # Prefer the index target's current credential: a job saved before a
        # credential swap still carries the old id, but the source profile is
        # the authority on which connection can query it.
        credential_id = idx.credential_id if idx.credential_id in credentials else job.credential_id
        if credential_id is None or credential_id not in credentials:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"credential for {label} no longer exists",
            )
        plans.append((job, credential_id))
    return plans


def _launch(
    db: Session,
    *,
    group: ExtractionGroup,
    pairs: list[tuple[Job, Job]],
    user: User,
    action: str,
    source_group_id: int,
    extra: dict | None = None,
) -> GroupDetail:
    """Audit, queue and dispatch a freshly created group in one place.

    Shared by retry and re-run so both record the same audit trail and use the
    same outbox-first dispatch order. `pairs` is (source job, clone).
    """
    audit.record(
        db,
        action,
        "group",
        group.id,
        {"from_group": source_group_id, "jobs": len(pairs), **(extra or {})},
        user_id=user.email,
    )
    for source, clone in pairs:
        audit.record(
            db,
            action,
            "job",
            clone.id,
            {"from_job": source.id, "group_id": group.id},
            user_id=user.email,
        )
    from app.outbox import enqueue as enqueue_dispatch

    # Capture the ids before the commit expires the instances: dispatch only
    # needs the id, so refreshing every clone afterwards was N wasted queries.
    clone_ids = [clone.id for _source, clone in pairs]
    for clone_id in clone_ids:
        enqueue_dispatch(db, clone_id)
    db.commit()
    db.refresh(group)

    from app.tasks_client import dispatch_job

    for clone_id in clone_ids:
        dispatch_job(clone_id)
    return _detail(db, group)


@router.get("", response_model=list[GroupSummary])
def list_groups(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[GroupSummary]:
    groups = (
        db.query(ExtractionGroup)
        .order_by(ExtractionGroup.created_at.desc(), ExtractionGroup.id.desc())
        .limit(limit)
        .all()
    )
    if not groups:
        return []
    jobs = list(
        db.scalars(select(Job).where(Job.group_id.in_([group.id for group in groups])))
    )
    by_group: dict[int, list[Job]] = {}
    for job in jobs:
        by_group.setdefault(job.group_id or 0, []).append(job)
    return [_summary(group, by_group.get(group.id, [])) for group in groups]


@router.get("/{group_id}", response_model=GroupDetail)
def get_group(group_id: int, db: Session = Depends(get_db)) -> GroupDetail:
    return _detail(db, _get_or_404(db, group_id))


@router.patch("/{group_id}", response_model=GroupDetail)
def update_group(
    group_id: int,
    body: GroupUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> GroupDetail:
    """Allow turning the merged output on for an existing group."""
    group = _get_or_404(db, group_id)
    if body.merge_output is not None:
        group.merge_output = bool(body.merge_output)
        audit.record(
            db,
            "update",
            "group",
            group.id,
            {"merge_output": group.merge_output},
            user_id=user.email,
        )
        db.commit()
        db.refresh(group)
    return _detail(db, group)


@router.post("", response_model=GroupDetail, status_code=status.HTTP_201_CREATED)
def create_group(
    body: GroupCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> GroupDetail:
    if not body.items:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "select at least one saved search"
        )
    if len(body.items) > MAX_BATCH_ITEMS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"at most {MAX_BATCH_ITEMS} searches per group",
        )
    if body.end_epoch <= body.start_epoch:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "end must be after start")

    # Everything is validated before the group or any job exists, so a bad
    # source never leaves a half-created group behind.
    plans = _resolve_batch_plans(db, body.items, created_by=user.email)

    name = body.name.strip() or (
        f"Group · {len(plans)} search{'' if len(plans) == 1 else 'es'} · "
        f"{datetime.now(UTC):%d %b %Y %H:%M} UTC"
    )
    group = ExtractionGroup(
        name=name[:160],
        created_by=user.email,
        start_epoch=body.start_epoch,
        end_epoch=body.end_epoch,
        chunk_hours=body.chunk_hours,
        id_batch_size=body.id_batch_size,
        output_format=body.output_format,
        is_preview=body.is_preview,
        merge_output=bool(body.merge_output),
    )
    db.add(group)
    db.flush()

    jobs = [
        _new_job_row(
            credential_id=credential_id,
            index_target_id=index_target_ids[0],
            index_target_ids=index_target_ids,
            region_code=region_code,
            start_epoch=body.start_epoch,
            end_epoch=body.end_epoch,
            chunk_hours=body.chunk_hours,
            id_batch_size=body.id_batch_size,
            phrases=list(tpl.phrases),
            ids=list(tpl.ids),
            exact_phrases=list(tpl.exact_phrases),
            exclude_phrases=list(tpl.exclude_phrases),
            exclude_exact_phrases=list(tpl.exclude_exact_phrases),
            message_types=list(tpl.message_types),
            output_format=body.output_format,
            is_preview=body.is_preview,
            aggregation=agg,
            label=tpl.name,
            customer=tpl.customer or "",
            s3_profile_id=s3_profile.id if s3_profile else None,
            s3_destination=s3.destination_snapshot(s3_profile),
            created_by=user.email,
            group_id=group.id,
        )
        for tpl, agg, credential_id, index_target_ids, region_code, s3_profile in plans
    ]
    db.add_all(jobs)
    db.flush()

    audit.record(
        db,
        "create",
        "group",
        group.id,
        {"name": group.name, "jobs": len(jobs)},
        user_id=user.email,
    )
    for job in jobs:
        audit.record(
            db,
            "create",
            "job",
            job.id,
            {"group_id": group.id, "label": (job.filter_spec or {}).get("label")},
            user_id=user.email,
        )
    from app.outbox import enqueue as enqueue_dispatch

    for job in jobs:
        enqueue_dispatch(db, job.id)
    db.commit()
    db.refresh(group)
    for job in jobs:
        db.refresh(job)

    from app.tasks_client import dispatch_job  # local: keeps this router import-light

    for job in jobs:
        dispatch_job(job.id)
    return _detail(db, group)


@router.post("/{group_id}/cancel", response_model=GroupDetail)
def cancel_group(
    group_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> GroupDetail:
    group = _get_or_404(db, group_id)
    canceled = 0
    for job in _jobs_for(db, group.id):
        if job.status not in ACTIVE_STATUSES:
            continue
        job.status = "canceled"
        audit.record(db, "cancel", "job", job.id, {"group_id": group.id}, user_id=user.email)
        canceled += 1
    audit.record(
        db,
        "cancel",
        "group",
        group.id,
        {"jobs": canceled},
        user_id=user.email,
    )
    db.commit()
    db.refresh(group)
    return _detail(db, group)


@router.post("/{group_id}/retry", response_model=GroupDetail, status_code=status.HTTP_201_CREATED)
def retry_group(
    group_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> GroupDetail:
    """Re-run the failed/canceled jobs as a new group with the same settings.

    A new group rather than reusing this one: the original failures stay in the
    history, and the retry has its own progress and parent link.
    """
    group = _get_or_404(db, group_id)
    failed = [
        job for job in _jobs_for(db, group.id) if job.status in ("failed", "canceled")
    ]
    if not failed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "this group has no failed or canceled jobs to retry",
        )

    plans = _resolve_sources(db, failed)

    retry = ExtractionGroup(
        name=f"{group.name} (retry)"[:160],
        created_by=user.email,
        start_epoch=group.start_epoch,
        end_epoch=group.end_epoch,
        chunk_hours=group.chunk_hours,
        id_batch_size=group.id_batch_size,
        output_format=group.output_format,
        is_preview=group.is_preview,
        merge_output=bool(getattr(group, "merge_output", False)),
        parent_group_id=group.id,
    )
    db.add(retry)
    db.flush()

    clones = [
        Job(
            status="queued",
            region_code=job.region_code,
            index_target_id=job.index_target_id,
            index_target_ids=job.index_target_ids or [job.index_target_id],
            credential_id=credential_id,
            start_epoch=job.start_epoch,
            end_epoch=job.end_epoch,
            chunk_hours=job.chunk_hours,
            id_batch_size=job.id_batch_size,
            filter_spec=job.filter_spec,
            output_format=job.output_format,
            is_preview=job.is_preview,
            s3_profile_id=job.s3_profile_id,
            s3_destination=job.s3_destination,
            created_by=user.email,
            group_id=retry.id,
        )
        for job, credential_id in plans
    ]
    db.add_all(clones)
    db.flush()

    return _launch(
        db,
        group=retry,
        pairs=list(zip([job for job, _cred in plans], clones, strict=True)),
        user=user,
        action="retry",
        source_group_id=group.id,
    )


@router.post("/{group_id}/rerun", response_model=GroupDetail, status_code=status.HTTP_201_CREATED)
def rerun_group(
    group_id: int,
    body: GroupRerun | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> GroupDetail:
    """Re-run this group's searches under edited settings, as a new group.

    Unlike retry it does not care whether the original jobs succeeded: the
    point is repeating a run over a different window or with different
    settings. The original group, its files and its job history stay intact,
    and the new group points back at it.
    """
    body = body or GroupRerun()
    group = _get_or_404(db, group_id)
    all_jobs = _jobs_for(db, group.id)
    if not all_jobs:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "this group has no jobs to re-run"
        )

    if body.job_ids is None:
        selected = all_jobs
    else:
        by_id = {job.id: job for job in all_jobs}
        unknown = [job_id for job_id in body.job_ids if job_id not in by_id]
        if unknown:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"job(s) {', '.join(str(i) for i in unknown)} are not in this group",
            )
        wanted = set(body.job_ids)
        selected = [job for job in all_jobs if job.id in wanted]
    if not selected:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "select at least one search to re-run"
        )
    if len(selected) > MAX_BATCH_ITEMS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"at most {MAX_BATCH_ITEMS} searches per group",
        )

    start_epoch = group.start_epoch if body.start_epoch is None else body.start_epoch
    end_epoch = group.end_epoch if body.end_epoch is None else body.end_epoch
    if end_epoch <= start_epoch:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "end must be after start")

    chunk_hours = group.chunk_hours if body.chunk_hours is None else body.chunk_hours
    id_batch_size = group.id_batch_size if body.id_batch_size is None else body.id_batch_size
    if chunk_hours < 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "chunk hours must be at least 1")
    if id_batch_size < 1:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "ID batch size must be at least 1"
        )
    output_format = group.output_format if body.output_format is None else body.output_format
    is_preview = group.is_preview if body.is_preview is None else body.is_preview
    merge_output = (
        bool(getattr(group, "merge_output", False))
        if body.merge_output is None
        else bool(body.merge_output)
    )
    name = (body.name or "").strip() or f"{group.name} (re-run)"

    plans = _resolve_sources(db, selected)

    rerun = ExtractionGroup(
        name=name[:160],
        created_by=user.email,
        start_epoch=start_epoch,
        end_epoch=end_epoch,
        chunk_hours=chunk_hours,
        id_batch_size=id_batch_size,
        output_format=output_format,
        is_preview=is_preview,
        merge_output=merge_output,
        parent_group_id=group.id,
    )
    db.add(rerun)
    db.flush()

    clones = [
        Job(
            status="queued",
            region_code=job.region_code,
            index_target_id=job.index_target_id,
            index_target_ids=job.index_target_ids or [job.index_target_id],
            credential_id=credential_id,
            start_epoch=start_epoch,
            end_epoch=end_epoch,
            chunk_hours=chunk_hours,
            id_batch_size=id_batch_size,
            filter_spec=job.filter_spec,
            output_format=output_format,
            is_preview=is_preview,
            s3_profile_id=job.s3_profile_id,
            s3_destination=job.s3_destination,
            created_by=user.email,
            group_id=rerun.id,
        )
        for job, credential_id in plans
    ]
    db.add_all(clones)
    db.flush()

    return _launch(
        db,
        group=rerun,
        pairs=list(zip([job for job, _cred in plans], clones, strict=True)),
        user=user,
        action="rerun",
        source_group_id=group.id,
        extra={
            "window": [start_epoch, end_epoch],
            "chunk_hours": chunk_hours,
            "id_batch_size": id_batch_size,
            "output_format": output_format,
        },
    )


@public_router.get("/{group_id}/merged-download", response_model=None)
def merged_download(
    group_id: int,
    exp: int,
    sig: str,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream all available per-search outputs of a merged group as one file."""
    if not signing.verify_group_download(group_id, exp, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid or expired link")
    group = _get_or_404(db, group_id)
    if not bool(getattr(group, "merge_output", False)):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "merged output is not enabled for this group"
        )
    jobs = _jobs_for(db, group.id)
    if any(job.status in ACTIVE_STATUSES for job in jobs):
        raise HTTPException(status.HTTP_409_CONFLICT, "group is still running")
    paths = [
        job.output_file_path
        for job in jobs
        if job.output_file_path and os.path.exists(job.output_file_path)
    ]
    if not paths:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "no completed job outputs to merge"
        )
    fmt = "jsonl" if group.output_format == "jsonl" else "csv"
    filename = group_merge.merged_filename(group, fmt)
    return StreamingResponse(
        group_merge.iter_merged_group(paths, fmt),
        media_type="application/x-ndjson" if fmt == "jsonl" else "text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
