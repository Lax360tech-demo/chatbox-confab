import logging
from datetime import datetime, timezone
from typing import Optional
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends

from app.database.mongodb import get_database
from app.core.security import get_current_user_id
from app.core.tenant import resolve_user_tenant_id, tenant_query

logger = logging.getLogger("lax360.notifications")
router = APIRouter(prefix="/notifications", tags=["Notifications"])


def _serialize_dt(val) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


def serialize_notification(doc: dict) -> dict:
    return {
        "id": str(doc["_id"]),
        "user_id": str(doc.get("user_id", "")),
        "type": doc.get("type", "general"),
        "title": doc.get("title", ""),
        "message": doc.get("message", ""),
        "meeting_code": doc.get("meeting_code"),
        "meeting_title": doc.get("meeting_title"),
        "scheduled_at": _serialize_dt(doc.get("scheduled_at")),
        "duration_minutes": doc.get("duration_minutes"),
        "host_id": doc.get("host_id"),
        "host_name": doc.get("host_name", ""),
        "host_avatar": doc.get("host_avatar", ""),
        "host_emoji": doc.get("host_emoji", "🚀"),
        "is_read": bool(doc.get("is_read", False)),
        "created_at": _serialize_dt(doc.get("created_at")) or "",
    }


@router.get("")
async def list_notifications(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    uid = str(current_user_id)
    tid = await resolve_user_tenant_id(db, uid) if getattr(db, "tenants", None) is not None else "lax360"
    docs = (
        await db.notifications.find(tenant_query(tid, {"user_id": uid}))
        .sort("created_at", -1)
        .limit(100)
        .to_list(length=100)
    )
    items = [serialize_notification(d) for d in docs]
    unread_count = sum(1 for item in items if not item["is_read"])
    return {"notifications": items, "unread_count": unread_count}


@router.post("/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    current_user_id: str = Depends(get_current_user_id),
):
    db = get_database()
    uid = str(current_user_id)
    tid = await resolve_user_tenant_id(db, uid) if getattr(db, "tenants", None) is not None else "lax360"
    base_q = (
        {"_id": ObjectId(notification_id), "user_id": uid}
        if ObjectId.is_valid(notification_id)
        else {"_id": notification_id, "user_id": uid}
    )
    res = await db.notifications.update_one(tenant_query(tid, base_q), {"$set": {"is_read": True}})
    if res.matched_count == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification not found",
        )
    return {"success": True, "id": notification_id, "is_read": True}


@router.post("/read-all")
async def mark_all_notifications_read(
    current_user_id: str = Depends(get_current_user_id),
):
    db = get_database()
    uid = str(current_user_id)
    tid = await resolve_user_tenant_id(db, uid) if getattr(db, "tenants", None) is not None else "lax360"
    res = await db.notifications.update_many(
        tenant_query(tid, {"user_id": uid, "is_read": False}),
        {"$set": {"is_read": True}},
    )
    return {"success": True, "updated_count": res.modified_count}


@router.delete("/{notification_id}")
async def delete_notification(
    notification_id: str,
    current_user_id: str = Depends(get_current_user_id),
):
    db = get_database()
    uid = str(current_user_id)
    tid = await resolve_user_tenant_id(db, uid) if getattr(db, "tenants", None) is not None else "lax360"
    base_q = (
        {"_id": ObjectId(notification_id), "user_id": uid}
        if ObjectId.is_valid(notification_id)
        else {"_id": notification_id, "user_id": uid}
    )
    await db.notifications.delete_one(tenant_query(tid, base_q))
    return {"success": True, "id": notification_id}


@router.delete("")
async def clear_notifications(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    uid = str(current_user_id)
    tid = await resolve_user_tenant_id(db, uid) if getattr(db, "tenants", None) is not None else "lax360"
    res = await db.notifications.delete_many(tenant_query(tid, {"user_id": uid}))
    return {"success": True, "deleted_count": res.deleted_count}
