import re
import logging
from datetime import datetime, timedelta, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends, Query
from app.database.mongodb import get_database
from app.core.authz import build_public_user_profile, require_conversation_member
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, tenant_query
from app.schemas.message import MessageSendRequest, MessageEditRequest, MessageReactionRequest, MessageDeleteRequest, MessageResponse
from app.sockets.socket_manager import sio, get_user_sids
from app.utils.helpers import serialize_doc

logger = logging.getLogger("lax360.messages")
router = APIRouter(prefix="/messages", tags=["Messages"])

async def broadcast_to_conversation_and_participants(db, conv_id: str, event: str, data: dict, *, tenant_id: str | None = None):
    try:
        conv_id_str = str(conv_id)
        base_q = {"_id": ObjectId(conv_id_str)} if ObjectId.is_valid(conv_id_str) else {"_id": conv_id_str}
        query = tenant_query(tenant_id, base_q) if tenant_id else base_q
        conv = await db.conversations.find_one(query)
        if conv and conv.get("participants"):
            seen = set()
            for p in conv.get("participants", []):
                p_str = str(p)
                if p_str not in seen:
                    seen.add(p_str)
                    await sio.emit(event, data, room=f"user:{p_str}")
        else:
            await sio.emit(event, data, room=f"conv:{conv_id_str}")
    except Exception as e:
        logger.exception("Failed to broadcast event=%s conv=%s: %s", event, conv_id, e)

@router.post("", response_model=MessageResponse)
async def send_message(req: MessageSendRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    
    # Verify conversation existence, tenant ownership, and membership
    conv = await require_conversation_member(db, req.conversation_id, current_user_id, tenant_id=tenant_id)
    conv_query = tenant_query(tenant_id, {"_id": conv["_id"]})

    # Fetch sender user profile with narrow projection and public-only snapshot privacy
    sender_query = {"_id": ObjectId(current_user_id)} if ObjectId.is_valid(current_user_id) else {"_id": current_user_id}
    sender = await db.users.find_one(
        sender_query,
        {"full_name": 1, "profile_picture": 1, "signature_emoji": 1, "privacy_settings": 1},
    )
    if sender:
        sender_public = build_public_user_profile(sender, is_self=False, is_contact=False)
        sender_name = sender_public["full_name"] or "User"
        sender_avatar = sender_public["profile_picture"]
        sender_emoji = sender_public["signature_emoji"]
    else:
        sender_name = "User"
        sender_avatar = ""
        sender_emoji = "🚀"

    # Handle reply_to preview if present (strictly scoped to the same conversation)
    reply_preview = None
    if req.reply_to:
        reply_id_str = str(req.reply_to).strip()
        if not reply_id_str:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Replied message not found")
        reply_base = {"_id": ObjectId(reply_id_str)} if ObjectId.is_valid(reply_id_str) else {"_id": reply_id_str}
        # Fetch only authorization metadata first within tenant so cross-tenant/conv content is never read.
        reply_meta = await db.messages.find_one(
            tenant_query(tenant_id, reply_base),
            {"_id": 1, "conversation_id": 1, "deleted_for_everyone": 1},
        )
        if not reply_meta:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Replied message not found")
        reply_conv_id = reply_meta.get("conversation_id")
        if reply_conv_id is None or str(reply_conv_id) != str(req.conversation_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot reply to a message from another conversation",
            )
        if reply_meta.get("deleted_for_everyone"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot reply to a deleted message",
            )
        reply_msg = await db.messages.find_one(
            {
                "_id": reply_meta["_id"],
                "conversation_id": reply_conv_id,
                "deleted_for_everyone": {"$ne": True},
            },
            {"_id": 1, "sender_id": 1, "sender_name": 1, "content": 1, "message_type": 1},
        )
        if not reply_msg:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Replied message not found")
        reply_preview = {
            "id": str(reply_msg["_id"]),
            "sender_id": reply_msg.get("sender_id"),
            "sender_name": reply_msg.get("sender_name", ""),
            "content": reply_msg.get("content", ""),
            "message_type": reply_msg.get("message_type", "text"),
        }

    now = datetime.now(timezone.utc)
    participants = [str(p) for p in conv.get("participants", [])]
    online_recipients = [
        p_str for p_str in participants
        if p_str != str(current_user_id) and get_user_sids(p_str)
    ]
    delivered_to_list = list(dict.fromkeys([str(current_user_id), *online_recipients]))
    initial_status = "delivered" if online_recipients else "sent"

    msg_doc = {
        "tenant_id": tenant_id,
        "conversation_id": req.conversation_id,
        "sender_id": current_user_id,
        "sender_name": sender_name,
        "sender_avatar": sender_avatar,
        "sender_emoji": sender_emoji,
        "message_type": req.message_type,
        "content": req.content or "",
        "attachment": req.attachment,
        "reply_to": reply_preview,
        "reactions": {},
        "delivered_to": delivered_to_list,
        "read_by": [current_user_id],
        "is_edited": False,
        "edited_at": None,
        "is_pinned": False,
        "is_starred": False,
        "deleted_for": [],
        "deleted_for_everyone": False,
        "disappearing_hours": 24,
        "viewed_at": None,
        "expires_at": None,
        "status": initial_status,
        "created_at": now
    }

    insert_res = await db.messages.insert_one(msg_doc)
    msg_id = str(insert_res.inserted_id)
    msg_doc["_id"] = msg_id
    msg_doc["id"] = msg_id

    # Update conversation's last_message and updated_at
    last_msg_summary = {
        "id": msg_id,
        "sender_id": current_user_id,
        "sender_name": sender_name,
        "content": req.content if req.message_type == "text" else f"[{req.message_type.capitalize()}] {req.content or ''}".strip(),
        "message_type": req.message_type,
        "created_at": now.isoformat()
    }
    await db.conversations.update_one(
        conv_query,
        {
            "$set": {"last_message": last_msg_summary, "updated_at": now},
            "$pull": {"deleted_for": {"$in": conv.get("participants", [])}}
        }
    )

    serialized = serialize_doc(msg_doc)
    if conv.get("type") == "private":
        other_participants = [p for p in participants if p != current_user_id]
        if other_participants:
            serialized["receiver_id"] = other_participants[0]

    logger.info("Message saved: msg_id=%s conv=%s sender=%s type=%s status=%s", msg_id, req.conversation_id, current_user_id, req.message_type, initial_status)

    # Broadcast to each participant's user room (all active tabs) so delivery works for both active and inactive chats without duplicates
    try:
        seen_participants = set()
        for p_str in participants:
            if p_str in seen_participants:
                continue
            seen_participants.add(p_str)
            await sio.emit("receive_message", serialized, room=f"user:{p_str}")
            logger.info("Emitted receive_message msg_id=%s to room user:%s", msg_id, p_str)
            if p_str != current_user_id:
                await sio.emit("conversation_update", {
                    "conversation_id": req.conversation_id,
                    "last_message": last_msg_summary,
                    "unread_increment": True
                }, room=f"user:{p_str}")
        for recipient_id in online_recipients:
            await sio.emit("message_delivered", {
                "conversation_id": req.conversation_id,
                "delivered_to_user_id": recipient_id,
                "message_ids": [msg_id]
            }, room=f"user:{current_user_id}")
    except Exception as e:
        logger.exception("Failed to emit Socket.IO message event for msg_id=%s conv=%s: %s", msg_id, req.conversation_id, e)

    return serialized

@router.get("/{conversation_id}")
async def get_messages(
    conversation_id: str,
    limit: int = Query(50, le=100),
    before: str = Query(None),
    q: str = Query(None),
    current_user_id: str = Depends(get_current_user_id)
):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    conv = await require_conversation_member(db, conversation_id, current_user_id, tenant_id=tenant_id)

    now = datetime.now(timezone.utc)

    # Purge expired messages in the background (tenant-scoped)
    try:
        await db.messages.delete_many(
            tenant_query(
                tenant_id,
                {
                    "conversation_id": conversation_id,
                    "expires_at": {"$ne": None, "$lte": now},
                },
            )
        )
    except Exception:
        pass

    filter_query = tenant_query(
        tenant_id,
        {
            "conversation_id": conversation_id,
            "deleted_for": {"$ne": current_user_id},
            "deleted_for_everyone": {"$ne": True},
            "$or": [
                {"expires_at": None},
                {"expires_at": {"$gt": now}},
            ],
        },
    )

    if before:
        # Cursor pagination
        try:
            cursor_dt = datetime.fromisoformat(before)
            filter_query["created_at"] = {"$lt": cursor_dt}
        except Exception:
            pass

    if q:
        # In-chat message search
        filter_query["content"] = {"$regex": re.escape(q.strip()), "$options": "i"}

    cursor = db.messages.find(filter_query).sort("created_at", -1).limit(limit)
    raw_messages = await cursor.to_list(length=limit)

    # Reverse so they are returned in chronological order
    raw_messages.reverse()
    
    # Auto mark messages as read by current user and start 24h expiration timer
    unread_msg_ids = [m["_id"] for m in raw_messages if current_user_id not in m.get("read_by", []) and m.get("sender_id") != current_user_id]
    if unread_msg_ids:
        viewed_now = datetime.now(timezone.utc)
        expires_at = viewed_now + timedelta(hours=24)
        await db.messages.update_many(
            {"_id": {"$in": unread_msg_ids}},
            {
                "$addToSet": {"read_by": current_user_id, "delivered_to": current_user_id},
                "$set": {"viewed_at": viewed_now, "expires_at": expires_at, "status": "read"}
            }
        )
        await broadcast_to_conversation_and_participants(db, conversation_id, "message_read", {
            "conversation_id": conversation_id,
            "read_by_user_id": current_user_id,
            "message_ids": [str(mid) for mid in unread_msg_ids]
        })

    return [serialize_doc(m) for m in raw_messages]

@router.put("/{message_id}")
async def edit_message(message_id: str, req: MessageEditRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    if str(msg.get("sender_id")) != str(current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only edit your own messages")
    if msg.get("deleted_for_everyone"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot edit a deleted message")

    conv_id = msg["conversation_id"]
    now = datetime.now(timezone.utc)
    update_filter = {
        "_id": msg["_id"],
        "conversation_id": conv_id,
        "sender_id": msg["sender_id"],
        "deleted_for_everyone": {"$ne": True},
    }
    update_res = await db.messages.update_one(
        update_filter,
        {"$set": {"content": req.content.strip(), "is_edited": True, "edited_at": now}}
    )
    if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message could not be edited")

    updated_msg = await db.messages.find_one({"_id": msg["_id"], "conversation_id": conv_id})
    serialized = serialize_doc(updated_msg)

    # Check if this was conversation's last_message
    c_query = {"_id": ObjectId(conv_id)} if ObjectId.is_valid(conv_id) else {"_id": conv_id}
    conv_obj = await db.conversations.find_one(c_query)
    if conv_obj and conv_obj.get("last_message", {}).get("id") == message_id:
        updated_summary = {
            "id": message_id,
            "sender_id": current_user_id,
            "sender_name": conv_obj["last_message"].get("sender_name", ""),
            "content": req.content.strip(),
            "message_type": msg.get("message_type", "text"),
            "created_at": msg.get("created_at").isoformat() if isinstance(msg.get("created_at"), datetime) else str(msg.get("created_at", ""))
        }
        await db.conversations.update_one(c_query, {"$set": {"last_message": updated_summary}})
        for p in conv_obj.get("participants", []):
            try:
                await sio.emit("conversation_update", {"conversation_id": conv_id, "last_message": updated_summary}, room=f"user:{p}")
            except Exception:
                pass

    await broadcast_to_conversation_and_participants(db, conv_id, "message_edited", serialized)
    return serialized

@router.post("/{message_id}/react")
async def react_to_message(message_id: str, req: MessageReactionRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")

    conv_id = msg.get("conversation_id")
    await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)
    if msg.get("deleted_for_everyone"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot react to a deleted message")

    emoji = req.emoji.strip()
    reactions = msg.get("reactions", {})

    # If user already reacted with this emoji, toggle it off
    if emoji in reactions and current_user_id in reactions[emoji]:
        reactions[emoji].remove(current_user_id)
        if not reactions[emoji]:
            del reactions[emoji]
    else:
        # Remove user from any other emoji in this message
        for em in list(reactions.keys()):
            if current_user_id in reactions[em]:
                reactions[em].remove(current_user_id)
                if not reactions[em]:
                    del reactions[em]
        if emoji not in reactions:
            reactions[emoji] = []
        reactions[emoji].append(current_user_id)

    update_filter = {
        "_id": msg["_id"],
        "conversation_id": conv_id,
        "deleted_for_everyone": {"$ne": True},
    }
    update_res = await db.messages.update_one(update_filter, {"$set": {"reactions": reactions}})
    if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message could not be updated")

    await broadcast_to_conversation_and_participants(db, conv_id, "message_reaction", {
        "message_id": message_id,
        "conversation_id": conv_id,
        "reactions": reactions
    })

    return {"success": True, "reactions": reactions}

@router.post("/{message_id}/pin")
async def toggle_pin_message(message_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")

    conv_id = msg.get("conversation_id")
    await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)
    if msg.get("deleted_for_everyone"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot pin a deleted message")

    new_pinned = not msg.get("is_pinned", False)
    update_filter = {
        "_id": msg["_id"],
        "conversation_id": conv_id,
        "deleted_for_everyone": {"$ne": True},
    }
    update_res = await db.messages.update_one(update_filter, {"$set": {"is_pinned": new_pinned}})
    if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message could not be updated")

    await broadcast_to_conversation_and_participants(db, conv_id, "message_pinned", {
        "message_id": message_id,
        "conversation_id": conv_id,
        "is_pinned": new_pinned
    })

    return {"success": True, "is_pinned": new_pinned}

@router.delete("/{message_id}")
async def delete_message(message_id: str, req: MessageDeleteRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")

    conv_id = msg.get("conversation_id")
    if req.delete_for == "everyone":
        if str(msg.get("sender_id")) != str(current_user_id):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only delete your own message for everyone")
        update_filter = {
            "_id": msg["_id"],
            "conversation_id": conv_id,
            "sender_id": msg["sender_id"],
        }
        update_res = await db.messages.update_one(
            update_filter,
            {"$set": {"deleted_for_everyone": True, "content": "This message was deleted."}}
        )
        if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
        c_query = {"_id": ObjectId(conv_id)} if ObjectId.is_valid(conv_id) else {"_id": conv_id}
        conv_obj = await db.conversations.find_one(c_query)
        if conv_obj and conv_obj.get("last_message", {}).get("id") == message_id:
            updated_summary = {
                "id": message_id,
                "sender_id": current_user_id,
                "sender_name": conv_obj["last_message"].get("sender_name", ""),
                "content": "This message was deleted.",
                "message_type": msg.get("message_type", "text"),
                "created_at": msg.get("created_at").isoformat() if isinstance(msg.get("created_at"), datetime) else str(msg.get("created_at", ""))
            }
            await db.conversations.update_one(c_query, {"$set": {"last_message": updated_summary}})
            for p in conv_obj.get("participants", []):
                try:
                    await sio.emit("conversation_update", {"conversation_id": conv_id, "last_message": updated_summary}, room=f"user:{p}")
                except Exception:
                    pass

        await broadcast_to_conversation_and_participants(db, conv_id, "message_deleted", {
            "message_id": message_id,
            "conversation_id": conv_id,
            "delete_for": "everyone"
        })
    else:
        # Delete for me: requires membership in the parent conversation (same tenant)
        await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)
        update_filter = {
            "_id": msg["_id"],
            "conversation_id": conv_id,
        }
        update_res = await db.messages.update_one(
            update_filter,
            {"$addToSet": {"deleted_for": current_user_id}}
        )
        if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
        try:
            await sio.emit("message_deleted", {
                "message_id": message_id,
                "conversation_id": conv_id,
                "delete_for": "me"
            }, room=f"user:{current_user_id}")
        except Exception:
            pass

    return {"success": True, "message": "Message deleted"}

@router.post("/{message_id}/delivered")
async def mark_message_delivered(message_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")

    conv_id = msg.get("conversation_id")
    await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)
    if msg.get("deleted_for_everyone"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot update delivery status for a deleted message")

    # Preserve recipient-side semantics: sender does not generate a delivery receipt.
    if str(msg.get("sender_id")) != str(current_user_id):
        already_delivered = str(current_user_id) in {str(u) for u in msg.get("delivered_to", [])}
        if not already_delivered:
            update_filter = {
                "_id": msg["_id"],
                "conversation_id": conv_id,
                "deleted_for_everyone": {"$ne": True},
            }
            update_doc = {"$addToSet": {"delivered_to": current_user_id}}
            if msg.get("status") != "read":
                update_doc["$set"] = {"status": "delivered"}
            update_res = await db.messages.update_one(update_filter, update_doc)
            if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message could not be updated")
            await broadcast_to_conversation_and_participants(db, conv_id, "message_delivered", {
                "conversation_id": conv_id,
                "delivered_to_user_id": current_user_id,
                "message_ids": [message_id]
            })

    return {"success": True}

@router.post("/{message_id}/read")
async def mark_message_read(message_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(tenant_id, {"_id": ObjectId(message_id)} if ObjectId.is_valid(message_id) else {"_id": message_id})
    msg = await db.messages.find_one(query)
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")

    conv_id = msg.get("conversation_id")
    await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)
    if msg.get("deleted_for_everyone"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot mark a deleted message as read")

    # Sender reading their own message must not create a false read receipt or start expiry.
    if str(msg.get("sender_id")) == str(current_user_id):
        return {"success": True}

    # Multi-device idempotency: repeated reads by the same recipient do not alter expiry or re-emit.
    already_read = str(current_user_id) in {str(u) for u in msg.get("read_by", [])}
    if already_read:
        return {"success": True}

    viewed_now = datetime.now(timezone.utc)
    expires_at = viewed_now + timedelta(hours=24)
    update_filter = {
        "_id": msg["_id"],
        "conversation_id": conv_id,
        "deleted_for_everyone": {"$ne": True},
    }
    update_res = await db.messages.update_one(
        update_filter,
        {
            "$addToSet": {"read_by": current_user_id, "delivered_to": current_user_id},
            "$set": {
                "status": "read",
                "viewed_at": msg.get("viewed_at") or viewed_now,
                "expires_at": msg.get("expires_at") or expires_at,
            }
        }
    )
    if update_res is not None and getattr(update_res, "matched_count", 1) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message could not be updated")

    await broadcast_to_conversation_and_participants(db, conv_id, "message_read", {
        "conversation_id": conv_id,
        "read_by_user_id": current_user_id,
        "message_ids": [message_id]
    })

    return {"success": True}
