"""Phase 2 Versioned Developer REST API (`/api/v1/`).

Authenticated exclusively via server-side tenant API keys (`X-Confab-API-Key`).
Every endpoint enforces:
- Active API key (valid hash, not revoked, not expired).
- Active tenant status.
- Exact scope authorization (`require_api_scope`).
- Per-key & per-tenant rate limiting.
- Strict tenant-scoped MongoDB queries & inserts.
- Usage logging (without secrets or payloads).
"""
from datetime import datetime, timedelta, timezone
import logging
import os
import re
import secrets
import uuid
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from pymongo.errors import DuplicateKeyError

from app.core.api_keys import ApiKeyContext, require_api_scope
from app.core.api_usage import get_api_usage_stats, record_api_usage
from app.core.authz import PUBLIC_USER_PROJECTION, build_public_user_profile, require_conversation_member
from app.core.branding import require_tenant_feature
from app.core.security import create_socket_token, get_user_token_version, hash_password
from app.core.tenant import tenant_query
from app.core.webhook_dispatcher import dispatch_webhook_event
from app.core.webhooks import SUPPORTED_WEBHOOK_EVENTS
from app.database.mongodb import get_database
from app.schemas.developer import (
    V1ContactCreateRequest,
    V1ConversationCreateRequest,
    V1GroupCreateRequest,
    V1MeetingCreateRequest,
    V1MessageCreateRequest,
    V1MessageDeleteRequest,
    V1MessageEditRequest,
    V1RealtimeTokenRequest,
    V1ReceiptRequest,
    V1UserCreateRequest,
    V1UserUpdateRequest,
)
from app.sockets.socket_manager import get_user_sids, sio
from app.utils.helpers import clean_phone_number, serialize_doc, validate_phone_number


def _generate_meeting_code() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz"
    return (
        "".join(secrets.choice(alphabet) for _ in range(3))
        + "-"
        + "".join(secrets.choice(alphabet) for _ in range(4))
        + "-"
        + "".join(secrets.choice(alphabet) for _ in range(3))
    )

logger = logging.getLogger("lax360.api_v1")
router = APIRouter(prefix="/v1", tags=["Confab API v1"])

_ALLOWED_V1_MSG_TYPES = frozenset({"text", "image", "video", "document", "voice"})


def _serialize_v1_user(user_doc: dict) -> dict:
    """Strict allowlist serialization for /api/v1 user responses."""
    public = build_public_user_profile(user_doc, is_self=False, is_contact=False)
    return {
        "id": public["id"],
        "full_name": public.get("full_name"),
        "username": public.get("username"),
        "about": public.get("about", ""),
        "profile_picture": public.get("profile_picture", ""),
        "signature_emoji": public.get("signature_emoji", "🚀"),
        "created_at": user_doc.get("created_at").isoformat() if isinstance(user_doc.get("created_at"), datetime) else None,
    }


def _serialize_v1_conversation(conv: dict) -> dict:
    return {
        "id": str(conv["_id"]),
        "type": conv.get("type", "private"),
        "participants": [str(p) for p in (conv.get("participants") or []) if p is not None],
        "group_id": str(conv["group_id"]) if conv.get("group_id") else None,
        "last_message": conv.get("last_message"),
        "created_at": conv.get("created_at").isoformat() if isinstance(conv.get("created_at"), datetime) else None,
        "updated_at": conv.get("updated_at").isoformat() if isinstance(conv.get("updated_at"), datetime) else None,
    }


def _serialize_v1_message(msg: dict) -> dict:
    return {
        "id": str(msg["_id"]),
        "conversation_id": str(msg.get("conversation_id", "")),
        "sender_id": str(msg.get("sender_id", "")),
        "sender_name": msg.get("sender_name", ""),
        "message_type": msg.get("message_type", "text"),
        "content": msg.get("content", ""),
        "status": msg.get("status", "sent"),
        "created_at": msg.get("created_at").isoformat() if isinstance(msg.get("created_at"), datetime) else None,
    }


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@router.post("/users", status_code=status.HTTP_201_CREATED)
async def v1_create_user(
    req: V1UserCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("users:write")),
):
    db = get_database()
    phone = req.phone_number.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    if not validate_phone_number(phone):
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users", status_code=400)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid international phone number.")

    username = req.username.strip().lower()
    dup_phone = await db.users.find_one(tenant_query(ctx.tenant_id, {"phone_number": phone}), {"_id": 1})
    if dup_phone:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users", status_code=409)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Phone number already exists in this tenant.")
    dup_user = await db.users.find_one(tenant_query(ctx.tenant_id, {"username": username}), {"_id": 1})
    if dup_user:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users", status_code=409)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists in this tenant.")

    raw_pic = (req.profile_picture or "").strip()
    if raw_pic and not (
        raw_pic.startswith("https://")
        or raw_pic.startswith("http://")
        or raw_pic.startswith("/api/uploads/")
        or raw_pic.startswith("/api/v1/uploads/")
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid profile_picture URL scheme.")

    now = datetime.now(timezone.utc)
    raw_pw = req.password or secrets.token_urlsafe(24)
    doc = {
        "tenant_id": ctx.tenant_id,
        "role": "member",
        "full_name": req.full_name.strip(),
        "username": username,
        "phone_number": phone,
        "phone_verified": True,
        "password_hash": hash_password(raw_pw),
        "profile_picture": raw_pic,
        "about": (req.about or "").strip(),
        "signature_emoji": req.signature_emoji or "🚀",
        "theme": "bw",
        "token_version": 0,
        "privacy_settings": {
            "last_seen": "everyone",
            "online_status": "everyone",
            "profile_picture": "everyone",
            "about": "everyone",
            "read_receipts": True,
        },
        "created_at": now,
        "updated_at": now,
        "last_seen": now,
        "online_status": False,
    }
    try:
        res = await db.users.insert_one(doc)
    except DuplicateKeyError:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users", status_code=409)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Phone number or username already exists.",
        )
    doc["_id"] = res.inserted_id
    serialized_user = _serialize_v1_user(doc)
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="user.created", payload=serialized_user, event_id=f"user:{serialized_user['id']}:created")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users", status_code=201)
    return serialized_user


@router.get("/users")
async def v1_list_users(
    q: Optional[str] = Query(None, max_length=80),
    limit: int = Query(25, ge=1, le=100),
    ctx: ApiKeyContext = Depends(require_api_scope("users:read")),
):
    db = get_database()
    extra = {}
    if q and q.strip():
        pat = re.compile(re.escape(q.strip()), re.IGNORECASE)
        extra["$or"] = [{"username": pat}, {"full_name": pat}]
    docs = await db.users.find(tenant_query(ctx.tenant_id, extra), PUBLIC_USER_PROJECTION).limit(limit).to_list(length=limit)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/users", status_code=200)
    return {"users": [_serialize_v1_user(d) for d in docs], "count": len(docs)}


@router.get("/users/{user_id}")
async def v1_get_user(
    user_id: str,
    ctx: ApiKeyContext = Depends(require_api_scope("users:read")),
):
    db = get_database()
    base_q = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    doc = await db.users.find_one(tenant_query(ctx.tenant_id, base_q), PUBLIC_USER_PROJECTION)
    if not doc:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/users/{id}", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/users/{id}", status_code=200)
    return _serialize_v1_user(doc)


@router.patch("/users/{user_id}")
async def v1_update_user(
    user_id: str,
    req: V1UserUpdateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("users:write")),
):
    db = get_database()
    base_q = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    query = tenant_query(ctx.tenant_id, base_q)
    existing = await db.users.find_one(query, {"_id": 1})
    if not existing:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="PATCH", path="/api/v1/users/{id}", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    updates = {"updated_at": datetime.now(timezone.utc)}
    if req.full_name is not None:
        updates["full_name"] = req.full_name.strip()
    if req.about is not None:
        updates["about"] = req.about.strip()
    if req.signature_emoji is not None:
        updates["signature_emoji"] = req.signature_emoji
    if req.profile_picture is not None:
        pic = req.profile_picture.strip()
        if pic and not (
            pic.startswith("https://")
            or pic.startswith("http://")
            or pic.startswith("/api/uploads/")
            or pic.startswith("/api/v1/uploads/")
        ):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid profile_picture URL scheme.")
        updates["profile_picture"] = pic

    await db.users.update_one(query, {"$set": updates})
    updated = await db.users.find_one(query, PUBLIC_USER_PROJECTION)
    serialized_user = _serialize_v1_user(updated)
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="user.updated", payload=serialized_user)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="PATCH", path="/api/v1/users/{id}", status_code=200)
    return serialized_user


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------

@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def v1_create_conversation(
    req: V1ConversationCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:write")),
):
    db = get_database()
    await require_tenant_feature(db, ctx.tenant_id, "private_messaging")
    p1_raw, p2_raw = req.participant_ids[0].strip(), req.participant_ids[1].strip()
    p1 = str(ObjectId(p1_raw)) if ObjectId.is_valid(p1_raw) else p1_raw
    p2 = str(ObjectId(p2_raw)) if ObjectId.is_valid(p2_raw) else p2_raw
    if not p1 or not p2 or p1 == p2:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations", status_code=400)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Two distinct participant IDs are required.")

    # Verify both participants exist inside the API key's tenant.
    for pid in (p1, p2):
        base_q = {"_id": ObjectId(pid)} if ObjectId.is_valid(pid) else {"_id": pid}
        found = await db.users.find_one(tenant_query(ctx.tenant_id, base_q), {"_id": 1})
        if not found:
            await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations", status_code=404)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="One or more participants not found in this tenant.")

    existing = await db.conversations.find_one(
        tenant_query(ctx.tenant_id, {"type": "private", "participants": {"$all": [p1, p2], "$size": 2}})
    )
    if existing:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations", status_code=200)
        return JSONResponse(status_code=status.HTTP_200_OK, content=_serialize_v1_conversation(existing))

    now = datetime.now(timezone.utc)
    doc = {
        "tenant_id": ctx.tenant_id,
        "type": "private",
        "participants": [p1, p2],
        "group_id": None,
        "last_message": None,
        "deleted_for": [],
        "created_at": now,
        "updated_at": now,
    }
    res = await db.conversations.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized_conv = _serialize_v1_conversation(doc)
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="conversation.created", payload=serialized_conv, event_id=f"conv:{serialized_conv['id']}:created")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations", status_code=201)
    return serialized_conv


@router.get("/conversations")
async def v1_list_conversations(
    participant_id: Optional[str] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:read")),
):
    db = get_database()
    extra = {}
    if participant_id and participant_id.strip():
        extra["participants"] = participant_id.strip()
    docs = (
        await db.conversations.find(tenant_query(ctx.tenant_id, extra))
        .sort("updated_at", -1)
        .limit(limit)
        .to_list(length=limit)
    )
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations", status_code=200)
    return {"conversations": [_serialize_v1_conversation(d) for d in docs], "count": len(docs)}


@router.get("/conversations/{conversation_id}")
async def v1_get_conversation(
    conversation_id: str,
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:read")),
):
    db = get_database()
    base_q = {"_id": ObjectId(conversation_id)} if ObjectId.is_valid(conversation_id) else {"_id": conversation_id}
    conv = await db.conversations.find_one(tenant_query(ctx.tenant_id, base_q))
    if not conv:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations/{id}", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations/{id}", status_code=200)
    return _serialize_v1_conversation(conv)


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

@router.post("/conversations/{conversation_id}/messages", status_code=status.HTTP_201_CREATED)
async def v1_send_message(
    conversation_id: str,
    req: V1MessageCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    if req.message_type not in _ALLOWED_V1_MSG_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported message_type.")
    db = get_database()
    sender_id = req.sender_id.strip()
    conv = await require_conversation_member(db, conversation_id, sender_id, tenant_id=ctx.tenant_id)
    conv_id_str = str(conv["_id"])

    sender_base = {"_id": ObjectId(sender_id)} if ObjectId.is_valid(sender_id) else {"_id": sender_id}
    sender_doc = await db.users.find_one(
        tenant_query(ctx.tenant_id, sender_base),
        {"full_name": 1, "profile_picture": 1, "signature_emoji": 1, "privacy_settings": 1},
    )
    if sender_doc:
        sender_public = build_public_user_profile(sender_doc, is_self=False, is_contact=False)
        sender_name = sender_public["full_name"] or "User"
        sender_avatar = sender_public["profile_picture"]
        sender_emoji = sender_public["signature_emoji"]
    else:
        sender_name = "User"
        sender_avatar = ""
        sender_emoji = "🚀"

    participants = [str(p) for p in (conv.get("participants") or []) if p is not None]
    online_recipients = [
        p_str for p_str in participants
        if p_str != sender_id and get_user_sids(p_str)
    ]
    delivered_to_list = list(dict.fromkeys([sender_id, *online_recipients]))
    initial_status = "delivered" if online_recipients else "sent"

    now = datetime.now(timezone.utc)
    msg_doc = {
        "tenant_id": ctx.tenant_id,
        "conversation_id": conv_id_str,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_avatar": sender_avatar,
        "sender_emoji": sender_emoji,
        "message_type": req.message_type,
        "content": req.content,
        "attachment": None,
        "reply_to": None,
        "reactions": {},
        "delivered_to": delivered_to_list,
        "read_by": [sender_id],
        "is_edited": False,
        "is_pinned": False,
        "is_starred": False,
        "deleted_for": [],
        "deleted_for_everyone": False,
        "status": initial_status,
        "created_at": now,
    }
    res = await db.messages.insert_one(msg_doc)
    msg_doc["_id"] = res.inserted_id
    msg_id = str(res.inserted_id)

    last_summary = {
        "id": msg_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "content": req.content if req.message_type == "text" else f"[{req.message_type.capitalize()}]",
        "message_type": req.message_type,
        "created_at": now.isoformat(),
    }
    await db.conversations.update_one(
        tenant_query(ctx.tenant_id, {"_id": conv["_id"]}),
        {
            "$set": {"last_message": last_summary, "updated_at": now},
            "$pull": {"deleted_for": {"$in": conv.get("participants", [])}},
        },
    )

    serialized = serialize_doc({**msg_doc, "id": msg_id})
    try:
        seen_participants = set()
        for p_str in participants:
            if p_str in seen_participants:
                continue
            seen_participants.add(p_str)
            await sio.emit("receive_message", serialized, room=f"user:{p_str}")
            if p_str != sender_id:
                await sio.emit("conversation_update", {
                    "conversation_id": conv_id_str,
                    "last_message": last_summary,
                    "unread_increment": True,
                }, room=f"user:{p_str}")
        for recipient_id in online_recipients:
            await sio.emit("message_delivered", {
                "conversation_id": conv_id_str,
                "delivered_to_user_id": recipient_id,
                "message_ids": [msg_id],
            }, room=f"user:{sender_id}")
    except Exception:
        pass

    v1_msg = _serialize_v1_message(msg_doc)
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="message.created", payload=v1_msg, event_id=f"msg:{msg_id}:created")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations/{id}/messages", status_code=201)
    return v1_msg


@router.get("/conversations/{conversation_id}/messages")
async def v1_list_messages(
    conversation_id: str,
    limit: int = Query(50, ge=1, le=100),
    before: Optional[str] = Query(None),
    q: Optional[str] = Query(None, max_length=120),
    ctx: ApiKeyContext = Depends(require_api_scope("messages:read")),
):
    db = get_database()
    base_q = {"_id": ObjectId(conversation_id)} if ObjectId.is_valid(conversation_id) else {"_id": conversation_id}
    conv = await db.conversations.find_one(tenant_query(ctx.tenant_id, base_q))
    if not conv:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations/{id}/messages", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    conv_id_str = str(conv["_id"])
    now = datetime.now(timezone.utc)
    extra = {
        "conversation_id": conv_id_str,
        "deleted_for_everyone": {"$ne": True},
        "$or": [
            {"expires_at": None},
            {"expires_at": {"$exists": False}},
            {"expires_at": {"$gt": now}},
        ],
    }
    if before:
        try:
            extra["created_at"] = {"$lt": datetime.fromisoformat(before.replace("Z", "+00:00"))}
        except ValueError:
            await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations/{id}/messages", status_code=400)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid 'before' ISO-8601 timestamp.")
    if isinstance(q, str) and q.strip():
        extra["content"] = {"$regex": re.escape(q.strip()), "$options": "i"}
    docs = (
        await db.messages.find(tenant_query(ctx.tenant_id, extra))
        .sort("created_at", -1)
        .limit(limit)
        .to_list(length=limit)
    )
    docs.reverse()
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/conversations/{id}/messages", status_code=200)
    return {"messages": [_serialize_v1_message(d) for d in docs], "count": len(docs)}


@router.patch("/conversations/{conversation_id}/messages/{message_id}")
async def v1_edit_message(
    conversation_id: str,
    message_id: str,
    req: V1MessageEditRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    db = get_database()
    sender_id = req.sender_id.strip()
    conv = await require_conversation_member(db, conversation_id, sender_id, tenant_id=ctx.tenant_id)
    conv_id_str = str(conv["_id"])
    msg_q = {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id}
    query = tenant_query(ctx.tenant_id, {**msg_q, "conversation_id": conv_id_str, "deleted_for_everyone": {"$ne": True}})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    if str(msg.get("sender_id")) != sender_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the sender can edit this message.")
    now = datetime.now(timezone.utc)
    await db.messages.update_one(query, {"$set": {"content": req.content, "is_edited": True, "edited_at": now}})
    updated = await db.messages.find_one(query)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="PATCH", path="/api/v1/conversations/{id}/messages/{mid}", status_code=200)
    return _serialize_v1_message(updated)


@router.delete("/conversations/{conversation_id}/messages/{message_id}")
async def v1_delete_message(
    conversation_id: str,
    message_id: str,
    req: V1MessageDeleteRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    db = get_database()
    sender_id = req.sender_id.strip()
    conv = await require_conversation_member(db, conversation_id, sender_id, tenant_id=ctx.tenant_id)
    conv_id_str = str(conv["_id"])
    msg_q = {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id}
    query = tenant_query(ctx.tenant_id, {**msg_q, "conversation_id": conv_id_str})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    if str(msg.get("sender_id")) != sender_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the sender can delete this message.")
    await db.messages.update_one(query, {"$set": {"deleted_for_everyone": True, "content": ""}})
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="DELETE", path="/api/v1/conversations/{id}/messages/{mid}", status_code=200)
    return {"success": True, "id": message_id, "deleted_for_everyone": True}


@router.post("/conversations/{conversation_id}/read")
async def v1_mark_conversation_read(
    conversation_id: str,
    req: V1ReceiptRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    db = get_database()
    uid = req.user_id.strip()
    conv = await require_conversation_member(db, conversation_id, uid, tenant_id=ctx.tenant_id)
    conv_id_str = str(conv["_id"])
    res = await db.messages.update_many(
        tenant_query(ctx.tenant_id, {"conversation_id": conv_id_str, "sender_id": {"$ne": uid}, "read_by": {"$ne": uid}}),
        {"$addToSet": {"read_by": uid, "delivered_to": uid}, "$set": {"status": "read"}},
    )
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations/{id}/read", status_code=200)
    return {"success": True, "updated_count": int(getattr(res, "modified_count", 0))}


@router.post("/conversations/{conversation_id}/delivered")
async def v1_mark_conversation_delivered(
    conversation_id: str,
    req: V1ReceiptRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    db = get_database()
    uid = req.user_id.strip()
    conv = await require_conversation_member(db, conversation_id, uid, tenant_id=ctx.tenant_id)
    conv_id_str = str(conv["_id"])
    res = await db.messages.update_many(
        tenant_query(
            ctx.tenant_id,
            {
                "conversation_id": conv_id_str,
                "sender_id": {"$ne": uid},
                "delivered_to": {"$ne": uid},
                "status": {"$ne": "read"},
            },
        ),
        {"$addToSet": {"delivered_to": uid}, "$set": {"status": "delivered"}},
    )
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/conversations/{id}/delivered", status_code=200)
    return {"success": True, "updated_count": int(getattr(res, "modified_count", 0))}


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

@router.post("/groups", status_code=status.HTTP_201_CREATED)
async def v1_create_group(
    req: V1GroupCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:write")),
):
    db = get_database()
    await require_tenant_feature(db, ctx.tenant_id, "group_messaging")
    creator_id = str(ObjectId(req.creator_id.strip())) if ObjectId.is_valid(req.creator_id.strip()) else req.creator_id.strip()
    members = list(dict.fromkeys([creator_id] + [
        str(ObjectId(m.strip())) if ObjectId.is_valid(m.strip()) else m.strip()
        for m in req.member_ids if m and m.strip()
    ]))
    for pid in members:
        base_q = {"_id": ObjectId(pid)} if ObjectId.is_valid(pid) else {"_id": pid}
        if not await db.users.find_one(tenant_query(ctx.tenant_id, base_q), {"_id": 1}):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="One or more group members not found in this tenant.")
    now = datetime.now(timezone.utc)
    group_doc = {
        "tenant_id": ctx.tenant_id,
        "group_name": req.group_name.strip(),
        "description": (req.description or "").strip(),
        "created_by": creator_id,
        "admins": [creator_id],
        "members": members,
        "created_at": now,
        "updated_at": now,
    }
    gres = await db.groups.insert_one(group_doc)
    gid = str(gres.inserted_id)
    conv_doc = {
        "tenant_id": ctx.tenant_id,
        "type": "group",
        "group_id": gid,
        "group_name": group_doc["group_name"],
        "participants": members,
        "last_message": None,
        "deleted_for": [],
        "created_at": now,
        "updated_at": now,
    }
    cres = await db.conversations.insert_one(conv_doc)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/groups", status_code=201)
    return {
        "id": gid,
        "conversation_id": str(cres.inserted_id),
        "group_name": group_doc["group_name"],
        "members": members,
        "admins": [creator_id],
        "created_at": now.isoformat(),
    }


@router.get("/groups")
async def v1_list_groups(
    limit: int = Query(25, ge=1, le=100),
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:read")),
):
    db = get_database()
    docs = await db.groups.find(tenant_query(ctx.tenant_id)).sort("created_at", -1).limit(limit).to_list(length=limit)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/groups", status_code=200)
    return {
        "groups": [
            {
                "id": str(d["_id"]),
                "group_name": d.get("group_name", ""),
                "description": d.get("description", ""),
                "members": [str(m) for m in (d.get("members") or [])],
                "admins": [str(a) for a in (d.get("admins") or [])],
                "created_at": d.get("created_at").isoformat() if isinstance(d.get("created_at"), datetime) else None,
            }
            for d in docs
        ],
        "count": len(docs),
    }


# ---------------------------------------------------------------------------
# Meetings
# ---------------------------------------------------------------------------

@router.post("/meetings", status_code=status.HTTP_201_CREATED)
async def v1_create_meeting(
    req: V1MeetingCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:write")),
):
    db = get_database()
    await require_tenant_feature(db, ctx.tenant_id, "meetings")
    host_raw = req.host_id.strip()
    host_q = {"_id": ObjectId(host_raw)} if ObjectId.is_valid(host_raw) else {"_id": host_raw}
    host = await db.users.find_one(tenant_query(ctx.tenant_id, host_q), {"_id": 1, "full_name": 1})
    if not host:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Host user not found in this tenant.")
    host_id = str(host["_id"])
    # Validate, canonicalize, and deduplicate every invited_user_id within ctx.tenant_id BEFORE insert.
    canonical_invitees = []
    seen_invitees = set()
    for raw_inv in (req.invited_user_ids or []):
        cleaned_inv = str(raw_inv or "").strip()
        if not cleaned_inv:
            continue
        inv_canon = str(ObjectId(cleaned_inv)) if ObjectId.is_valid(cleaned_inv) else cleaned_inv
        if inv_canon == host_id or inv_canon in seen_invitees:
            continue
        inv_q = {"_id": ObjectId(inv_canon)} if ObjectId.is_valid(inv_canon) else {"_id": inv_canon}
        inv_user = await db.users.find_one(tenant_query(ctx.tenant_id, inv_q), {"_id": 1})
        if not inv_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="One or more invited users were not found in this tenant.",
            )
        seen_invitees.add(inv_canon)
        canonical_invitees.append(inv_canon)

    code = _generate_meeting_code()
    now = datetime.now(timezone.utc)
    doc = {
        "tenant_id": ctx.tenant_id,
        "code": code,
        "title": req.title.strip(),
        "host_id": host_id,
        "host_name": host.get("full_name", "Host"),
        "invited_user_ids": canonical_invitees,
        "participants": [host_id],
        "status": "active",
        "created_at": now,
    }
    await db.meetings.insert_one(doc)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/meetings", status_code=201)
    return {
        "code": code,
        "title": doc["title"],
        "host_id": host_id,
        "invited_user_ids": canonical_invitees,
        "status": "active",
        "created_at": now.isoformat(),
    }


@router.get("/meetings/{code}")
async def v1_get_meeting(
    code: str,
    ctx: ApiKeyContext = Depends(require_api_scope("conversations:read")),
):
    db = get_database()
    doc = await db.meetings.find_one(tenant_query(ctx.tenant_id, {"code": code.strip().lower()}))
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found.")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/meetings/{code}", status_code=200)
    return {
        "code": doc.get("code"),
        "title": doc.get("title", ""),
        "host_id": str(doc.get("host_id", "")),
        "status": doc.get("status", "active"),
        "participants": [str(p) for p in (doc.get("participants") or [])],
        "created_at": doc.get("created_at").isoformat() if isinstance(doc.get("created_at"), datetime) else None,
    }


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------

@router.post("/users/{user_id}/contacts", status_code=status.HTTP_201_CREATED)
async def v1_add_contact(
    user_id: str,
    req: V1ContactCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("contacts:write")),
):
    db = get_database()
    owner_base = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    owner = await db.users.find_one(tenant_query(ctx.tenant_id, owner_base), {"_id": 1, "phone_number": 1})
    if not owner:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    phone = clean_phone_number(req.country_code, req.mobile_number)
    if not validate_phone_number(phone):
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=400)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid mobile number.")

    if owner.get("phone_number") and str(owner.get("phone_number")).strip() == phone:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=400)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Users cannot add themselves as a contact.")

    owner_id = str(owner["_id"])
    existing_contact = await db.contacts.find_one(tenant_query(ctx.tenant_id, {"owner_id": owner_id, "phone_number": phone}), {"_id": 1})
    if existing_contact:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=409)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Contact already exists for this user.")

    reg_user = await db.users.find_one(tenant_query(ctx.tenant_id, {"phone_number": phone}), {"_id": 1})
    now = datetime.now(timezone.utc)
    doc = {
        "tenant_id": ctx.tenant_id,
        "owner_id": owner_id,
        "contact_name": req.contact_name.strip(),
        "contact_emoji": req.contact_emoji or "",
        "phone_number": phone,
        "country_code": req.country_code.strip(),
        "registered_user_id": str(reg_user["_id"]) if reg_user else None,
        "registration_status": "registered" if reg_user else "unregistered",
        "categories": [],
        "created_at": now,
        "updated_at": now,
    }
    try:
        res = await db.contacts.insert_one(doc)
    except DuplicateKeyError:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=409)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Contact already exists for this user.")
    contact_payload = {
        "id": str(res.inserted_id),
        "owner_id": owner_id,
        "contact_name": doc["contact_name"],
        "phone_number": doc["phone_number"],
        "registration_status": doc["registration_status"],
        "registered_user_id": doc["registered_user_id"],
    }
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="contact.created", payload=contact_payload, event_id=f"contact:{contact_payload['id']}:created")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/users/{id}/contacts", status_code=201)
    return contact_payload


@router.get("/users/{user_id}/contacts")
async def v1_list_contacts(
    user_id: str,
    ctx: ApiKeyContext = Depends(require_api_scope("contacts:read")),
):
    db = get_database()
    owner_base = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    owner = await db.users.find_one(tenant_query(ctx.tenant_id, owner_base), {"_id": 1})
    if not owner:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    docs = await db.contacts.find(tenant_query(ctx.tenant_id, {"owner_id": str(owner["_id"])})).to_list(length=500)
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="GET", path="/api/v1/users/{id}/contacts", status_code=200)
    return {
        "contacts": [
            {
                "id": str(d["_id"]),
                "owner_id": str(d.get("owner_id", "")),
                "contact_name": d.get("contact_name", ""),
                "phone_number": d.get("phone_number", ""),
                "registration_status": d.get("registration_status", "unregistered"),
                "registered_user_id": d.get("registered_user_id"),
            }
            for d in docs
        ],
        "count": len(docs),
    }


@router.delete("/users/{user_id}/contacts/{contact_id}")
async def v1_delete_contact(
    user_id: str,
    contact_id: str,
    ctx: ApiKeyContext = Depends(require_api_scope("contacts:write")),
):
    db = get_database()
    owner_base = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    owner = await db.users.find_one(tenant_query(ctx.tenant_id, owner_base), {"_id": 1})
    if not owner:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="DELETE", path="/api/v1/users/{id}/contacts/{cid}", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    owner_id = str(owner["_id"])
    cid_q = {"_id": ObjectId(contact_id)} if ObjectId.is_valid(contact_id) else {"_id": contact_id}
    res = await db.contacts.delete_one(tenant_query(ctx.tenant_id, {**cid_q, "owner_id": owner_id}))
    if getattr(res, "deleted_count", 0) < 1:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="DELETE", path="/api/v1/users/{id}/contacts/{cid}", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found.")
    await dispatch_webhook_event(db, tenant_id=ctx.tenant_id, event_type="contact.deleted", payload={"id": contact_id, "owner_id": owner_id}, event_id=f"contact:{contact_id}:deleted")
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="DELETE", path="/api/v1/users/{id}/contacts/{cid}", status_code=200)
    return {"success": True, "id": contact_id}


# ---------------------------------------------------------------------------
# Real-time Socket.IO Short-Lived Token Issuance
# ---------------------------------------------------------------------------

@router.post("/realtime/tokens")
async def v1_issue_realtime_token(
    req: V1RealtimeTokenRequest,
    ctx: ApiKeyContext = Depends(require_api_scope("realtime:token")),
):
    """Issue a short-lived end-user Socket.IO JWT so browsers never hold server API keys."""
    db = get_database()
    uid = req.user_id.strip()
    user_base = {"_id": ObjectId(uid)} if ObjectId.is_valid(uid) else {"_id": uid}
    user_doc = await db.users.find_one(
        tenant_query(ctx.tenant_id, user_base),
        {"_id": 1, "token_version": 1, "tenant_id": 1, "role": 1},
    )
    if not user_doc:
        await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/realtime/tokens", status_code=404)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found in this tenant.")

    ttl = max(60, min(int(req.ttl_seconds or 300), 900))
    token = create_socket_token(
        subject=str(user_doc["_id"]),
        ttl_seconds=ttl,
        token_version=get_user_token_version(user_doc),
        tenant_id=ctx.tenant_id,
    )
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/realtime/tokens", status_code=200)
    return {
        "socket_token": token,
        "token_type": "bearer",
        "expires_in_seconds": ttl,
        "tenant_id": ctx.tenant_id,
        "user_id": str(user_doc["_id"]),
    }


# ---------------------------------------------------------------------------
# Webhooks & Usage Metadata
# ---------------------------------------------------------------------------

@router.get("/webhooks/events")
async def v1_list_webhook_events(ctx: ApiKeyContext = Depends(require_api_scope("webhooks:read"))):
    return {"events": sorted(SUPPORTED_WEBHOOK_EVENTS)}


@router.get("/usage")
async def v1_get_usage(
    hours: int = Query(24, ge=1, le=720),
    ctx: ApiKeyContext = Depends(require_api_scope("usage:read")),
):
    db = get_database()
    return await get_api_usage_stats(db, ctx.tenant_id, hours=hours)


# ---------------------------------------------------------------------------
# Hardened Tenant-Scoped File Uploads (reuses core upload validators)
# ---------------------------------------------------------------------------

@router.post("/uploads", status_code=status.HTTP_201_CREATED)
async def v1_upload_file(
    file: UploadFile = File(...),
    category: str = Form("media"),
    owner_id: str = Form(...),
    ctx: ApiKeyContext = Depends(require_api_scope("messages:write")),
):
    """Upload an image/video/avatar scoped strictly to the API key's tenant."""
    from app.api.uploads import (
        MAX_MEDIA_SIZE,
        MAX_PROFILE_SIZE,
        _IMAGE_EXT_TO_MIME,
        _VIDEO_EXT_TO_MIME,
        _detect_image,
        _detect_video,
        _extract_extension,
        _sanitize_id_fragment,
        _stream_validated_upload,
    )

    cat = (category or "").strip().lower()
    if cat not in ("avatars", "media"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Category must be 'avatars' or 'media'.",
        )

    db = get_database()
    owner_raw = (owner_id or "").strip()
    owner_q = {"_id": ObjectId(owner_raw)} if ObjectId.is_valid(owner_raw) else {"_id": owner_raw}
    owner = await db.users.find_one(tenant_query(ctx.tenant_id, owner_q), {"_id": 1})
    if not owner:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Owner user not found in this tenant.")
    owner_canon = str(owner["_id"])

    if cat == "avatars":
        ext = _extract_extension(file.filename, default_ext=".jpg")
        if ext not in _IMAGE_EXT_TO_MIME:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only JPG, PNG, GIF, and WEBP images are allowed.")

        def _validate(first_chunk: bytes):
            detected = _detect_image(first_chunk)
            if not detected:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File content does not match a valid image format.")
            canonical_ext, mime_type = detected
            return canonical_ext, {"mime_type": mime_type}

        safe_uid = _sanitize_id_fragment(owner_canon)
        filename, _, file_size, meta = await _stream_validated_upload(
            file=file,
            subdir="avatars",
            build_filename=lambda canonical_ext: f"avatar_{safe_uid}_{uuid.uuid4().hex}{canonical_ext}",
            validate_first_chunk=_validate,
            max_size=MAX_PROFILE_SIZE,
        )
    else:
        ext = _extract_extension(file.filename)
        if ext not in _IMAGE_EXT_TO_MIME and ext not in _VIDEO_EXT_TO_MIME:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only supported image and video files are allowed.")

        def _validate(first_chunk: bytes):
            if ext in _IMAGE_EXT_TO_MIME:
                detected = _detect_image(first_chunk)
                if not detected:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File content does not match a valid image format.")
                canonical_ext, mime_type = detected
                return canonical_ext, {"mime_type": mime_type}
            detected = _detect_video(first_chunk)
            if not detected:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File content does not match a valid video format.")
            canonical_ext, mime_type = detected
            return canonical_ext, {"mime_type": mime_type}

        filename, _, file_size, meta = await _stream_validated_upload(
            file=file,
            subdir="media",
            build_filename=lambda canonical_ext: f"media_{uuid.uuid4().hex}{canonical_ext}",
            validate_first_chunk=_validate,
            max_size=MAX_MEDIA_SIZE,
        )

    url = f"/api/v1/uploads/{cat}/{filename}"
    try:
        await db.uploads.insert_one({
            "tenant_id": ctx.tenant_id,
            "owner_id": owner_canon,
            "category": cat,
            "filename": filename,
            "url": url,
            "mime_type": meta["mime_type"],
            "file_size": file_size,
            "created_at": datetime.now(timezone.utc),
        })
    except Exception:
        from app.api.uploads import _safe_dest_path
        try:
            os.remove(_safe_dest_path(cat, filename))
        except OSError:
            pass
        raise
    await record_api_usage(db, tenant_id=ctx.tenant_id, key_id=ctx.key_id, method="POST", path="/api/v1/uploads", status_code=201)
    return {
        "url": url,
        "category": cat,
        "filename": filename,
        "mime_type": meta["mime_type"],
        "file_size": file_size,
    }


@router.get("/uploads/{category}/{filename}")
async def v1_download_upload(
    category: str,
    filename: str,
    ctx: ApiKeyContext = Depends(require_api_scope("messages:read")),
):
    """Download a tenant-owned uploaded file via API key authentication."""
    from app.api.uploads import _safe_dest_path

    if category not in ("avatars", "media"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    db = get_database()
    meta = await db.uploads.find_one(
        tenant_query(ctx.tenant_id, {"category": category, "filename": filename})
    )
    if not meta:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    dest_path = _safe_dest_path(category, filename)
    if not os.path.isfile(dest_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    return FileResponse(dest_path, media_type=meta.get("mime_type") or "application/octet-stream", headers=headers)
