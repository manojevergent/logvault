#!/usr/bin/env python3
"""Copy this instance's Last9 credentials, index targets and saved searches to
another LogVault instance (for example local -> prod) over its API.

Why a script instead of a SQL dump: refresh tokens are encrypted with each
instance's own LAST9_ENCRYPTION_KEY. Copying the credential rows would be
undecryptable (or force sharing the key). This decrypts locally and sends the
tokens to the target API, which re-encrypts them with its own key.

Run it inside the local API container (it needs the local DB and crypto key):

    docker cp scripts/migrate_config_to_prod.py last9_web_app-api-1:/tmp/
    docker exec -i last9_web_app-api-1 python /tmp/migrate_config_to_prod.py \
        --prod-url https://logvault.evergentut.com/api \
        --email noc@evergent.com --password '...' \
        --dry-run

After a clean dry run, repeat without --dry-run.

Matching rules
--------------
- Credentials are matched by label, then org_slug. Existing ones are updated
  in place (label, org_slug, token, scope); missing ones are created.
- Index targets are matched by (name, region_code). Existing ones are updated
  when physical index / credential / description differ; missing ones created.
- Saved searches are matched by name. Existing ones are updated; missing ones
  created.
- Only credentials referenced by an index target or saved search are migrated
  by default (use --all-credentials to include retired ones).
- S3 profiles are matched by name; a missing profile leaves the saved search
  with no S3 destination (local test destinations are usually not reachable
  from prod).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any


def _request(
    method: str,
    url: str,
    token: str | None = None,
    body: Any = None,
    timeout: int = 60,
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return exc.code, parsed
    except urllib.error.URLError as exc:
        return 0, {"error": str(exc.reason)}


def _must(method: str, url: str, token: str | None, body: Any = None) -> Any:
    status, payload = _request(method, url, token, body)
    if status not in (200, 201, 204):
        raise SystemExit(f"ERROR {method} {url} -> HTTP {status}: {json.dumps(payload)[:800]}")
    return payload


def _login(base: str, args) -> str:
    if args.token:
        return args.token
    if not (args.email and args.password):
        raise SystemExit("provide --token, or --email and --password")
    status, body = _request(
        "POST", f"{base}/auth/login", body={"email": args.email, "password": args.password}
    )
    if status != 200:
        raise SystemExit(f"login failed: HTTP {status} {json.dumps(body)[:400]}")
    token = body.get("access_token")
    if not token:
        raise SystemExit("login response did not contain access_token")
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prod-url", required=True, help="Target API base, e.g. https://logvault.evergentut.com/api")
    parser.add_argument("--email", help="Admin email on target")
    parser.add_argument("--password", help="Admin password on target")
    parser.add_argument("--token", help="Bearer token on target; skips login")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without writing")
    parser.add_argument("--all-credentials", action="store_true", help="Include credentials not referenced anywhere")
    parser.add_argument("--skip-credentials", action="store_true", help="Do not touch credentials on target")
    args = parser.parse_args()

    base = args.prod_url.rstrip("/")
    token = _login(base, args)

    # Local database + crypto (must run where the local API app is importable).
    try:
        from app import crypto
        from app.database import SessionLocal
        from app.models import FilterTemplate, IndexTarget, Last9Credential, S3Profile, Schedule
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"run this inside the local API container/code env: {exc}") from exc

    remote_creds = _must("GET", f"{base}/credentials", token)
    remote_indexes = _must("GET", f"{base}/indexes", token)
    remote_templates = _must("GET", f"{base}/templates", token)
    st, remote_s3 = _request("GET", f"{base}/s3-profiles", token)
    remote_s3 = remote_s3 if st == 200 and isinstance(remote_s3, list) else []

    cred_by_label = {c.get("label"): c for c in remote_creds}
    cred_by_org = {c.get("org_slug"): c for c in remote_creds}
    index_by_key = {(i.get("name"), i.get("region_code")): i for i in remote_indexes}
    tpl_by_name = {t.get("name"): t for t in remote_templates}
    s3_by_name = {p.get("name"): p for p in remote_s3}

    db = SessionLocal()
    local_creds = list(db.query(Last9Credential).order_by(Last9Credential.id))
    local_indexes = list(db.query(IndexTarget).order_by(IndexTarget.id))
    local_templates = list(db.query(FilterTemplate).order_by(FilterTemplate.id))
    local_schedules = list(db.query(Schedule).all())
    local_s3 = {s.id: s.name for s in db.query(S3Profile).all()}

    used_cred_ids = {i.credential_id for i in local_indexes if i.credential_id}
    used_cred_ids |= {t.credential_id for t in local_templates if t.credential_id}
    used_cred_ids |= {s.credential_id for s in local_schedules if s.credential_id}

    warnings: list[str] = []
    errors: list[str] = []
    counts = {"creds_created": 0, "creds_updated": 0, "idx_created": 0, "idx_updated": 0,
              "tpl_created": 0, "tpl_updated": 0}

    # 1. Credentials ----------------------------------------------------------
    cred_map: dict[int, int] = {}
    if args.skip_credentials:
        print("[skip] credentials untouched; mapping by label/org against target")
        for c in local_creds:
            target = cred_by_label.get(c.label) or cred_by_org.get(c.org_slug)
            if target:
                cred_map[c.id] = target["id"]
    else:
        for c in local_creds:
            if not args.all_credentials and c.id not in used_cred_ids:
                continue
            payload = {
                "label": c.label,
                "org_slug": c.org_slug,
                "refresh_token": crypto.decrypt(c.encrypted_refresh_token),
                "owner_scope": c.owner_scope,
            }
            existing = cred_by_label.get(c.label) or cred_by_org.get(c.org_slug)
            if existing:
                print(f"[cred update] {c.label} ({c.org_slug}) -> target id {existing['id']}")
                if not args.dry_run:
                    updated = _must("PUT", f"{base}/credentials/{existing['id']}", token, payload)
                    cred_map[c.id] = updated["id"]
                else:
                    cred_map[c.id] = existing["id"]
                counts["creds_updated"] += 1
            else:
                print(f"[cred create] {c.label} ({c.org_slug})")
                if not args.dry_run:
                    created = _must("POST", f"{base}/credentials", token, payload)
                    cred_map[c.id] = created["id"]
                    cred_by_label[created["label"]] = created
                    cred_by_org[created["org_slug"]] = created
                else:
                    # Placeholder so downstream dry-run mapping doesn't warn.
                    cred_map[c.id] = -c.id
                counts["creds_created"] += 1

    def target_cred_id(local_id: int | None) -> int | None:
        if local_id is None:
            return None
        if local_id in cred_map:
            return cred_map[local_id]
        local = next((c for c in local_creds if c.id == local_id), None)
        if local:
            remote = cred_by_label.get(local.label) or cred_by_org.get(local.org_slug)
            if remote:
                return remote["id"]
        warnings.append(f"credential {local_id} has no target match")
        return None

    # 2. Index targets --------------------------------------------------------
    index_map: dict[int, int] = {}
    for idx in local_indexes:
        payload = {
            "name": idx.name,
            "region_code": idx.region_code,
            "physical_index": idx.physical_index or "",
            "description": idx.description or "",
            "credential_id": target_cred_id(idx.credential_id),
        }
        existing = index_by_key.get((idx.name, idx.region_code))
        if existing:
            changes: dict[str, Any] = {}
            if (existing.get("physical_index") or "") != payload["physical_index"]:
                changes["physical_index"] = payload["physical_index"]
            if existing.get("credential_id") != payload["credential_id"]:
                changes["credential_id"] = payload["credential_id"]
            if (existing.get("description") or "") != payload["description"]:
                changes["description"] = payload["description"]
            if changes:
                print(f"[index update] {idx.name} ({idx.region_code}): {', '.join(changes)}")
                if not args.dry_run:
                    updated = _must("PUT", f"{base}/indexes/{existing['id']}", token, changes)
                    index_map[idx.id] = updated["id"]
                    index_by_key[(idx.name, idx.region_code)] = updated
                else:
                    index_map[idx.id] = existing["id"]
                counts["idx_updated"] += 1
            else:
                print(f"[index same] {idx.name} ({idx.region_code})")
                index_map[idx.id] = existing["id"]
        else:
            print(f"[index create] {idx.name} ({idx.region_code})")
            if not args.dry_run:
                created = _must("POST", f"{base}/indexes", token, payload)
                index_map[idx.id] = created["id"]
                index_by_key[(idx.name, idx.region_code)] = created
            else:
                index_map[idx.id] = -idx.id
            counts["idx_created"] += 1

    # 3. Saved searches -------------------------------------------------------
    for tpl in local_templates:
        s3_name = local_s3.get(tpl.s3_profile_id) if tpl.s3_profile_id else None
        s3_id = None
        if s3_name:
            remote_s3_profile = s3_by_name.get(s3_name)
            if remote_s3_profile:
                s3_id = remote_s3_profile["id"]
            else:
                warnings.append(f"{tpl.name}: S3 profile {s3_name!r} not on target (destination cleared)")
        tpl_index_ids = tpl.index_target_ids or (
            [tpl.index_target_id] if tpl.index_target_id else []
        )
        mapped_index_ids = [index_map[i] for i in tpl_index_ids if i in index_map]
        if len(mapped_index_ids) != len(tpl_index_ids):
            warnings.append(f"{tpl.name}: some remembered indexes have no target match")
        payload = {
            "name": tpl.name,
            "phrases": tpl.phrases or [],
            "ids": tpl.ids or [],
            "exact_phrases": tpl.exact_phrases or [],
            "exclude_phrases": tpl.exclude_phrases or [],
            "exclude_exact_phrases": tpl.exclude_exact_phrases or [],
            "message_types": tpl.message_types or [],
            "aggregation": tpl.aggregation,
            "customer": tpl.customer or "",
            "region_code": tpl.region_code,
            "credential_id": target_cred_id(tpl.credential_id),
            "index_target_id": mapped_index_ids[0] if mapped_index_ids else None,
            "index_target_ids": mapped_index_ids,
            "s3_profile_id": s3_id,
        }
        existing = tpl_by_name.get(tpl.name)
        if existing:
            print(f"[search update] {tpl.name}")
            if not args.dry_run:
                _must("PUT", f"{base}/templates/{existing['id']}", token, payload)
            counts["tpl_updated"] += 1
        else:
            print(f"[search create] {tpl.name}")
            if not args.dry_run:
                created = _must("POST", f"{base}/templates", token, payload)
                tpl_by_name[tpl.name] = created
            counts["tpl_created"] += 1

    print()
    print(
        "summary: "
        f"credentials +{counts['creds_created']}/~{counts['creds_updated']}, "
        f"indexes +{counts['idx_created']}/~{counts['idx_updated']}, "
        f"saved searches +{counts['tpl_created']}/~{counts['tpl_updated']}"
    )
    print(
        f"local schedules: {len(local_schedules)} "
        "(not migrated — use Schedules import/export separately if needed)"
    )
    if warnings:
        print(f"warnings: {len(warnings)}")
        for w in warnings[:20]:
            print(f"  - {w}")
        if len(warnings) > 20:
            print(f"  ... and {len(warnings) - 20} more")
    if errors:
        print(f"errors: {len(errors)}", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
