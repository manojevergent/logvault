"""Helpers for selecting one or more IndexTargets in a single region.

A job/saved search/schedule stores ``index_target_id`` (the first/primary
target, kept for older readers) plus ``index_target_ids`` (the full ordered
selection). All selected targets must belong to the same region; a single job
uses one Last9 credential, so targets may not point at different credentials.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IndexTarget


def ordered_index_ids(index_target_ids: list[int] | None, index_target_id: int | None) -> list[int]:
    raw = list(index_target_ids or [])
    if not raw and index_target_id is not None:
        raw = [index_target_id]
    out: list[int] = []
    for value in raw:
        if value not in out:
            out.append(value)
    return out


def resolve_index_targets(
    db: Session,
    index_target_ids: list[int] | None,
    index_target_id: int | None = None,
) -> list[IndexTarget]:
    """Load and validate a same-region selection. Raises HTTP 422 on bad input."""
    ids = ordered_index_ids(index_target_ids, index_target_id)
    if not ids:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "select at least one index target"
        )
    rows = list(db.scalars(select(IndexTarget).where(IndexTarget.id.in_(ids))).all())
    by_id = {idx.id: idx for idx in rows}
    missing = [str(i) for i in ids if i not in by_id]
    if missing:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"index no longer exists: {', '.join(missing)}",
        )
    ordered = [by_id[i] for i in ids]
    regions = {idx.region_code for idx in ordered}
    if len(regions) > 1:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "selected indexes must be in the same region",
        )
    credentials = {idx.credential_id for idx in ordered if idx.credential_id is not None}
    if len(credentials) > 1:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "selected indexes use different credentials; pick indexes from the same Last9 connection",
        )
    return ordered


def selection_ids(selection: list[IndexTarget]) -> list[int]:
    return [idx.id for idx in selection]
