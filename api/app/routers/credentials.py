"""Credentials CRUD + test-connection.

Refresh tokens are encrypted at rest and never returned. test-connection
validates the credential against Last9 and caches the resulting access token.
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit, crypto, last9_config
from app.database import get_db
from app.deps import require_admin
from app.last9_oauth import refresh_access_token, token_status
from app.models import FilterTemplate, IndexTarget, Last9Credential, Schedule, User
from app.schemas import (
    CredentialCreate,
    CredentialOut,
    CredentialUpdate,
    TestConnectionResult,
)

router = APIRouter(prefix="/credentials", tags=["credentials"])


def _to_out(c: Last9Credential) -> CredentialOut:
    return CredentialOut(
        id=c.id,
        label=c.label,
        org_slug=c.org_slug,
        owner_scope=c.owner_scope,
        created_by=c.created_by,
        created_at=c.created_at,
        refresh_token_preview=f"••••{c.refresh_token_last4}",
        access_token_expires_at=c.access_token_expires_at,
        token_status=token_status(c.access_token_expires_at),
    )


def _get_or_404(db: Session, cred_id: int) -> Last9Credential:
    cred = db.get(Last9Credential, cred_id)
    if cred is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    return cred


@router.post("", response_model=CredentialOut, status_code=status.HTTP_201_CREATED)
def create_credential(
    body: CredentialCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> CredentialOut:
    cred = Last9Credential(
        label=body.label,
        org_slug=body.org_slug,
        encrypted_refresh_token=crypto.encrypt(body.refresh_token),
        refresh_token_last4=body.refresh_token[-4:],
        encrypted_access_token=crypto.encrypt(body.access_token) if body.access_token else None,
        owner_scope=body.owner_scope,
    )
    db.add(cred)
    db.flush()
    audit.record(db, "create", "credential", cred.id, {"label": cred.label}, user_id=user.email)
    db.commit()
    db.refresh(cred)
    return _to_out(cred)


@router.get("", response_model=list[CredentialOut])
def list_credentials(db: Session = Depends(get_db)) -> list[CredentialOut]:
    creds = db.scalars(select(Last9Credential).order_by(Last9Credential.created_at.desc())).all()
    return [_to_out(c) for c in creds]


@router.put("/{cred_id}", response_model=CredentialOut)
def update_credential(
    cred_id: int,
    body: CredentialUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> CredentialOut:
    """Edit a credential in place. Changing the org or replacing the refresh
    token drops the cached access token, so the next request refreshes against
    the new org/token instead of reusing a token minted for the old one."""
    cred = _get_or_404(db, cred_id)
    fields = body.model_dump(exclude_unset=True)
    if "label" in fields:
        label = (fields["label"] or "").strip()
        if not label:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "label is required")
        cred.label = label
    if "org_slug" in fields:
        org_slug = (fields["org_slug"] or "").strip()
        if not org_slug:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "org slug is required")
        if org_slug != cred.org_slug:
            cred.org_slug = org_slug
            cred.encrypted_access_token = None
            cred.access_token_expires_at = None
    if "owner_scope" in fields and fields["owner_scope"]:
        cred.owner_scope = fields["owner_scope"]
    if "refresh_token" in fields and fields["refresh_token"] is not None:
        token = fields["refresh_token"].strip()
        if token:
            cred.encrypted_refresh_token = crypto.encrypt(token)
            cred.refresh_token_last4 = token[-4:]
            cred.encrypted_access_token = None
            cred.access_token_expires_at = None
    audit.record(
        db,
        "update",
        "credential",
        cred.id,
        {"label": cred.label, "org_slug": cred.org_slug},
        user_id=user.email,
    )
    db.commit()
    db.refresh(cred)
    return _to_out(cred)


@router.delete("/{cred_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(
    cred_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    # No FK on these columns, so a delete used to silently orphan whatever
    # pointed at it — the index target kept handing the dead id to the wizard.
    used_by = db.scalars(select(IndexTarget.name).where(IndexTarget.credential_id == cred_id)).all()
    used_searches = db.scalar(
        select(func.count()).select_from(FilterTemplate).where(FilterTemplate.credential_id == cred_id)
    ) or 0
    used_schedules = db.scalar(
        select(func.count()).select_from(Schedule).where(Schedule.credential_id == cred_id)
    ) or 0
    if used_by or used_searches or used_schedules:
        parts: list[str] = []
        if used_by:
            parts.append(f"{len(used_by)} index target(s): {', '.join(used_by)}")
        if used_searches:
            parts.append(f"{used_searches} saved search(es)")
        if used_schedules:
            parts.append(f"{used_schedules} schedule(s)")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "credential is still in use by "
            + "; ".join(parts)
            + " — reassign or delete those first",
        )
    db.delete(_get_or_404(db, cred_id))
    audit.record(db, "delete", "credential", cred_id, user_id=user.email)
    db.commit()


@router.post("/{cred_id}/test", response_model=TestConnectionResult)
def test_connection(cred_id: int, db: Session = Depends(get_db)) -> TestConnectionResult:
    cred = _get_or_404(db, cred_id)
    try:
        result = refresh_access_token(
            crypto.decrypt(cred.encrypted_refresh_token),
            api_base=last9_config.api_base(db),
        )
    except (ValueError, httpx.HTTPError) as exc:
        return TestConnectionResult(ok=False, message=str(exc), token_status="expired")

    # Cache the fresh access token (and rotated refresh token, if any).
    cred.encrypted_access_token = crypto.encrypt(result["access_token"])
    cred.access_token_expires_at = result["expires_at"]
    if result.get("refresh_token"):
        cred.encrypted_refresh_token = crypto.encrypt(result["refresh_token"])
        cred.refresh_token_last4 = result["refresh_token"][-4:]
    db.commit()

    return TestConnectionResult(
        ok=True,
        message="Connection successful",
        token_status=token_status(result["expires_at"]),
        expires_at=result["expires_at"],
    )
