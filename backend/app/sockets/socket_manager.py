import socketio
import logging
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit
from bson import ObjectId
from fastapi import HTTPException
from app.core.authz import (
    build_public_user_profile,
    get_related_peer_ids,
    is_privacy_field_visible,
    require_conversation_member,
)
from app.core.config import settings
from app.core.security import decode_token, is_token_version_valid
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    is_token_tenant_valid,
    normalize_doc_tenant_id,
    require_active_tenant,
    tenant_matches,
    tenant_query,
)
from app.database.mongodb import get_database

logger = logging.getLogger("lax360.socket")

_DEFAULT_ALLOWED_SOCKET_ORIGINS = (
    "https://chatbox-confab.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
)


def _normalize_exact_origin(raw_origin) -> Optional[str]:
    """Return a validated exact origin string (whitespace/trailing-slash stripped) or None."""
    if not isinstance(raw_origin, str):
        return None
    cleaned = raw_origin.strip().rstrip("/")
    if not cleaned or "*" in cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def _build_allowed_socket_origins(extra_origins) -> list[str]:
    """Build a deduplicated exact-origin allowlist for Socket.IO/Engine.IO CORS."""
    allowlist: list[str] = []
    seen: set[str] = set()
    for candidate in (*_DEFAULT_ALLOWED_SOCKET_ORIGINS, *(extra_origins or ())):
        normalized = _normalize_exact_origin(candidate)
        if normalized and normalized not in seen:
            seen.add(normalized)
            allowlist.append(normalized)
    return allowlist


# Exact-origin allowlist enforced by Engine.IO/Socket.IO (socketio.ASGIApp wraps FastAPI,
# so /socket.io handshakes and WebSocket upgrades do NOT pass through FastAPI CORSMiddleware).
allowed_socket_origins = _build_allowed_socket_origins(settings.CORS_ORIGINS)

sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=allowed_socket_origins,
    logger=False,
    engineio_logger=False
)

# Active connected users: user_id -> set of sid
connected_users = {}
# Socket ID -> user_id
sid_to_user = {}
# Socket ID -> validated tenant_id (Phase 1 multi-tenant isolation)
sid_to_tenant = {}
# Active meeting rooms: meeting_code -> { sid: participant_dict }
meeting_rooms = {}

def get_user_sids(user_id: str) -> set:
    return connected_users.get(str(user_id), set())

def get_meeting_participant_count(code: str) -> int:
    room = meeting_rooms.get(str(code).lower())
    return len(room) if room else 0

async def disconnect_tenant_sids(tenant_id: str) -> int:
    """Forcibly disconnect all live Socket.IO SIDs belonging to a suspended/disabled tenant."""
    target_tid = str(tenant_id or "").strip().lower()
    if not target_tid:
        return 0
    sids_to_drop = [s for s, tid in list(sid_to_tenant.items()) if str(tid).strip().lower() == target_tid]
    for drop_sid in sids_to_drop:
        await _leave_all_meetings_for_sid(drop_sid)
        uid = sid_to_user.pop(drop_sid, None)
        sid_to_tenant.pop(drop_sid, None)
        if uid and uid in connected_users:
            connected_users[uid].discard(drop_sid)
            if not connected_users[uid]:
                connected_users.pop(uid, None)
        try:
            await sio.emit("tenant_suspended", {"tenant_id": target_tid}, to=drop_sid)
        except Exception:
            pass
        try:
            await sio.disconnect(drop_sid)
        except Exception:
            pass
    return len(sids_to_drop)


async def _emit_scoped_user_status(
    db,
    user_id: str,
    *,
    privacy_settings: Optional[dict],
    online: bool,
    last_seen: Optional[str] = None,
    tenant_id: Optional[str] = None,
):
    """Emit user_status strictly to authorized related peers within the same tenant."""
    privacy = privacy_settings if isinstance(privacy_settings, dict) else {}
    online_setting = privacy.get("online_status")

    # Fast-path fail-closed check: if even a saved contact cannot see online_status, nobody can.
    if not is_privacy_field_visible(online_setting, is_self=False, is_contact=True):
        return

    peer_ids, saved_contact_ids = await get_related_peer_ids(db, user_id, tenant_id=tenant_id)
    if not peer_ids:
        return

    uid = str(user_id)
    for peer_id in peer_ids:
        p_str = str(peer_id)
        if not p_str or p_str == uid:
            continue
        is_contact = p_str in saved_contact_ids
        if not is_privacy_field_visible(online_setting, is_self=False, is_contact=is_contact):
            continue

        payload = {"user_id": uid, "online": bool(online)}
        if not online and last_seen is not None:
            if is_privacy_field_visible(privacy.get("last_seen"), is_self=False, is_contact=is_contact):
                payload["last_seen"] = last_seen

        await sio.emit("user_status", payload, room=f"user:{p_str}")

async def _leave_all_meetings_for_sid(sid: str):
    """Remove a disconnecting sid from any meeting rooms it belonged to."""
    empty_codes = []
    for code, peers in list(meeting_rooms.items()):
        if sid in peers:
            removed = peers.pop(sid, None)
            await sio.emit(
                "meeting_peer_left",
                {"code": code, "sid": sid, "user_id": removed.get("user_id") if removed else None},
                room=f"meeting:{code}"
            )
            try:
                await sio.leave_room(sid, f"meeting:{code}")
            except Exception:
                pass
            if not peers:
                empty_codes.append(code)
    for code in empty_codes:
        meeting_rooms.pop(code, None)

@sio.event
async def connect(sid, environ, auth=None):
    token = None
    if auth and isinstance(auth, dict):
        token = auth.get("token")
    if not token and "QUERY_STRING" in environ:
        from urllib.parse import parse_qs
        qs = parse_qs(environ["QUERY_STRING"])
        if "token" in qs:
            token = qs["token"][0]

    if not token:
        logger.warning("Socket connect refused: No token provided for sid=%s", sid)
        return False

    payload = decode_token(token)
    if not payload or payload.get("type") not in ("access", "socket") or not payload.get("sub"):
        logger.warning("Socket connect refused: Invalid or non-access/socket token for sid=%s", sid)
        return False

    user_id = str(payload.get("sub"))

    # Fail closed before registering socket state or joining personal room (M3).
    user_privacy = None
    db_for_status = None
    try:
        db = get_database()
        if db is None:
            logger.warning("Socket connect refused: Database unavailable for sid=%s user=%s", sid, user_id)
            return False
        db_for_status = db
        query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
        user_doc = await db.users.find_one(query, {"_id": 1, "privacy_settings": 1, "token_version": 1, "tenant_id": 1})
        if not isinstance(user_doc, dict):
            logger.warning("Socket connect refused: User not found for sid=%s user=%s", sid, user_id)
            return False
        if not is_token_version_valid(payload, user_doc):
            logger.warning("Socket connect refused: Revoked token version for sid=%s user=%s", sid, user_id)
            return False
        if not is_token_tenant_valid(payload, user_doc):
            logger.warning("Socket connect refused: Tenant mismatch for sid=%s user=%s", sid, user_id)
            return False
        socket_tenant_id = normalize_doc_tenant_id(user_doc)
        if getattr(db, "tenants", None) is not None:
            try:
                await require_active_tenant(db, socket_tenant_id)
            except HTTPException:
                logger.warning("Socket connect refused: Inactive tenant=%s for sid=%s user=%s", socket_tenant_id, sid, user_id)
                return False
        user_privacy = user_doc.get("privacy_settings")
    except Exception as e:
        logger.warning("Socket connect refused: User lookup failed for sid=%s user=%s: %s", sid, user_id, e)
        return False

    sid_to_user[sid] = user_id
    sid_to_tenant[sid] = socket_tenant_id
    if user_id not in connected_users:
        connected_users[user_id] = set()
    connected_users[user_id].add(sid)

    # Automatically join a private user room so we can emit to room `user:<user_id>` easily
    await sio.enter_room(sid, f"user:{user_id}")

    # Update online status in database and mark previously undelivered messages
    user_exists = True
    try:
        await db_for_status.users.update_one(
            query,
            {"$set": {"online_status": True, "last_seen": datetime.now(timezone.utc)}}
        )

        # Mark any previously undelivered messages for this user as delivered (tenant-scoped)
        convs = await db_for_status.conversations.find(
            tenant_query(socket_tenant_id, {"participants": user_id}),
            {"_id": 1}
        ).to_list(length=200)
        conv_ids = [str(c["_id"]) for c in convs]
        if conv_ids:
            pending_msgs = await db_for_status.messages.find(
                tenant_query(
                    socket_tenant_id,
                    {
                        "conversation_id": {"$in": conv_ids},
                        "sender_id": {"$ne": user_id},
                        "delivered_to": {"$ne": user_id},
                        "deleted_for_everyone": {"$ne": True},
                    },
                ),
                {"_id": 1, "conversation_id": 1, "sender_id": 1}
            ).to_list(length=500)
            if pending_msgs:
                pending_ids = [m["_id"] for m in pending_msgs]
                await db_for_status.messages.update_many(
                    {"_id": {"$in": pending_ids}},
                    {
                        "$addToSet": {"delivered_to": user_id},
                        "$set": {"status": "delivered"}
                    }
                )
                # Group by (conversation_id, sender_id) to emit minimal events
                grouped = {}
                for m in pending_msgs:
                    key = (str(m["conversation_id"]), str(m["sender_id"]))
                    grouped.setdefault(key, []).append(str(m["_id"]))
                for (cid, sender_id), msg_ids in grouped.items():
                    await sio.emit(
                        "message_delivered",
                        {
                            "conversation_id": cid,
                            "delivered_to_user_id": user_id,
                            "message_ids": msg_ids,
                        },
                        room=f"user:{sender_id}"
                    )
    except Exception as e:
        logger.warning("Socket user online status update warning: %s", e)

    logger.info("User %s connected on sid %s", user_id, sid)

    # Emit privacy-scoped online presence (fail closed: never broadcast globally)
    if db_for_status is not None and user_exists:
        try:
            await _emit_scoped_user_status(
                db_for_status,
                user_id,
                privacy_settings=user_privacy,
                online=True,
                tenant_id=socket_tenant_id,
            )
        except Exception as e:
            logger.warning("Socket user_status connect emit warning for %s: %s", user_id, e)

@sio.event
async def disconnect(sid):
    await _leave_all_meetings_for_sid(sid)
    user_id = sid_to_user.pop(sid, None)
    socket_tenant_id = sid_to_tenant.pop(sid, None)
    if user_id:
        if user_id in connected_users:
            connected_users[user_id].discard(sid)
            if not connected_users[user_id]:
                del connected_users[user_id]
                # User has no more active tabs -> mark offline
                now_dt = datetime.now(timezone.utc)
                now_iso = now_dt.isoformat()
                try:
                    db = get_database()
                    if db is not None:
                        query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
                        await db.users.update_one(
                            query,
                            {"$set": {"online_status": False, "last_seen": now_dt}}
                        )
                        user_doc = await db.users.find_one(query, {"privacy_settings": 1})
                        if user_doc is not None:
                            await _emit_scoped_user_status(
                                db,
                                user_id,
                                privacy_settings=user_doc.get("privacy_settings"),
                                online=False,
                                last_seen=now_iso,
                                tenant_id=socket_tenant_id,
                            )
                except Exception as e:
                    # Fail safely: never fall back to a global broadcast.
                    logger.warning("Socket user_status disconnect warning for %s: %s", user_id, e)
        logger.info("User %s disconnected from sid %s", user_id, sid)

async def _verify_conversation_member_socket(
    db,
    conversation_id,
    user_id: str,
    *,
    tenant_id: Optional[str] = None,
) -> Optional[dict]:
    """Fail-closed wrapper around require_conversation_member() for Socket.IO handlers."""
    if db is None or not user_id or not conversation_id:
        return None
    try:
        return await require_conversation_member(db, conversation_id, user_id, tenant_id=tenant_id)
    except HTTPException:
        return None
    except Exception as e:
        logger.warning("Socket conversation membership check failed for user=%s: %s", user_id, e)
        return None


@sio.event
async def join_conversation(sid, data):
    raw_uid = sid_to_user.get(sid)
    user_id = _normalize_meeting_uid(raw_uid)
    if not raw_uid or not user_id or not isinstance(data, dict):
        return
    conversation_id = data.get("conversation_id")
    if conversation_id is None or str(conversation_id).strip() == "":
        return
    try:
        db = get_database()
    except Exception as e:
        logger.warning("join_conversation DB unavailable for user=%s: %s", user_id, e)
        return
    conv = await _verify_conversation_member_socket(
        db,
        str(conversation_id).strip(),
        user_id,
        tenant_id=sid_to_tenant.get(sid),
    )
    if not isinstance(conv, dict) or conv.get("_id") is None:
        return
    canonical_conv_id = str(conv["_id"])
    room = f"conv:{canonical_conv_id}"
    if room in sio.rooms(sid):
        return
    await sio.enter_room(sid, room)
    logger.info("User %s (sid=%s) joined %s", user_id, sid, room)

@sio.event
async def leave_conversation(sid, data):
    user_id = sid_to_user.get(sid)
    if not user_id or not isinstance(data, dict):
        return
    conversation_id = data.get("conversation_id")
    if conversation_id:
        room = f"conv:{str(conversation_id)}"
        if room not in sio.rooms(sid):
            return
        await sio.leave_room(sid, room)
        logger.info("User %s (sid=%s) left %s", user_id, sid, room)

@sio.event
async def typing_start(sid, data):
    raw_uid = sid_to_user.get(sid)
    user_id = _normalize_meeting_uid(raw_uid)
    if not raw_uid or not user_id or not isinstance(data, dict):
        return
    conversation_id = data.get("conversation_id")
    if conversation_id is None or str(conversation_id).strip() == "":
        return
    try:
        db = get_database()
    except Exception as e:
        logger.warning("typing_start DB unavailable for user=%s: %s", user_id, e)
        return
    conv = await _verify_conversation_member_socket(
        db,
        str(conversation_id).strip(),
        user_id,
        tenant_id=sid_to_tenant.get(sid),
    )
    if not isinstance(conv, dict) or conv.get("_id") is None:
        return
    canonical_conv_id = str(conv["_id"])
    # Never trust client-supplied user_name; fetch authoritative full_name from MongoDB.
    user_name = "Someone"
    try:
        u_query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
        u = await db.users.find_one(u_query, {"full_name": 1})
        if isinstance(u, dict) and u.get("full_name"):
            user_name = str(u["full_name"])
    except Exception as e:
        logger.warning("typing_start user lookup failed for user=%s: %s", user_id, e)
    await sio.emit(
        "user_typing",
        {"conversation_id": canonical_conv_id, "user_id": user_id, "user_name": user_name, "is_typing": True},
        room=f"conv:{canonical_conv_id}",
        skip_sid=sid
    )

@sio.event
async def typing_stop(sid, data):
    raw_uid = sid_to_user.get(sid)
    user_id = _normalize_meeting_uid(raw_uid)
    if not raw_uid or not user_id or not isinstance(data, dict):
        return
    conversation_id = data.get("conversation_id")
    if conversation_id is None or str(conversation_id).strip() == "":
        return
    try:
        db = get_database()
    except Exception as e:
        logger.warning("typing_stop DB unavailable for user=%s: %s", user_id, e)
        return
    conv = await _verify_conversation_member_socket(
        db,
        str(conversation_id).strip(),
        user_id,
        tenant_id=sid_to_tenant.get(sid),
    )
    if not isinstance(conv, dict) or conv.get("_id") is None:
        return
    canonical_conv_id = str(conv["_id"])
    await sio.emit(
        "user_typing",
        {"conversation_id": canonical_conv_id, "user_id": user_id, "is_typing": False},
        room=f"conv:{canonical_conv_id}",
        skip_sid=sid
    )

@sio.event
async def mark_delivered(sid, data):
    raw_uid = sid_to_user.get(sid)
    user_id = _normalize_meeting_uid(raw_uid)
    if not raw_uid or not user_id or not isinstance(data, dict):
        return
    message_id = data.get("message_id")
    client_conv_id = data.get("conversation_id")
    if message_id is None or str(message_id).strip() == "":
        return
    try:
        db = get_database()
        if db is None:
            return
        msg_id_str = str(message_id).strip()
        query = {"_id": ObjectId(msg_id_str)} if ObjectId.is_valid(msg_id_str) else {"_id": msg_id_str}
        msg = await db.messages.find_one(
            query,
            {"_id": 1, "sender_id": 1, "conversation_id": 1, "delivered_to": 1, "status": 1, "deleted_for_everyone": 1, "tenant_id": 1},
        )
        if not isinstance(msg, dict) or msg.get("_id") is None:
            return
        if msg.get("deleted_for_everyone") is True:
            return
        caller_tenant = sid_to_tenant.get(sid)
        if caller_tenant is not None and not tenant_matches(msg, caller_tenant):
            return
        msg_conv_id = msg.get("conversation_id")
        if msg_conv_id is None or str(msg_conv_id).strip() == "":
            return
        msg_conv_norm = _normalize_meeting_uid(msg_conv_id)
        if client_conv_id is not None and str(client_conv_id).strip() != "":
            if _normalize_meeting_uid(client_conv_id) != msg_conv_norm:
                return
        sender_id_norm = _normalize_meeting_uid(msg.get("sender_id"))
        if not sender_id_norm or sender_id_norm == user_id:
            return
        conv = await _verify_conversation_member_socket(db, str(msg_conv_id), user_id, tenant_id=caller_tenant)
        if not isinstance(conv, dict) or conv.get("_id") is None:
            return
        canonical_conv_id = str(conv["_id"])
        delivered_raw = msg.get("delivered_to")
        delivered_norm = {_normalize_meeting_uid(u) for u in delivered_raw if u is not None} if isinstance(delivered_raw, list) else set()
        if user_id not in delivered_norm:
            update_fields = {"$addToSet": {"delivered_to": user_id}}
            if msg.get("status") != "read":
                update_fields["$set"] = {"status": "delivered"}
            update_res = await db.messages.update_one(
                {"_id": msg["_id"], "conversation_id": msg_conv_id},
                update_fields,
            )
            if update_res is not None and getattr(update_res, "matched_count", 1) < 1:
                return
        await sio.emit(
            "message_delivered",
            {
                "conversation_id": canonical_conv_id,
                "delivered_to_user_id": user_id,
                "message_ids": [str(msg["_id"])],
            },
            room=f"user:{sender_id_norm}"
        )
    except Exception as e:
        logger.warning("Socket mark_delivered warning for msg=%s: %s", message_id, e)

def _normalize_meeting_uid(raw_id) -> str:
    """Strip whitespace and canonicalize valid ObjectId hex strings to lowercase."""
    id_str = str(raw_id).strip() if raw_id is not None else ""
    if id_str and ObjectId.is_valid(id_str):
        return str(ObjectId(id_str))
    return id_str


async def _get_owners_who_saved_viewer(db, owner_ids: list[str], viewer_id: str) -> set[str]:
    """Return owner IDs that saved viewer_id in their own contacts (fails closed on error)."""
    owners = [str(oid) for oid in owner_ids if oid and str(oid) != str(viewer_id)]
    if not owners or not viewer_id:
        return set()
    try:
        rows = await db.contacts.find(
            {
                "owner_id": {"$in": owners},
                "registered_user_id": str(viewer_id),
            },
            {"owner_id": 1},
        ).to_list(length=len(owners))
        return {_normalize_meeting_uid(r.get("owner_id")) for r in rows if r.get("owner_id")}
    except Exception as e:
        logger.warning("Meeting contact privacy lookup failed for viewer=%s: %s", viewer_id, e)
        return set()


async def _get_owner_saved_viewers(db, owner_id: str, viewer_ids: list[str]) -> set[str]:
    """Return viewer IDs that owner_id saved in their own contacts (fails closed on error)."""
    viewers = [str(vid) for vid in viewer_ids if vid and str(vid) != str(owner_id)]
    if not viewers or not owner_id:
        return set()
    try:
        rows = await db.contacts.find(
            {
                "owner_id": str(owner_id),
                "registered_user_id": {"$in": viewers},
            },
            {"registered_user_id": 1},
        ).to_list(length=len(viewers))
        return {_normalize_meeting_uid(r.get("registered_user_id")) for r in rows if r.get("registered_user_id")}
    except Exception as e:
        logger.warning("Meeting owner contact privacy lookup failed for owner=%s: %s", owner_id, e)
        return set()


def _profile_picture_setting(user_doc: dict) -> str:
    privacy = user_doc.get("privacy_settings") if isinstance(user_doc, dict) else None
    if not isinstance(privacy, dict):
        return "everyone"
    return str(privacy.get("profile_picture") or "everyone").strip().lower()


# Multi-party Meeting Room & WebRTC Mesh Signaling Events (Google Meet / Teams style)
@sio.event
async def meeting_join(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    if not code:
        return

    raw_uid = sid_to_user.get(sid)
    user_id = _normalize_meeting_uid(raw_uid)
    if not raw_uid or not user_id or not ObjectId.is_valid(user_id):
        await sio.emit("meeting_error", {"code": code, "message": "Authentication required to join this meeting."}, to=sid)
        return

    # Fail closed on missing DB, lookup exceptions, missing user, or missing/malformed meeting.
    try:
        db = get_database()
        if db is None:
            await sio.emit("meeting_error", {"code": code, "message": "Unable to verify meeting access right now."}, to=sid)
            return

        u = await db.users.find_one(
            {"_id": ObjectId(user_id)},
            {"full_name": 1, "profile_picture": 1, "signature_emoji": 1, "privacy_settings": 1},
        )
        if not isinstance(u, dict):
            await sio.emit("meeting_error", {"code": code, "message": "Authenticated user account not found."}, to=sid)
            return

        meeting = await db.meetings.find_one({"code": code})
        if not isinstance(meeting, dict) or "_id" not in meeting:
            await sio.emit("meeting_error", {"code": code, "message": "Meeting not found."}, to=sid)
            return
        caller_tenant = sid_to_tenant.get(sid)
        if caller_tenant is not None and not tenant_matches(meeting, caller_tenant):
            await sio.emit("meeting_error", {"code": code, "message": "Meeting not found."}, to=sid)
            return
    except Exception as e:
        logger.warning("meeting_join DB lookup failed for code=%s user=%s: %s", code, user_id, e)
        await sio.emit("meeting_error", {"code": code, "message": "Unable to verify meeting access right now."}, to=sid)
        return

    host_norm = _normalize_meeting_uid(meeting.get("host_id"))
    is_host = bool(host_norm and user_id == host_norm)

    # Mandatory revocation denial takes precedence over host-less invite, history, and link-join flags.
    if not is_host:
        raw_removed = meeting.get("removed_user_ids")
        if raw_removed is not None:
            if not isinstance(raw_removed, list):
                await sio.emit("meeting_error", {"code": code, "message": "You are not authorized to join this meeting."}, to=sid)
                return
            removed_ids = {_normalize_meeting_uid(r) for r in raw_removed if r is not None}
            if user_id in removed_ids:
                await sio.emit("meeting_error", {"code": code, "message": "You have been removed from this meeting by the host."}, to=sid)
                return

    if meeting.get("status") == "ended":
        await sio.emit("meeting_error", {"code": code, "message": "This meeting has already ended."}, to=sid)
        return
    if meeting.get("is_locked") and not is_host:
        await sio.emit("meeting_error", {"code": code, "message": "This meeting is locked by the host."}, to=sid)
        return

    if not is_host:
        raw_invited = meeting.get("invited_user_ids")
        if raw_invited is not None and not isinstance(raw_invited, list):
            await sio.emit("meeting_error", {"code": code, "message": "You are not authorized to join this meeting."}, to=sid)
            return
        invited_ids = {_normalize_meeting_uid(i) for i in raw_invited if i is not None} if isinstance(raw_invited, list) else set()
        is_invited = user_id in invited_ids
        if not is_invited:
            allow_link_join = meeting.get("allow_link_join", True)
            if not isinstance(allow_link_join, bool) or not allow_link_join:
                await sio.emit("meeting_error", {"code": code, "message": "Only invited participants can join this meeting."}, to=sid)
                return

    # Persist join metadata strictly AFTER authorization succeeds; fail closed on DB error.
    try:
        now = datetime.now(timezone.utc)
        updates = {"$addToSet": {"participants_history": user_id}}
        set_fields = {}
        if meeting.get("status") != "live":
            set_fields["status"] = "live"
        if not meeting.get("started_at"):
            set_fields["started_at"] = now
        if set_fields:
            updates["$set"] = set_fields
        await db.meetings.update_one({"_id": meeting["_id"]}, updates)
    except Exception as e:
        logger.warning("meeting_join DB update failed for code=%s user=%s: %s", code, user_id, e)
        await sio.emit("meeting_error", {"code": code, "message": "Unable to join meeting right now."}, to=sid)
        return

    # Never trust client-supplied user_name, user_avatar, or user_emoji (even as fallback).
    # Store ONLY a public-sanitized avatar in meeting_rooms so future events cannot leak hidden avatars.
    public_profile = build_public_user_profile(u, is_self=False, is_contact=False)
    user_name = public_profile.get("full_name") or "Lax360 User"
    public_avatar = public_profile.get("profile_picture") or ""
    user_emoji = public_profile.get("signature_emoji") or "🚀"

    room_name = f"meeting:{code}"
    peers = meeting_rooms.setdefault(code, {})
    already_joined = sid in peers
    existing_peers = [p for psid, p in peers.items() if psid != sid]

    participant = {
        "sid": sid,
        "user_id": user_id,
        "name": user_name,
        "avatar": public_avatar,
        "emoji": user_emoji,
        "mic_on": bool(data.get("mic_on", True)),
        "cam_on": bool(data.get("cam_on", True)),
        "screen_sharing": bool(data.get("screen_sharing", False)),
        "hand_raised": peers[sid].get("hand_raised", False) if already_joined else False,
        "is_host": is_host,
        "joined_at": peers[sid].get("joined_at", datetime.now(timezone.utc).isoformat()) if already_joined else datetime.now(timezone.utc).isoformat(),
    }
    # Enter the Socket.IO room BEFORE mutating meeting_rooms so enter_room failures leave no stale entry.
    await sio.enter_room(sid, room_name)
    peers[sid] = participant

    logger.info("Meeting %s: %s (sid=%s) joined (%d participants)", code, user_name, sid, len(peers))

    # Build viewer-specific peer avatars for the joining participant (meeting_participants).
    peers_for_joiner = []
    if existing_peers:
        existing_uids = list({
            _normalize_meeting_uid(p.get("user_id"))
            for p in existing_peers
            if isinstance(p, dict) and p.get("user_id")
        })
        existing_user_docs = {}
        try:
            obj_ids = [ObjectId(uid) for uid in existing_uids if ObjectId.is_valid(uid)]
            if obj_ids:
                docs = await db.users.find(
                    {"_id": {"$in": obj_ids}},
                    {"full_name": 1, "profile_picture": 1, "signature_emoji": 1, "privacy_settings": 1},
                ).to_list(length=len(obj_ids))
                for d in docs:
                    if isinstance(d, dict) and d.get("_id") is not None:
                        existing_user_docs[_normalize_meeting_uid(d["_id"])] = d
        except Exception as e:
            logger.warning("Meeting peer profile lookup failed for code=%s: %s", code, e)

        contacts_owner_ids = [
            uid for uid, d in existing_user_docs.items()
            if uid != user_id and _profile_picture_setting(d) == "contacts"
        ]
        owners_who_saved_me = await _get_owners_who_saved_viewer(db, contacts_owner_ids, user_id)

        for p in existing_peers:
            p_copy = dict(p)
            p_uid = _normalize_meeting_uid(p.get("user_id"))
            p_doc = existing_user_docs.get(p_uid)
            if p_doc is not None:
                p_is_self = (p_uid == user_id)
                p_is_contact = (not p_is_self and p_uid in owners_who_saved_me)
                p_copy["avatar"] = build_public_user_profile(
                    p_doc, is_self=p_is_self, is_contact=p_is_contact
                ).get("profile_picture", "")
            else:
                p_copy["avatar"] = ""
            peers_for_joiner.append(p_copy)

    # Send viewer-specific existing participants list to the joining peer
    await sio.emit(
        "meeting_participants",
        {"code": code, "self_sid": sid, "is_host": is_host, "peers": peers_for_joiner},
        to=sid
    )
    # Emit viewer-specific meeting_peer_joined to each existing peer (never a single shared unsanitized broadcast)
    if not already_joined and existing_peers:
        newcomer_pic_setting = _profile_picture_setting(u)
        recipient_uids = list({
            _normalize_meeting_uid(p.get("user_id"))
            for p in existing_peers
            if isinstance(p, dict) and p.get("user_id")
        })
        newcomer_saved_peers = (
            await _get_owner_saved_viewers(db, user_id, recipient_uids)
            if newcomer_pic_setting == "contacts"
            else set()
        )
        for p in existing_peers:
            p_sid = p.get("sid") if isinstance(p, dict) else None
            if not p_sid or p_sid == sid:
                continue
            p_uid = _normalize_meeting_uid(p.get("user_id"))
            p_is_self = (p_uid == user_id)
            p_is_contact = (not p_is_self and p_uid in newcomer_saved_peers)
            peer_payload = dict(participant)
            peer_payload["avatar"] = build_public_user_profile(
                u, is_self=p_is_self, is_contact=p_is_contact
            ).get("profile_picture", "")
            await sio.emit(
                "meeting_peer_joined",
                {"code": code, "peer": peer_payload},
                to=p_sid,
            )

@sio.event
async def meeting_leave(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    if not code:
        return
    peers = meeting_rooms.get(code)
    if peers and sid in peers:
        removed = peers.pop(sid, None)
        await sio.emit(
            "meeting_peer_left",
            {"code": code, "sid": sid, "user_id": removed.get("user_id") if removed else None},
            room=f"meeting:{code}",
            skip_sid=sid
        )
        if not peers:
            meeting_rooms.pop(code, None)
    try:
        await sio.leave_room(sid, f"meeting:{code}")
    except Exception:
        pass

@sio.event
async def meeting_signal(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    target_sid = data.get("target_sid")
    signal = data.get("signal")
    if not code or not isinstance(target_sid, str) or not target_sid.strip() or not signal:
        return
    target_sid = target_sid.strip()
    if target_sid == sid:
        return

    # Sender and target identities must come exclusively from server-side authenticated mappings.
    raw_sender_uid = sid_to_user.get(sid)
    sender_uid = _normalize_meeting_uid(raw_sender_uid)
    if not raw_sender_uid or not sender_uid or not ObjectId.is_valid(sender_uid):
        return

    peers = meeting_rooms.get(code)
    if not isinstance(peers, dict) or sid not in peers or target_sid not in peers:
        return

    raw_target_uid = sid_to_user.get(target_sid)
    target_uid = _normalize_meeting_uid(raw_target_uid)
    if not raw_target_uid or not target_uid or not ObjectId.is_valid(target_uid):
        return

    sender_peer = peers.get(sid)
    target_peer = peers.get(target_sid)
    if not isinstance(sender_peer, dict) or not isinstance(target_peer, dict):
        return
    if sender_peer.get("user_id") is not None and _normalize_meeting_uid(sender_peer.get("user_id")) != sender_uid:
        return
    if target_peer.get("user_id") is not None and _normalize_meeting_uid(target_peer.get("user_id")) != target_uid:
        return

    # Enforce tenant isolation for WebRTC signaling relay (Phase 1)
    sender_tenant = sid_to_tenant.get(sid)
    target_tenant = sid_to_tenant.get(target_sid)
    if sender_tenant is not None and target_tenant is not None and sender_tenant != target_tenant:
        return

    # Fail closed on missing DB, missing/ended meeting, malformed revocation list, or DB error.
    try:
        db = get_database()
        if db is None:
            return
        meeting = await db.meetings.find_one(
            {"code": code},
            {"_id": 1, "host_id": 1, "status": 1, "removed_user_ids": 1, "tenant_id": 1},
        )
        if not isinstance(meeting, dict) or "_id" not in meeting:
            return
        if sender_tenant is not None and not tenant_matches(meeting, sender_tenant):
            return
        if meeting.get("status") == "ended":
            return
        host_norm = _normalize_meeting_uid(meeting.get("host_id"))
        raw_removed = meeting.get("removed_user_ids")
        if raw_removed is not None:
            if not isinstance(raw_removed, list):
                return
            removed_ids = {_normalize_meeting_uid(r) for r in raw_removed if r is not None}
        else:
            removed_ids = set()
        if sender_uid != host_norm and sender_uid in removed_ids:
            return
        if target_uid != host_norm and target_uid in removed_ids:
            return
    except Exception as e:
        logger.warning("meeting_signal DB check failed for code=%s sid=%s: %s", code, sid, e)
        return

    await sio.emit(
        "meeting_signal",
        {"code": code, "from_sid": sid, "signal": signal},
        to=target_sid
    )

@sio.event
async def meeting_media_state(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    peers = meeting_rooms.get(code)
    if not peers or sid not in peers:
        return
    peer = peers[sid]
    if "mic_on" in data:
        peer["mic_on"] = bool(data["mic_on"])
    if "cam_on" in data:
        peer["cam_on"] = bool(data["cam_on"])
    if "screen_sharing" in data:
        peer["screen_sharing"] = bool(data["screen_sharing"])
    await sio.emit(
        "meeting_media_state",
        {
            "code": code,
            "sid": sid,
            "mic_on": peer["mic_on"],
            "cam_on": peer["cam_on"],
            "screen_sharing": peer["screen_sharing"],
        },
        room=f"meeting:{code}",
        skip_sid=sid
    )

@sio.event
async def meeting_raise_hand(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    peers = meeting_rooms.get(code)
    if not peers or sid not in peers:
        return
    raised = bool(data.get("raised", False))
    peers[sid]["hand_raised"] = raised
    await sio.emit(
        "meeting_raise_hand",
        {"code": code, "sid": sid, "user_id": peers[sid]["user_id"], "name": peers[sid]["name"], "raised": raised},
        room=f"meeting:{code}"
    )

@sio.event
async def meeting_reaction(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    emoji = str(data.get("emoji", "")).strip()[:8]
    peers = meeting_rooms.get(code)
    if not peers or sid not in peers or not emoji:
        return
    await sio.emit(
        "meeting_reaction",
        {"code": code, "sid": sid, "name": peers[sid]["name"], "emoji": emoji},
        room=f"meeting:{code}"
    )

@sio.event
async def meeting_host_action(sid, data):
    if not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    action = data.get("action")
    target_sid = data.get("target_sid")
    peers = meeting_rooms.get(code)
    if not peers or sid not in peers:
        return
    actor = peers[sid]
    if not actor.get("is_host"):
        return
    actor_tenant = sid_to_tenant.get(sid)
    if target_sid and target_sid in peers:
        target_tenant = sid_to_tenant.get(target_sid)
        if actor_tenant is not None and target_tenant is not None and actor_tenant != target_tenant:
            return

    if action == "mute_peer" and target_sid and target_sid in peers:
        peers[target_sid]["mic_on"] = False
        await sio.emit("meeting_force_mute", {"code": code}, to=target_sid)
        await sio.emit(
            "meeting_media_state",
            {
                "code": code,
                "sid": target_sid,
                "mic_on": False,
                "cam_on": peers[target_sid]["cam_on"],
                "screen_sharing": peers[target_sid]["screen_sharing"],
            },
            room=f"meeting:{code}"
        )
    elif action == "mute_all":
        for psid, pdata in list(peers.items()):
            if psid != sid:
                pdata["mic_on"] = False
                await sio.emit("meeting_force_mute", {"code": code}, to=psid)
                await sio.emit(
                    "meeting_media_state",
                    {
                        "code": code,
                        "sid": psid,
                        "mic_on": False,
                        "cam_on": pdata["cam_on"],
                        "screen_sharing": pdata["screen_sharing"],
                    },
                    room=f"meeting:{code}"
                )
    elif action == "remove_peer" and target_sid and target_sid in peers:
        # Prevent host self-removal and never trust client-supplied user IDs.
        if target_sid == sid or peers.get(target_sid, {}).get("is_host"):
            return
        auth_target_uid = sid_to_user.get(target_sid)
        auth_actor_uid = sid_to_user.get(sid)
        if not auth_target_uid or not auth_actor_uid or str(auth_target_uid) == str(auth_actor_uid):
            return

        removed_uid = _normalize_meeting_uid(auth_target_uid)
        if not removed_uid:
            return
        try:
            db = get_database()
            if db is None:
                logger.warning("Cannot remove peer from meeting %s: database unavailable", code)
                return
            update_q = tenant_query(actor_tenant, {"code": code}) if actor_tenant else {"code": code}
            update_res = await db.meetings.update_one(
                update_q,
                {
                    "$addToSet": {"removed_user_ids": removed_uid},
                    "$pull": {"invited_user_ids": removed_uid},
                },
            )
            if update_res is None or getattr(update_res, "matched_count", 0) < 1:
                logger.warning("Cannot remove peer from meeting %s: meeting document not updated", code)
                return
        except Exception as e:
            logger.warning("Failed to persist meeting removal for code=%s user=%s: %s", code, removed_uid, e)
            return

        # Evict every active SID belonging to removed_uid in THIS meeting only.
        sids_to_evict = []
        for psid, pdata in list(peers.items()):
            bound_uid = _normalize_meeting_uid(sid_to_user.get(psid))
            if bound_uid == removed_uid and not (isinstance(pdata, dict) and pdata.get("is_host")):
                sids_to_evict.append(psid)

        for evict_sid in sids_to_evict:
            removed = peers.pop(evict_sid, None)
            try:
                await sio.emit("meeting_removed", {"code": code, "reason": "Removed by the host"}, to=evict_sid)
            except Exception as e:
                logger.warning("Failed to emit meeting_removed to sid=%s: %s", evict_sid, e)
            try:
                await sio.emit(
                    "meeting_peer_left",
                    {"code": code, "sid": evict_sid, "user_id": removed_uid if removed is not None else None},
                    room=f"meeting:{code}"
                )
            except Exception as e:
                logger.warning("Failed to emit meeting_peer_left for sid=%s: %s", evict_sid, e)
            try:
                await sio.leave_room(evict_sid, f"meeting:{code}")
            except Exception:
                pass
    elif action == "lower_hand" and target_sid and target_sid in peers:
        peers[target_sid]["hand_raised"] = False
        await sio.emit(
            "meeting_raise_hand",
            {"code": code, "sid": target_sid, "user_id": peers[target_sid]["user_id"], "name": peers[target_sid]["name"], "raised": False},
            room=f"meeting:{code}"
        )
