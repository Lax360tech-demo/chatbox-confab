import re
import random
import string
import logging
from datetime import datetime, timezone
from typing import Optional
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends

from app.database.mongodb import get_database
from app.core.security import get_current_user_id
from app.schemas.meeting import MeetingCreateRequest, MeetingUpdateRequest, MeetingMessageRequest
from app.api.notifications import serialize_notification
from app.sockets.socket_manager import sio, get_meeting_participant_count

logger = logging.getLogger("confab.meetings")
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


def _serialize_dt(val) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


async def _get_user_brief(db, user_id: str) -> dict:
    if not user_id:
        return {"id": "", "full_name": "Confab User", "profile_picture": "", "signature_emoji": "🚀"}
    query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(str(user_id)) else {"_id": str(user_id)}
    u = await db.users.find_one(query, {"full_name": 1, "username": 1, "profile_picture": 1, "signature_emoji": 1})
    if not u:
        return {"id": str(user_id), "full_name": "Confab User", "profile_picture": "", "signature_emoji": "🚀"}
    return {
        "id": str(u["_id"]),
        "full_name": u.get("full_name", "Confab User"),
        "username": u.get("username", ""),
        "profile_picture": u.get("profile_picture", ""),
        "signature_emoji": u.get("signature_emoji", "🚀"),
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
):
    """Persist notifications in MongoDB and emit live Socket.IO alerts to every recipient."""
    if not recipient_ids:
        return 0
    now = datetime.now(timezone.utc)
    count = 0
    for uid in recipient_ids:
        uid_str = str(uid)
        notif_doc = {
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
            count += 1
        except Exception as e:
            logger.warning("Failed to send meeting notification to %s: %s", uid_str, e)
    return count


async def _format_meeting(db, doc: dict) -> dict:
    code = doc.get("code", "")
    invited_ids = [str(uid) for uid in doc.get("invited_user_ids", [])]
    invited_users = []
    if invited_ids:
        obj_ids = [ObjectId(uid) for uid in invited_ids if ObjectId.is_valid(uid)]
        str_ids = [uid for uid in invited_ids if not ObjectId.is_valid(uid)]
        query_parts = []
        if obj_ids:
            query_parts.append({"_id": {"$in": obj_ids}})
        if str_ids:
            query_parts.append({"_id": {"$in": str_ids}})
        if query_parts:
            cursor = db.users.find(
                {"$or": query_parts} if len(query_parts) > 1 else query_parts[0],
                {"full_name": 1, "username": 1, "profile_picture": 1, "signature_emoji": 1}
            )
            users_list = await cursor.to_list(length=50)
            for u in users_list:
                invited_users.append({
                    "id": str(u["_id"]),
                    "full_name": u.get("full_name", "User"),
                    "username": u.get("username", ""),
                    "profile_picture": u.get("profile_picture", ""),
                    "signature_emoji": u.get("signature_emoji", "🚀"),
                })

    live_count = get_meeting_participant_count(code)
    status_val = doc.get("status", "scheduled")
    if live_count > 0 and status_val != "ended":
        status_val = "live"

    return {
        "id": str(doc["_id"]),
        "code": code,
        "title": doc.get("title", "Confab Meeting"),
        "description": doc.get("description", ""),
        "host_id": str(doc.get("host_id", "")),
        "host_name": doc.get("host_name", "Host"),
        "host_avatar": doc.get("host_avatar", ""),
        "host_emoji": doc.get("host_emoji", "🚀"),
        "status": status_val,
        "is_instant": bool(doc.get("is_instant", False)),
        "scheduled_at": _serialize_dt(doc.get("scheduled_at")),
        "duration_minutes": int(doc.get("duration_minutes", 30)),
        "invited_user_ids": invited_ids,
        "invited_users": invited_users,
        "notify_all_members": bool(doc.get("notify_all_members", False)),
        "notified_count": int(doc.get("notified_count", 0)),
        "allow_chat": bool(doc.get("allow_chat", True)),
        "allow_screen_share": bool(doc.get("allow_screen_share", True)),
        "mute_on_entry": bool(doc.get("mute_on_entry", False)),
        "is_locked": bool(doc.get("is_locked", False)),
        "active_participants": live_count,
        "created_at": _serialize_dt(doc.get("created_at")) or "",
        "started_at": _serialize_dt(doc.get("started_at")),
        "ended_at": _serialize_dt(doc.get("ended_at")),
    }


@router.post("")
async def create_meeting(req: MeetingCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    host = await _get_user_brief(db, current_user_id)

    # Ensure unique code
    code = generate_meeting_code()
    for _ in range(10):
        existing = await db.meetings.find_one({"code": code})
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

    invited_ids = list({str(uid) for uid in (req.invited_user_ids or []) if str(uid) != str(current_user_id)})
    # If notify_all_members is enabled, include every registered team member (excluding host)
    if req.notify_all_members:
        all_users_cursor = db.users.find({}, {"_id": 1})
        all_users = await all_users_cursor.to_list(length=500)
        all_other_ids = {str(u["_id"]) for u in all_users if str(u["_id"]) != str(current_user_id)}
        invited_ids = list(all_other_ids.union(invited_ids))

    status_val = "live" if req.is_instant else "scheduled"

    meeting_doc = {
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
        "notify_all_members": bool(req.notify_all_members),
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
    formatted = await _format_meeting(db, meeting_doc)

    # Persist notifications and emit real-time invite alerts to all target team members
    if invited_ids:
        if req.is_instant:
            notif_type = "meeting_started"
            notif_title = f"{host['full_name']} started a meeting"
            notif_message = f"\"{formatted['title']}\" is live now (code: {code}). Join anytime."
        else:
            notif_type = "meeting_scheduled"
            notif_title = f"New meeting scheduled by {host['full_name']}"
            when_str = _format_human_time(scheduled_dt)
            notif_message = f"\"{formatted['title']}\" • {when_str} ({req.duration_minutes} mins) • Code: {code}"

        notified_count = await _send_meeting_notifications(
            db, invited_ids, formatted, notif_type, notif_title, notif_message
        )
        await db.meetings.update_one({"_id": res.inserted_id}, {"$set": {"notified_count": notified_count}})
        formatted["notified_count"] = notified_count

        for uid in invited_ids:
            try:
                await sio.emit("meeting_invited", formatted, room=f"user:{uid}")
            except Exception as e:
                logger.warning("Failed to emit meeting_invited to %s: %s", uid, e)

    return formatted


@router.get("")
async def list_meetings(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    uid = str(current_user_id)
    cursor = db.meetings.find(
        {
            "$or": [
                {"host_id": uid},
                {"invited_user_ids": uid},
                {"participants_history": uid},
            ]
        }
    ).sort("created_at", -1).limit(100)
    docs = await cursor.to_list(length=100)
    result = []
    for doc in docs:
        result.append(await _format_meeting(db, doc))
    return result


@router.get("/{code}")
async def get_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one({"code": norm})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found. Please check the meeting code or link.")
    return await _format_meeting(db, doc)


@router.patch("/{code}")
async def update_meeting(code: str, req: MeetingUpdateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one({"code": norm})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if str(doc.get("host_id")) != str(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the host can update meeting settings")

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
    if req.invited_user_ids is not None:
        updates["invited_user_ids"] = list({str(uid) for uid in req.invited_user_ids if str(uid) != str(current_user_id)})
    if req.allow_chat is not None:
        updates["allow_chat"] = req.allow_chat
    if req.allow_screen_share is not None:
        updates["allow_screen_share"] = req.allow_screen_share
    if req.mute_on_entry is not None:
        updates["mute_on_entry"] = req.mute_on_entry
    if req.is_locked is not None:
        updates["is_locked"] = req.is_locked

    if updates:
        await db.meetings.update_one({"_id": doc["_id"]}, {"$set": updates})
        doc = await db.meetings.find_one({"_id": doc["_id"]})

    formatted = await _format_meeting(db, doc)
    try:
        await sio.emit("meeting_updated", formatted, room=f"meeting:{norm}")
    except Exception:
        pass

    # If schedule/title/duration changed, notify invited team members
    if any(k in updates for k in ("title", "scheduled_at", "duration_minutes")):
        recipient_ids = [uid for uid in formatted.get("invited_user_ids", []) if uid != str(current_user_id)]
        if recipient_ids:
            when_str = _format_human_time(formatted.get("scheduled_at"))
            await _send_meeting_notifications(
                db,
                recipient_ids,
                formatted,
                "meeting_updated",
                f"Meeting updated by {formatted['host_name']}",
                f"\"{formatted['title']}\" • {when_str} ({formatted['duration_minutes']} mins) • Code: {norm}",
            )
    return formatted


@router.post("/{code}/end")
async def end_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one({"code": norm})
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
    return await _format_meeting(db, doc)


@router.delete("/{code}")
async def delete_meeting(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    norm = normalize_meeting_code(code)
    doc = await db.meetings.find_one({"code": norm})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if str(doc.get("host_id")) != str(current_user_id):
        # Allow invited users to hide/remove from their list
        await db.meetings.update_one(
            {"_id": doc["_id"]},
            {"$pull": {"invited_user_ids": str(current_user_id), "participants_history": str(current_user_id)}}
        )
        return {"success": True, "removed_from_list": True}

    await db.meetings.delete_one({"_id": doc["_id"]})
    await db.meeting_messages.delete_many({"meeting_code": norm})
    return {"success": True, "deleted": True}


@router.get("/{code}/messages")
async def get_meeting_messages(code: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    norm = normalize_meeting_code(code)
    docs = await db.meeting_messages.find({"meeting_code": norm}).sort("created_at", 1).to_list(length=300)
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
    norm = normalize_meeting_code(code)
    meeting = await db.meetings.find_one({"code": norm})
    if not meeting:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if not meeting.get("allow_chat", True) and str(meeting.get("host_id")) != str(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="In-meeting chat is disabled by the host")

    sender = await _get_user_brief(db, current_user_id)
    now = datetime.now(timezone.utc)
    msg_doc = {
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
