import re
import random
import string
import logging
from datetime import datetime, timezone
from typing import Optional
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends

from app.database.mongodb import get_database
from app.core.authz import build_public_user_profile
from app.core.branding import require_tenant_feature
from app.core.config import settings
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, tenant_query
from app.schemas.meeting import MeetingCreateRequest, MeetingUpdateRequest, MeetingMessageRequest
from app.api.notifications import serialize_notification
from app.sockets.socket_manager import sio, get_meeting_participant_count, meeting_rooms, sid_to_user

logger = logging.getLogger("lax360.meetings")
router = APIRouter(prefix="/meetings", tags=["Meetings"])


def normalize_meeting_code(raw_code: str) -> str:
    """Extract & normalize Google Meet style code (e.g., abc-defg-hij) from code or URL."""
    if not raw_code:
        return ""
    cleaned = raw_code.strip().lower()
    # If a full URL or path like https://.../meet/abc-defg-hij was passed
    if "/meet/" in cleaned:
        cleaned = cleaned.split("/meet/")[-1].split("?")[0].split("#")[0].strip("/")
    cleaned = re.sub(r"[^a-z0-9-]", "", cleaned)
    return cleaned


def generate_meeting_code() -> str:
    p1 = "".join(random.choices(string.ascii_lowercase, k=3))
    p2 = "".join(random.choices(string.ascii_lowercase, k=4))
    p3 = "".join(random.choices(string.ascii_lowercase, k=3))
    return f"{p1}-{p2}-{p3}"


def _normalize_meeting_uid(raw_id) -> str:
    """Strip whitespace and canonicalize valid ObjectId hex strings to lowercase."""
    id_str = str(raw_id).strip() if raw_id is not None else ""
    if id_str and ObjectId.is_valid(id_str):
        return str(ObjectId(id_str))
    return id_str


def _is_meeting_chat_authorized(meeting: dict, code: str, user_id: str) -> bool:
    """Authorize meeting chat access using strict precedence and fail-closed checks.

    Precedence:
    1. Verified host.
    2. Explicitly removed non-host (hard deny, overrides invite/active state).
    3. Currently invited user.
    4. Active authenticated Socket.IO participant (sid in meeting_rooms and sid_to_user[sid] matches).
    5. Everyone else denied (participants_history NEVER grants access).
    """
    if not isinstance(meeting, dict):
        return False
    uid = _normalize_meeting_uid(user_id)
    if not uid:
        return False

    host_id = _normalize_meeting_uid(meeting.get("host_id"))
    if host_id and uid == host_id:
        return True

    raw_removed = meeting.get("removed_user_ids")
    if raw_removed is not None:
        if not isinstance(raw_removed, list):
            return False
        removed_ids = {_normalize_meeting_uid(r) for r in raw_removed if r is not None}
        if uid in removed_ids:
            return False

    raw_invited = meeting.get("invited_user_ids")
    if raw_invited is not None:
        if not isinstance(raw_invited, list):
            return False
        invited_ids = {_normalize_meeting_uid(i) for i in raw_invited if i is not None}
        if uid in invited_ids:
            return True

    peers = meeting_rooms.get(str(code).lower())
    if isinstance(peers, dict):
        for peer_sid, peer_data in peers.items():
            bound_uid = sid_to_user.get(peer_sid)
            if not bound_uid or _normalize_meeting_uid(bound_uid) != uid:
                continue
            if isinstance(peer_data, dict) and peer_data.get("user_id") is not None:
                if _normalize_meeting_uid(peer_data.get("user_id")) != uid:
                    continue
            return True

    return False


def _serialize_dt(val) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


_MEETING_USER_PROJECTION = {
    "full_name": 1,
    "username": 1,
    "profile_picture": 1,
    "signature_emoji": 1,
    "privacy_settings": 1,
}


async def _get_saved_me_ids(db, viewer_user_id: Optional[str], candidate_ids: list[str]) -> set[str]:
    if not viewer_user_id:
        return set()
    targets = [str(uid) for uid in candidate_ids if uid and str(uid) != str(viewer_user_id)]
    if not targets:
        return set()
    rows = await db.contacts.find(
        {
            "owner_id": {"$in": targets},
            "registered_user_id": str(viewer_user_id),
        },
        {"owner_id": 1},
    ).to_list(length=len(targets))
    return {str(r["owner_id"]) for r in rows if r.get("owner_id")}


async def _get_user_brief(db, user_id: str, *, viewer_user_id: Optional[str] = None) -> dict:
    if not user_id:
        return {"id": "", "full_name": "Lax360 User", "profile_picture": "", "signature_emoji": "🚀"}
    query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(str(user_id)) else {"_id": str(user_id)}
    u = await db.users.find_one(query, _MEETING_USER_PROJECTION)
    if not u:
        return {"id": str(user_id), "full_name": "Lax360 User", "profile_picture": "", "signature_emoji": "🚀"}
    uid_str = str(u["_id"])
    # For shared snapshots (viewer_user_id=None), fail closed to public-only visibility.
    is_self = viewer_user_id is not None and uid_str == str(viewer_user_id)
    is_contact = False
    if viewer_user_id is not None and not is_self:
        saved_me = await _get_saved_me_ids(db, viewer_user_id, [uid_str])
        is_contact = uid_str in saved_me
    public_profile = build_public_user_profile(u, is_self=is_self, is_contact=is_contact)
    return {
        "id": public_profile["id"],
        "full_name": public_profile["full_name"] or "Lax360 User",
        "username": public_profile["username"] or "",
        "profile_picture": public_profile["profile_picture"],
        "signature_emoji": public_profile["signature_emoji"],
    }


def _format_human_time(dt_val) -> str:
    if not dt_val:
        return "soon"
    if isinstance(dt_val, str):
        try:
            dt_val = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
        except Exception:
            return dt_val
    if isinstance(dt_val, datetime):
        return dt_val.strftime("%b %d, %I:%M %p UTC")
    return str(dt_val)


async def _send_meeting_notifications(
    db,
    recipient_ids: list,
    meeting_formatted: dict,
    notif_type: str,
    title: str,
    message: str,
    *,
    tenant_id: str = "lax360",
    return_recipients: bool = False,
):
    """Persist notifications in MongoDB and emit live Socket.IO alerts to every recipient."""
    if not recipient_ids:
        return (0, []) if return_recipients else 0
    now = datetime.now(timezone.utc)
    succeeded_ids = []
    for uid in recipient_ids:
        uid_str = str(uid)
        notif_doc = {
            "tenant_id": tenant_id,
            "user_id": uid_str,
            "type": notif_type,
            "title": title,
            "message": message,
            "meeting_code": meeting_formatted["code"],
            "meeting_title": meeting_formatted["title"],
            "scheduled_at": meeting_formatted.get("scheduled_at"),
            "duration_minutes": meeting_formatted.get("duration_minutes"),
            "host_id": meeting_formatted.get("host_id"),
            "host_name": meeting_formatted.get("host_name", ""),
            "host_avatar": meeting_formatted.get("host_avatar", ""),
            "host_emoji": meeting_formatted.get("host_emoji", "🚀"),
            "is_read": False,
            "created_at": now,
        }
        try:
            res = await db.notifications.insert_one(notif_doc)
            notif_doc["_id"] = res.inserted_id
            payload = serialize_notification(notif_doc)
            await sio.emit("notification_new", payload, room=f"user:{uid_str}")
            succeeded_ids.append(uid_str)
        except Exception as e:
            logger.warning("Failed to send meeting notification to %s: %s", uid_str, e)
    return (len(succeeded_ids), succeeded_ids) if return_recipients else len(succeeded_ids)


def _can_view_meeting_roster(doc: dict, viewer_user_id: Optional[str]) -> bool:
    """Return True only for the meeting host or a non-removed current invitee."""
    if not isinstance(doc, dict) or viewer_user_id is None:
        return False
    uid = _normalize_meeting_uid(viewer_user_id)
    if not uid:
        return False

    host_id = _normalize_meeting_uid(doc.get("host_id"))
    if host_id and uid == host_id:
        return True

    raw_removed = doc.get("removed_user_ids")
    if raw_removed is not None:
        if not isinstance(raw_removed, list):
            return False
        removed_ids = {_normalize_meeting_uid(r) for r in raw_removed if r is not None}
        if uid in removed_ids:
            return False

    raw_invited = doc.get("invited_user_ids")
    if not isinstance(raw_invited, list):
        return False
    invited_ids = {_normalize_meeting_uid(i) for i in raw_invited if i is not None}
    return uid in invited_ids


async def _format_meeting(db, doc: dict, *, viewer_user_id: Optional[str] = None) -> dict:
    code = doc.get("code", "")
    host_id_str = str(doc.get("host_id", ""))
    raw_invited = doc.get("invited_user_ids")
    invited_ids = [str(uid) for uid in raw_invited if uid is not None] if isinstance(raw_invited, list) else []
    can_view_roster = _can_view_meeting_roster(doc, viewer_user_id)

    users_by_id = {}
    saved_me_ids = set()

    # Always resolve the host independently so large invitee counts cannot truncate host_doc.
    host_doc = None
    if host_id_str:
        host_query = {"_id": ObjectId(host_id_str)} if ObjectId.is_valid(host_id_str) else {"_id": host_id_str}
        host_doc = await db.users.find_one(host_query, _MEETING_USER_PROJECTION)
        if host_doc:
            users_by_id[str(host_doc["_id"])] = host_doc

    # Query invitee user documents ONLY when the viewer is authorized to see the roster.
    invitee_lookup_ids = list(dict.fromkeys([uid for uid in invited_ids if uid and uid != host_id_str])) if can_view_roster else []
    if invitee_lookup_ids:
        obj_ids = [ObjectId(uid) for uid in invitee_lookup_ids if ObjectId.is_valid(uid)]
        str_ids = [uid for uid in invitee_lookup_ids if not ObjectId.is_valid(uid)]
        query_parts = []
        if obj_ids:
            query_parts.append({"_id": {"$in": obj_ids}})
        if str_ids:
            query_parts.append({"_id": {"$in": str_ids}})
        if query_parts:
            cursor = db.users.find(
                {"$or": query_parts} if len(query_parts) > 1 else query_parts[0],
                _MEETING_USER_PROJECTION,
            )
            users_list = await cursor.to_list(length=len(invitee_lookup_ids))
            for u in users_list:
                users_by_id[str(u["_id"])] = u

    if viewer_user_id is not None and users_by_id:
        saved_me_ids = await _get_saved_me_ids(db, viewer_user_id, list(users_by_id.keys()))

    invited_users = []
    if can_view_roster:
        for uid in invited_ids:
            u = users_by_id.get(uid)
            if not u:
                continue
            is_self = viewer_user_id is not None and uid == str(viewer_user_id)
            is_contact = viewer_user_id is not None and not is_self and (uid in saved_me_ids)
            public_profile = build_public_user_profile(u, is_self=is_self, is_contact=is_contact)
            invited_users.append({
                "id": public_profile["id"],
                "full_name": public_profile["full_name"] or "User",
                "username": public_profile["username"] or "",
                "profile_picture": public_profile["profile_picture"],
                "signature_emoji": public_profile["signature_emoji"],
            })

    # Enforce host avatar privacy dynamically (protects existing stored meeting documents too).
    if host_doc:
        host_is_self = viewer_user_id is not None and host_id_str == str(viewer_user_id)
        host_is_contact = viewer_user_id is not None and not host_is_self and (host_id_str in saved_me_ids)
        host_avatar = build_public_user_profile(
            host_doc, is_self=host_is_self, is_contact=host_is_contact
        )["profile_picture"]
    else:
        host_avatar = ""

    live_count = get_meeting_participant_count(code)
    status_val = doc.get("status", "scheduled")
    if live_count > 0 and status_val != "ended":
        status_val = "live"

    return {
        "id": str(doc["_id"]),
        "code": code,
        "title": doc.get("title", "Lax360 Meeting"),
        "description": doc.get("description", ""),
        "host_id": host_id_str,
        "host_name": doc.get("host_name", "Host"),
        "host_avatar": host_avatar,
        "host_emoji": doc.get("host_emoji", "🚀"),
        "status": status_val,
        "is_instant": bool(doc.get("is_instant", False)),
        "scheduled_at": _serialize_dt(doc.get("scheduled_at")),
        "duration_minutes": int(doc.get("duration_minutes", 30)),
        "invited_user_ids": invited_ids if can_view_roster else [],
        "invited_users": invited_users,
        "notify_all_members": bool(doc.get("notify_all_members", False)),
        "notified_count": int(doc.get("notified_count", 0)) if can_view_roster else 0,
        "allow_chat": bool(doc.get("allow_chat", True)),
        "allow_screen_share": bool(doc.get("allow_screen_share", True)),
        "mute_on_entry": bool(doc.get("mute_on_entry", False)),
        "is_locked": bool(doc.get("is_locked", False)),
        "active_participants": live_count,
        "created_at": _serialize_dt(doc.get("created_at")) or "",
        "started_at": _serialize_dt(doc.get("started_at")),
        "ended_at": _serialize_dt(doc.get("ended_at")),
    }


async def _validate_and_normalize_invitees(db, raw_ids, host_id: str, max_invitees: int, *, tenant_id: str = "lax360") -> list[str]:
    """Validate, normalize, deduplicate (order-preserving), cap, and verify explicit invitees exist."""
    if not raw_ids:
        return []

    host_norm = _normalize_meeting_uid(host_id)
    validated_ids: list[str] = []
    seen: set[str] = set()
    for uid in raw_ids:
        if uid is None or str(uid).strip() == "":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invited user ID cannot be blank",
            )
        uid_norm = _normalize_meeting_uid(uid)
        if not uid_norm:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invited user ID cannot be blank",
            )
        if uid_norm == host_norm:
            continue
        if not ObjectId.is_valid(uid_norm):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid invited user ID",
            )
        if uid_norm not in seen:
            seen.add(uid_norm)
            validated_ids.append(uid_norm)

    if len(validated_ids) > max_invitees:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot invite more than {max_invitees} users",
        )

    if not validated_ids:
        return []

    obj_ids = [ObjectId(uid) for uid in validated_ids]
    found_cursor = db.users.find(tenant_query(tenant_id, {"_id": {"$in": obj_ids}}), {"_id": 1})
    found_docs = await found_cursor.to_list(length=len(obj_ids))
    found_ids = {str(u["_id"]) for u in found_docs}
    if any(uid not in found_ids for uid in validated_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or more invited users do not exist",
        )

    return validated_ids


@router.post("")
async def create_meeting(req: MeetingCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    fanout_limit = max(0, int(getattr(settings, "MEETING_NOTIFY_FANOUT_LIMIT", 100)))
    allow_notify_all = bool(getattr(settings, "MEETING_ALLOW_NOTIFY_ALL", False))
    effective_notify_all = bool(req.notify_all_members) and allow_notify_all

    # Validate explicit invitees within THIS tenant before generating meeting codes or writing to MongoDB.
    explicit_invited_ids = await _validate_and_normalize_invitees(
        db, req.invited_user_ids, current_user_id, fanout_limit, tenant_id=tenant_id
    )

    host = await _get_user_brief(db, current_user_id)

    # Ensure unique code
    code = generate_meeting_code()
    for _ in range(10):
        existing = await db.meetings.find_one(tenant_query(tenant_id, {"code": code}))
        if not existing:
            break
        code = generate_meeting_code()

    now = datetime.now(timezone.utc)
    scheduled_dt = None
    if req.scheduled_at and not req.is_instant:
        try:
            scheduled_dt = datetime.fromisoformat(req.scheduled_at.replace("Z", "+00:00"))
        except Exception:
            scheduled_dt = req.scheduled_at

    host_norm = _normalize_meeting_uid(current_user_id)
    seen_invited = set(explicit_invited_ids)

    # Explicit invitees take priority over global notify-all recipients, bounded by fanout_limit.
    invited_ids = list(explicit_invited_ids)
    if effective_notify_all and fanout_limit > len(invited_ids):
        remaining = fanout_limit - len(invited_ids)
        query_limit = remaining + len(invited_ids) + 1
        all_users_cursor = db.users.find(tenant_query(tenant_id), {"_id": 1}).sort("_id", 1)
        all_users = await all_users_cursor.to_list(length=query_limit)
        for u in all_users:
            if len(invited_ids) >= fanout_limit:
                break
            u_norm = _normalize_meeting_uid(u.get("_id"))
            if not u_norm or u_norm == host_norm or u_norm in seen_invited:
                continue
            seen_invited.add(u_norm)
            invited_ids.append(u_norm)

    notify_recipient_ids = invited_ids[:fanout_limit]

    status_val = "live" if req.is_instant else "scheduled"

    meeting_doc = {
        "tenant_id": tenant_id,
        "code": code,
        "title": req.title.strip(),
        "description": (req.description or "").strip(),
        "host_id": str(current_user_id),
        "host_name": host["full_name"],
        "host_avatar": host["profile_picture"],
        "host_emoji": host["signature_emoji"],
        "status": status_val,
        "is_instant": bool(req.is_instant),
        "scheduled_at": scheduled_dt if scheduled_dt is not None else (now if req.is_instant else None),
        "duration_minutes": req.duration_minutes,
        "invited_user_ids": invited_ids,
        "notify_all_members": effective_notify_all,
        "notified_count": 0,
        "participants_history": [str(current_user_id)],
        "allow_chat": req.allow_chat,
        "allow_screen_share": req.allow_screen_share,
        "mute_on_entry": req.mute_on_entry,
        "is_locked": False,
        "created_at": now,
        "started_at": now if req.is_instant else None,
        "ended_at": None,
    }

    res = await db.meetings.insert_one(meeting_doc)
    meeting_doc["_id"] = res.inserted_id
    # Shared payload for notifications & meeting_invited uses public-only avatar visibility.
    formatted_shared = await _format_meeting(db, meeting_doc, viewer_user_id=None)
    formatted = await _format_meeting(db, meeting_doc, viewer_user_id=current_user_id)

    # Persist notifications and emit real-time invite alerts only for recipients whose notification persisted.
    if notify_recipient_ids:
        if req.is_instant:
            notif_type = "meeting_started"
            notif_title = f"{host['full_name']} started a meeting"
            notif_message = f"\"{formatted_shared['title']}\" is live now (code: {code}). Join anytime."
        else:
            notif_type = "meeting_scheduled"
            notif_title = f"New meeting scheduled by {host['full_name']}"
            when_str = _format_human_time(scheduled_dt)
            notif_message = f"\"{formatted_shared['title']}\" • {when_str} ({req.duration_minutes} mins) • Code: {code}"

        notified_count, succeeded_ids = await _send_meeting_notifications(
            db,
            notify_recipient_ids,
            formatted_shared,
            notif_type,
            notif_title,
            notif_message,
            tenant_id=tenant_id,
            return_recipients=True,
        )
        await db.meetings.update_one({"_id": res.inserted_id}, {"$set": {"notified_count": notified_count}})
        formatted["notified_count"] = notified_count

        for uid in succeeded_ids:
            try:
                await sio.emit("meeting_invited", formatted_shared, room=f"user:{uid}")
            except Exception as e:
                logger.warning("Failed to emit meeting_invited to %s: %s", uid, e)

    return formatted


@router.get("")
async def list_meetings(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    uid = str(current_user_id)
    uid_norm = _normalize_meeting_uid(uid)
    cursor = db.meetings.find(
        tenant_query(
            tenant_id,
            {
                "$or": [
                    {"host_id": uid},
                    {
                        "$and": [
                            {"removed_user_ids": {"$ne": uid}},
                            {
                                "$or": [
                                    {"invited_user_ids": uid},
                                    {"participants_history": uid},
                                ]
                            },
                        ]
                    },
                ]
            },
        )
    ).sort("created_at", -1).limit(100)
    docs = await cursor.to_list(length=100)
    result = []
    for doc in docs:
        if _normalize_meeting_uid(doc.get("host_id")) != uid_norm:
            raw_removed = doc.get("removed_user_ids")
            if raw_removed is not None and not isinstance(raw_removed, list):
                continue
            if isinstance(raw_removed, list) and uid_norm in {_normalize_meeting_uid(r) for r in raw_removed if r is not None}:
                continue
        result.append(await _format_meeting(db, doc, viewer_user_id=current_user_id))
    return result


@router.get("/{code}")
async def get_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found. Please check the meeting code or link.")
    return await _format_meeting(db, doc, viewer_user_id=current_user_id)


@router.patch("/{code}")
async def update_meeting(code: str, req: MeetingUpdateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if _normalize_meeting_uid(doc.get("host_id")) != _normalize_meeting_uid(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the host can update meeting settings")

    fanout_limit = max(0, int(getattr(settings, "MEETING_NOTIFY_FANOUT_LIMIT", 100)))

    updates = {}
    if req.title is not None:
        updates["title"] = req.title.strip()
    if req.description is not None:
        updates["description"] = req.description.strip()
    if req.scheduled_at is not None:
        try:
            updates["scheduled_at"] = datetime.fromisoformat(req.scheduled_at.replace("Z", "+00:00"))
        except Exception:
            updates["scheduled_at"] = req.scheduled_at
    if req.duration_minutes is not None:
        updates["duration_minutes"] = req.duration_minutes
    pull_removed_ids = []
    if req.invited_user_ids is not None:
        normalized_invites = await _validate_and_normalize_invitees(
            db, req.invited_user_ids, current_user_id, fanout_limit, tenant_id=tenant_id
        )
        updates["invited_user_ids"] = normalized_invites
        pull_removed_ids = normalized_invites
    if req.allow_chat is not None:
        updates["allow_chat"] = req.allow_chat
    if req.allow_screen_share is not None:
        updates["allow_screen_share"] = req.allow_screen_share
    if req.mute_on_entry is not None:
        updates["mute_on_entry"] = req.mute_on_entry
    if req.is_locked is not None:
        updates["is_locked"] = req.is_locked

    if updates:
        update_op = {"$set": updates}
        if pull_removed_ids:
            update_op["$pull"] = {"removed_user_ids": {"$in": pull_removed_ids}}
        await db.meetings.update_one({"_id": doc["_id"]}, update_op)
        doc = await db.meetings.find_one({"_id": doc["_id"]})

    formatted = await _format_meeting(db, doc, viewer_user_id=current_user_id)
    formatted_shared = await _format_meeting(db, doc, viewer_user_id=None)
    try:
        await sio.emit("meeting_updated", formatted_shared, room=f"meeting:{norm}")
    except Exception:
        pass

    # If schedule/title/duration changed, notify invited team members (capped by fanout limit)
    if any(k in updates for k in ("title", "scheduled_at", "duration_minutes")):
        host_norm = _normalize_meeting_uid(current_user_id)
        recipient_ids = [
            uid for uid in formatted.get("invited_user_ids", [])
            if _normalize_meeting_uid(uid) != host_norm
        ][:fanout_limit]
        if recipient_ids:
            when_str = _format_human_time(formatted_shared.get("scheduled_at"))
            await _send_meeting_notifications(
                db,
                recipient_ids,
                formatted_shared,
                "meeting_updated",
                f"Meeting updated by {formatted_shared['host_name']}",
                f"\"{formatted_shared['title']}\" • {when_str} ({formatted_shared['duration_minutes']} mins) • Code: {norm}",
                tenant_id=tenant_id,
            )
    return formatted


@router.post("/{code}/end")
async def end_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if str(doc.get("host_id")) != str(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the host can end the meeting for everyone")

    now = datetime.now(timezone.utc)
    await db.meetings.update_one({"_id": doc["_id"]}, {"$set": {"status": "ended", "ended_at": now}})
    try:
        await sio.emit("meeting_ended", {"code": norm, "ended_by": str(current_user_id)}, room=f"meeting:{norm}")
    except Exception:
        pass
    doc = await db.meetings.find_one({"_id": doc["_id"]})
    return await _format_meeting(db, doc, viewer_user_id=current_user_id)


@router.delete("/{code}")
async def delete_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if str(doc.get("host_id")) != str(current_user_id):
        # Allow invited users to hide/remove from their list
        await db.meetings.update_one(
            tenant_query(tenant_id, {"_id": doc["_id"]}),
            {"$pull": {"invited_user_ids": str(current_user_id), "participants_history": str(current_user_id)}}
        )
        return {"success": True, "removed_from_list": True}

    await db.meetings.delete_one(tenant_query(tenant_id, {"_id": doc["_id"]}))
    await db.meeting_messages.delete_many(tenant_query(tenant_id, {"meeting_code": norm}))
    return {"success": True, "deleted": True}


@router.get("/{code}/messages")
async def get_meeting_messages(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    if not norm:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    meeting = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not meeting:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if not _is_meeting_chat_authorized(meeting, norm, current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized to view messages in this meeting")
    docs = await db.meeting_messages.find(tenant_query(tenant_id, {"meeting_code": norm})).sort("created_at", 1).to_list(length=300)
    return [
        {
            "id": str(d["_id"]),
            "meeting_code": d.get("meeting_code"),
            "sender_id": d.get("sender_id"),
            "sender_name": d.get("sender_name", "User"),
            "sender_avatar": d.get("sender_avatar", ""),
            "sender_emoji": d.get("sender_emoji", "🚀"),
            "content": d.get("content", ""),
            "created_at": _serialize_dt(d.get("created_at")) or "",
        }
        for d in docs
    ]


@router.post("/{code}/messages")
async def send_meeting_message(code: str, req: MeetingMessageRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "meetings")
    norm = normalize_meeting_code(code)
    if not norm:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    meeting = await db.meetings.find_one(tenant_query(tenant_id, {"code": norm}))
    if not meeting:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if not _is_meeting_chat_authorized(meeting, norm, current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized to send messages in this meeting")
    if meeting.get("status") == "ended":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot send messages to an ended meeting")
    if not meeting.get("allow_chat", True) and _normalize_meeting_uid(meeting.get("host_id")) != _normalize_meeting_uid(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="In-meeting chat is disabled by the host")

    sender = await _get_user_brief(db, current_user_id)
    now = datetime.now(timezone.utc)
    msg_doc = {
        "tenant_id": tenant_id,
        "meeting_code": norm,
        "sender_id": str(current_user_id),
        "sender_name": sender["full_name"],
        "sender_avatar": sender["profile_picture"],
        "sender_emoji": sender["signature_emoji"],
        "content": req.content.strip(),
        "created_at": now,
    }
    res = await db.meeting_messages.insert_one(msg_doc)
    payload = {
        "id": str(res.inserted_id),
        "meeting_code": norm,
        "sender_id": str(current_user_id),
        "sender_name": sender["full_name"],
        "sender_avatar": sender["profile_picture"],
        "sender_emoji": sender["signature_emoji"],
        "content": msg_doc["content"],
        "created_at": now.isoformat(),
    }
    try:
        await sio.emit("meeting_chat_message", payload, room=f"meeting:{norm}")
    except Exception as e:
        logger.warning("Failed to emit meeting_chat_message: %s", e)
    return payload
