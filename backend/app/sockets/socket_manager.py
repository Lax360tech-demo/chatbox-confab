import socketio
import logging
from datetime import datetime, timezone
from bson import ObjectId
from app.core.config import settings
from app.core.security import decode_token
from app.database.mongodb import get_database

logger = logging.getLogger("confab.socket")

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

def get_user_sids(user_id: str) -> set:
    return connected_users.get(str(user_id), set())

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

# WebRTC Call Signaling Events
@sio.event
async def call_user(sid, data):
    caller_id = sid_to_user.get(sid)
    receiver_id = data.get("receiver_id")
    call_id = data.get("call_id")
    call_type = data.get("call_type", "audio")
    caller_info = data.get("caller_info", {})
    caller_name = caller_info.get("name") or caller_info.get("full_name") or data.get("caller_name") or "Confab User"
    caller_avatar = caller_info.get("avatar") or caller_info.get("profile_picture") or data.get("caller_avatar") or ""
    caller_emoji = caller_info.get("emoji") or caller_info.get("signature_emoji") or data.get("caller_emoji") or "🚀"

    logger.info("Call signaling: %s calling %s (call_id: %s)", caller_id, receiver_id, call_id)
    if receiver_id:
        await sio.emit(
            "incoming_call",
            {
                "call_id": call_id,
                "caller_id": caller_id,
                "caller_name": caller_name,
                "caller_avatar": caller_avatar,
                "caller_emoji": caller_emoji,
                "call_type": call_type,
                "caller_info": caller_info,
                "conversation_id": data.get("conversation_id")
            },
            room=f"user:{receiver_id}"
        )

@sio.event
async def call_answer(sid, data):
    call_id = data.get("call_id")
    caller_id = data.get("caller_id")
    accepted = data.get("accepted", True)
    if caller_id:
        await sio.emit(
            "call_answered",
            {"call_id": call_id, "accepted": accepted, "responder_id": sid_to_user.get(sid)},
            room=f"user:{caller_id}"
        )

@sio.event
async def call_end(sid, data):
    call_id = data.get("call_id")
    target_id = data.get("target_id")
    if target_id:
        await sio.emit("call_ended", {"call_id": call_id}, room=f"user:{target_id}")

@sio.event
async def webrtc_signal(sid, data):
    target_id = data.get("target_id")
    signal = data.get("signal")
    sender_id = sid_to_user.get(sid)
    if target_id and signal:
        await sio.emit(
            "webrtc_signal",
            {"sender_id": sender_id, "signal": signal},
            room=f"user:{target_id}"
        )
