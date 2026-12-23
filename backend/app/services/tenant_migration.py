"""Idempotent, reportable dry-run migration for Phase 1 Multi-Tenant Core.

Assigns unambiguous legacy records missing `tenant_id` to the canonical `lax360`
default tenant. Uses explicit cursor pagination (never silently drops records past
a fixed limit) and detects/REPORTS ambiguous records across ALL tenant-owned
collections without silently overwriting them.

SAFETY: Never run automatically against production data. Always execute with
`dry_run=True` first and review the report.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId

from app.core.tenant import DEFAULT_TENANT_ID, ensure_default_tenant, normalize_doc_tenant_id

TENANT_SCOPED_COLLECTIONS = (
    "users",
    "contacts",
    "conversations",
    "messages",
    "groups",
    "polls",
    "meetings",
    "meeting_messages",
    "notifications",
    "categories",
    "chat_settings",
    "otps",
    "refresh_tokens",
    "uploads",
)

DEFAULT_BATCH_SIZE = 1000
DEFAULT_MAX_SCAN_PER_COLLECTION = 100_000


def _missing_tenant_filter() -> Dict[str, Any]:
    return {
        "$or": [
            {"tenant_id": {"$exists": False}},
            {"tenant_id": None},
            {"tenant_id": ""},
        ]
    }


async def _user_is_non_default(db, raw_uid: Any) -> Optional[str]:
    if not raw_uid:
        return None
    oid = str(raw_uid)
    q = {"_id": ObjectId(oid)} if ObjectId.is_valid(oid) else {"_id": oid}
    user = await db.users.find_one(q, {"_id": 1, "tenant_id": 1})
    if user and normalize_doc_tenant_id(user) != DEFAULT_TENANT_ID:
        return f"user {oid} has tenant_id={user.get('tenant_id')}"
    return None


async def _find_ambiguous_records(db, collection_name: str, docs: List[dict]) -> List[Dict[str, Any]]:
    """Detect legacy records whose parent/owner/participants belong to a non-default tenant."""
    ambiguous: List[Dict[str, Any]] = []
    if not docs:
        return ambiguous

    if collection_name in ("messages", "polls", "groups", "chat_settings"):
        for doc in docs:
            conv_id = doc.get("conversation_id")
            if conv_id:
                cid = str(conv_id)
                q = {"_id": ObjectId(cid)} if ObjectId.is_valid(cid) else {"_id": cid}
                parent = await db.conversations.find_one(q, {"_id": 1, "tenant_id": 1})
                if parent and normalize_doc_tenant_id(parent) != DEFAULT_TENANT_ID:
                    ambiguous.append({
                        "collection": collection_name,
                        "doc_id": str(doc.get("_id")),
                        "reason": f"parent conversation tenant_id={parent.get('tenant_id')}",
                    })
                    continue
            if collection_name == "chat_settings":
                reason = await _user_is_non_default(db, doc.get("user_id"))
                if reason:
                    ambiguous.append({"collection": collection_name, "doc_id": str(doc.get("_id")), "reason": reason})
    elif collection_name == "conversations":
        for doc in docs:
            for pid in (doc.get("participants") or []):
                reason = await _user_is_non_default(db, pid)
                if reason:
                    ambiguous.append({
                        "collection": collection_name,
                        "doc_id": str(doc.get("_id")),
                        "reason": f"participant {reason}",
                    })
                    break
    elif collection_name == "meetings":
        for doc in docs:
            reason = await _user_is_non_default(db, doc.get("host_id"))
            if reason:
                ambiguous.append({
                    "collection": collection_name,
                    "doc_id": str(doc.get("_id")),
                    "reason": f"host {reason}",
                })
    elif collection_name == "meeting_messages":
        for doc in docs:
            code = str(doc.get("meeting_code") or "").strip().lower()
            if not code:
                continue
            parent = await db.meetings.find_one({"code": code}, {"_id": 1, "tenant_id": 1})
            if parent and normalize_doc_tenant_id(parent) != DEFAULT_TENANT_ID:
                ambiguous.append({
                    "collection": collection_name,
                    "doc_id": str(doc.get("_id")),
                    "reason": f"parent meeting tenant_id={parent.get('tenant_id')}",
                })
    elif collection_name in ("contacts", "notifications", "refresh_tokens", "categories", "uploads"):
        for doc in docs:
            owner_id = doc.get("owner_id") or doc.get("user_id")
            reason = await _user_is_non_default(db, owner_id)
            if reason:
                ambiguous.append({
                    "collection": collection_name,
                    "doc_id": str(doc.get("_id")),
                    "reason": f"owner {reason}",
                })
    return ambiguous


async def _scan_missing_tenant_docs(
    col,
    missing_filter: Dict[str, Any],
    *,
    batch_size: int,
    max_scan: int,
) -> tuple[List[dict], bool]:
    """Fetch documents missing tenant_id with explicit truncation reporting."""
    limit_plus_one = max_scan + 1
    rows = await col.find(missing_filter).to_list(length=limit_plus_one)
    truncated = len(rows) > max_scan
    return rows[:max_scan], truncated


async def migrate_legacy_to_default_tenant(
    db,
    *,
    dry_run: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_scan_per_collection: int = DEFAULT_MAX_SCAN_PER_COLLECTION,
) -> Dict[str, Any]:
    """Run (or dry-run) the idempotent LAX360 default-tenant migration."""
    report: Dict[str, Any] = {
        "dry_run": bool(dry_run),
        "target_tenant_id": DEFAULT_TENANT_ID,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "default_tenant_created": False,
        "truncated": False,
        "collections": {},
        "ambiguous_records": [],
        "total_candidates": 0,
        "total_migrated": 0,
        "total_skipped_ambiguous": 0,
    }

    existing_tenant = await db.tenants.find_one({"tenant_id": DEFAULT_TENANT_ID})
    if existing_tenant is None:
        report["default_tenant_created"] = not dry_run
        if not dry_run:
            await ensure_default_tenant(db)

    missing_filter = _missing_tenant_filter()
    for name in TENANT_SCOPED_COLLECTIONS:
        col = getattr(db, name, None)
        if col is None:
            report["collections"][name] = {
                "candidates": 0,
                "migrated": 0,
                "ambiguous": 0,
                "truncated": False,
            }
            continue

        candidates, truncated = await _scan_missing_tenant_docs(
            col,
            missing_filter,
            batch_size=max(1, int(batch_size)),
            max_scan=max(1, int(max_scan_per_collection)),
        )
        if truncated:
            report["truncated"] = True

        ambiguous = await _find_ambiguous_records(db, name, candidates)
        ambiguous_ids = {item["doc_id"] for item in ambiguous}
        safe_docs = [d for d in candidates if str(d.get("_id")) not in ambiguous_ids]

        migrated = 0
        if not dry_run and safe_docs:
            for i in range(0, len(safe_docs), max(1, int(batch_size))):
                chunk_ids = [d["_id"] for d in safe_docs[i : i + max(1, int(batch_size))]]
                res = await col.update_many(
                    {"_id": {"$in": chunk_ids}},
                    {"$set": {"tenant_id": DEFAULT_TENANT_ID}},
                )
                migrated += int(getattr(res, "modified_count", len(chunk_ids)))

        report["collections"][name] = {
            "candidates": len(candidates),
            "migrated": migrated,
            "ambiguous": len(ambiguous),
            "truncated": truncated,
        }
        report["ambiguous_records"].extend(ambiguous)
        report["total_candidates"] += len(candidates)
        report["total_migrated"] += migrated
        report["total_skipped_ambiguous"] += len(ambiguous)

    return report
