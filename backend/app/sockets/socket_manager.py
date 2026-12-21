import socketio
import logging
from datetime import datetime, timezone
from bson import ObjectId
from app.core.config import settings
from app.core.security import decode_token
from app.database.mongodb import get_database

logger = logging.getLogger("lax360.socket")

# Allowed origins for Socket.IO WebSockets in production and development
allowed_socket_origins = [
    "https://chatbox-confab.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
]
for o in settings.CORS_ORIGINS:
    if o and o != "*" and o not in allowed_socket_origins:
        allowed_socket_origins.append(o)

# Create Async Socket.IO server with explicit origins and support for Vercel preview domains
sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins="*", # python-socketio handles transport layer CORS; FastAPI handles HTTP handshake
    logger=False,
    engineio_logger=False
)

# Active connected users: user_id -> set of sid
connected_users = {}
# Socket ID -> user_id
sid_to_user = {}
# Active meeting rooms: meeting_code -> { sid: participant_dict }
meeting_rooms = {}

def get_user_sids(user_id: str) -> set:
    return connected_users.get(str(user_id), set())

def get_meeting_participant_count(code: str) -> int:
    room = meeting_rooms.get(str(code).lower())
    return len(room) if room else 0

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
    if not payload or payload.get("type") != "access" or not payload.get("sub"):
        logger.warning("Socket connect refused: Invalid or non-access token for sid=%s", sid)
        return False

    user_id = str(payload.get("sub"))
    sid_to_user[sid] = user_id
    if user_id not in connected_users:
        connected_users[user_id] = set()
    connected_users[user_id].add(sid)

    # Automatically join a private user room so we can emit to room `user:<user_id>` easily
    await sio.enter_room(sid, f"user:{user_id}")

    # Update online status in database
    try:
        db = get_database()
        if db is not None:
            query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
            await db.users.update_one(
                query,
                {"$set": {"online_status": True, "last_seen": datetime.now(timezone.utc)}}
            )

            # Mark any previously undelivered messages for this user as delivered and notify senders
            convs = await db.conversations.find(
                {"participants": user_id},
                {"_id": 1}
            ).to_list(length=200)
            conv_ids = [str(c["_id"]) for c in convs]
            if conv_ids:
                pending_msgs = await db.messages.find(
                    {
                        "conversation_id": {"$in": conv_ids},
                        "sender_id": {"$ne": user_id},
                        "delivered_to": {"$ne": user_id},
                        "deleted_for_everyone": {"$ne": True},
                    },
                    {"_id": 1, "conversation_id": 1, "sender_id": 1}
                ).to_list(length=500)
                if pending_msgs:
                    pending_ids = [m["_id"] for m in pending_msgs]
                    await db.messages.update_many(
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
    
    # Broadcast user online
    await sio.emit("user_status", {"user_id": user_id, "online": True}, skip_sid=sid)

@sio.event
async def disconnect(sid):
    await _leave_all_meetings_for_sid(sid)
    user_id = sid_to_user.pop(sid, None)
    if user_id:
        if user_id in connected_users:
            connected_users[user_id].discard(sid)
            if not connected_users[user_id]:
                del connected_users[user_id]
                # User has no more active tabs -> mark offline
                now_iso = datetime.now(timezone.utc).isoformat()
                try:
                    db = get_database()
                    if db is not None:
                        query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
                        await db.users.update_one(
                            query,
                            {"$set": {"online_status": False, "last_seen": datetime.now(timezone.utc)}}
                        )
                except Exception:
                    pass
                await sio.emit("user_status", {"user_id": user_id, "online": False, "last_seen": now_iso})
        logger.info("User %s disconnected from sid %s", user_id, sid)

@sio.event
async def join_conversation(sid, data):
    user_id = sid_to_user.get(sid)
    if not user_id or not isinstance(data, dict):
        return
    conversation_id = data.get("conversation_id")
    if conversation_id:
        room = f"conv:{str(conversation_id)}"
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
    user_id = sid_to_user.get(sid)
    conversation_id = data.get("conversation_id")
    user_name = data.get("user_name", "Someone")
    if user_id and conversation_id:
        await sio.emit(
            "user_typing",
            {"conversation_id": conversation_id, "user_id": user_id, "user_name": user_name, "is_typing": True},
            room=f"conv:{conversation_id}",
            skip_sid=sid
        )

@sio.event
async def typing_stop(sid, data):
    user_id = sid_to_user.get(sid)
    conversation_id = data.get("conversation_id")
    if user_id and conversation_id:
        await sio.emit(
            "user_typing",
            {"conversation_id": conversation_id, "user_id": user_id, "is_typing": False},
            room=f"conv:{conversation_id}",
            skip_sid=sid
        )

@sio.event
async def mark_delivered(sid, data):
    user_id = sid_to_user.get(sid)
    if not user_id or not isinstance(data, dict):
        return
    message_id = data.get("message_id")
    conversation_id = data.get("conversation_id")
    if not message_id:
        return
    try:
        db = get_database()
        if db is None:
            return
        query = {"_id": ObjectId(message_id)} if ObjectId.is_valid(str(message_id)) else {"_id": str(message_id)}
        msg = await db.messages.find_one(query, {"_id": 1, "sender_id": 1, "conversation_id": 1, "delivered_to": 1, "status": 1})
        if not msg or str(msg.get("sender_id")) == user_id:
            return
        already_delivered = user_id in [str(u) for u in msg.get("delivered_to", [])]
        if not already_delivered:
            update_fields = {"$addToSet": {"delivered_to": user_id}}
            if msg.get("status") != "read":
                update_fields["$set"] = {"status": "delivered"}
            await db.messages.update_one(query, update_fields)
        sender_id = str(msg.get("sender_id"))
        conv_id_str = str(conversation_id or msg.get("conversation_id"))
        await sio.emit(
            "message_delivered",
            {
                "conversation_id": conv_id_str,
                "delivered_to_user_id": user_id,
                "message_ids": [str(msg["_id"])],
            },
            room=f"user:{sender_id}"
        )
    except Exception as e:
        logger.warning("Socket mark_delivered warning for msg=%s: %s", message_id, e)

# Multi-party Meeting Room & WebRTC Mesh Signaling Events (Google Meet / Teams style)
@sio.event
async def meeting_join(sid, data):
    user_id = sid_to_user.get(sid)
    if not user_id or not isinstance(data, dict):
        return
    code = str(data.get("code", "")).strip().lower()
    if not code:
        return

    # Fetch user profile and meeting info
    is_host = False
    user_name = data.get("user_name") or "Lax360 User"
    user_avatar = data.get("user_avatar") or ""
    user_emoji = data.get("user_emoji") or "🚀"
    try:
        db = get_database()
        if db is not None:
            u_query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
            u = await db.users.find_one(u_query, {"full_name": 1, "profile_picture": 1, "signature_emoji": 1})
            if u:
                user_name = u.get("full_name", user_name)
                user_avatar = u.get("profile_picture", user_avatar)
                user_emoji = u.get("signature_emoji", user_emoji)

            meeting = await db.meetings.find_one({"code": code})
            if meeting:
                is_host = str(meeting.get("host_id")) == str(user_id)
                if meeting.get("is_locked") and not is_host:
                    await sio.emit("meeting_error", {"code": code, "message": "This meeting is locked by the host."}, to=sid)
                    return
                if meeting.get("status") == "ended":
                    await sio.emit("meeting_error", {"code": code, "message": "This meeting has already ended."}, to=sid)
                    return
                now = datetime.now(timezone.utc)
                updates = {"$addToSet": {"participants_history": str(user_id)}}
                set_fields = {}
                if meeting.get("status") != "live":
                    set_fields["status"] = "live"
                if not meeting.get("started_at"):
                    set_fields["started_at"] = now
                if set_fields:
                    updates["$set"] = set_fields
                await db.meetings.update_one({"_id": meeting["_id"]}, updates)
    except Exception as e:
        logger.warning("meeting_join DB lookup warning for code=%s: %s", code, e)

    room_name = f"meeting:{code}"
    peers = meeting_rooms.setdefault(code, {})
    existing_peers = list(peers.values())

    participant = {
        "sid": sid,
        "user_id": str(user_id),
        "name": user_name,
        "avatar": user_avatar,
        "emoji": user_emoji,
        "mic_on": bool(data.get("mic_on", True)),
        "cam_on": bool(data.get("cam_on", True)),
        "screen_sharing": bool(data.get("screen_sharing", False)),
        "hand_raised": False,
        "is_host": is_host,
        "joined_at": datetime.now(timezone.utc).isoformat(),
    }
    peers[sid] = participant
    await sio.enter_room(sid, room_name)

    logger.info("Meeting %s: %s (sid=%s) joined (%d participants)", code, user_name, sid, len(peers))

    # Send full existing participants list to the joining peer
    await sio.emit(
        "meeting_participants",
        {"code": code, "self_sid": sid, "is_host": is_host, "peers": existing_peers},
        to=sid
    )
    # Notify existing peers of the newcomer
    await sio.emit(
        "meeting_peer_joined",
        {"code": code, "peer": participant},
        room=room_name,
        skip_sid=sid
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
    if target_sid and signal:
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
        removed = peers.pop(target_sid, None)
        await sio.emit("meeting_removed", {"code": code, "reason": "Removed by the host"}, to=target_sid)
        await sio.emit(
            "meeting_peer_left",
            {"code": code, "sid": target_sid, "user_id": removed.get("user_id") if removed else None},
            room=f"meeting:{code}"
        )
        try:
            await sio.leave_room(target_sid, f"meeting:{code}")
        except Exception:
            pass
    elif action == "lower_hand" and target_sid and target_sid in peers:
        peers[target_sid]["hand_raised"] = False
        await sio.emit(
            "meeting_raise_hand",
            {"code": code, "sid": target_sid, "user_id": peers[target_sid]["user_id"], "name": peers[target_sid]["name"], "raised": False},
            room=f"meeting:{code}"
        )
