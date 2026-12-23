import copy
from datetime import datetime, timezone
from typing import Optional
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends
from app.database.mongodb import get_database
from app.core.authz import build_public_user_profile, require_conversation_member
from app.core.branding import require_tenant_feature
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, tenant_query
from app.schemas.poll import PollCreateRequest, PollVoteRequest, PollResponse
from app.sockets.socket_manager import sio
from app.utils.helpers import serialize_doc

router = APIRouter(prefix="/polls", tags=["Polls"])

MAX_VOTE_CAS_RETRIES = 5


def _parse_expires_at(value) -> Optional[datetime]:
    """Parse poll expiry from datetime or ISO-8601 string into UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    else:
        raise ValueError("Invalid expires_at value")

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_poll_closed(poll: dict, now: Optional[datetime] = None) -> bool:
    """Return True when a poll is explicitly closed or past its expires_at."""
    if bool(poll.get("is_closed", False)):
        return True
    expires_at = poll.get("expires_at")
    if expires_at is None:
        return False
    try:
        expires_dt = _parse_expires_at(expires_at)
    except ValueError:
        return False
    if expires_dt is None:
        return False
    current_time = now or datetime.now(timezone.utc)
    return expires_dt <= current_time


def _normalize_votes(raw_votes) -> list[str]:
    """Defensively normalize a poll option votes array to a list of strings."""
    if not isinstance(raw_votes, list):
        return []
    return [str(uid) for uid in raw_votes if uid is not None]


def _validate_vote_indices(option_indices: list, options: list, allow_multiple: bool) -> set[int]:
    """Validate requested poll option indices before modifying ballots."""
    if not isinstance(option_indices, list) or len(option_indices) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one option index is required",
        )
    if not allow_multiple and len(option_indices) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Multiple selections are not allowed for this poll",
        )

    valid_indices = {
        opt.get("index")
        for opt in options
        if isinstance(opt, dict) and isinstance(opt.get("index"), int) and not isinstance(opt.get("index"), bool)
    }

    seen = set()
    for idx in option_indices:
        if not isinstance(idx, int) or isinstance(idx, bool):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid option index",
            )
        if idx < 0 or idx not in valid_indices:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selected option does not exist",
            )
        if idx in seen:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Duplicate option indices are not allowed",
            )
        seen.add(idx)

    return seen


@router.post("", response_model=PollResponse)
async def create_poll(req: PollCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "polls")

    # Check conversation existence, tenant ownership, and membership
    conv = await require_conversation_member(db, req.conversation_id, current_user_id, tenant_id=tenant_id)
    conv_query = tenant_query(tenant_id, {"_id": conv["_id"]})

    expires_at_value = None
    if req.expires_at is not None and str(req.expires_at).strip() != "":
        try:
            expires_at_value = _parse_expires_at(req.expires_at).isoformat().replace("+00:00", "Z")
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid expires_at timestamp format",
            )

    now = datetime.now(timezone.utc)
    options_data = [{"index": idx, "text": opt.strip(), "votes": []} for idx, opt in enumerate(req.options)]

    poll_doc = {
        "tenant_id": tenant_id,
        "conversation_id": req.conversation_id,
        "question": req.question.strip(),
        "options": options_data,
        "allow_multiple": req.allow_multiple,
        "expires_at": expires_at_value,
        "created_by": current_user_id,
        "created_at": now
    }

    insert_poll = await db.polls.insert_one(poll_doc)
    poll_id = str(insert_poll.inserted_id)
    poll_doc["id"] = poll_id

    # Create associated message in conversation so poll appears directly in the chat!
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

    msg_doc = {
        "tenant_id": tenant_id,
        "conversation_id": req.conversation_id,
        "sender_id": current_user_id,
        "sender_name": sender_name,
        "sender_avatar": sender_avatar,
        "sender_emoji": sender_emoji,
        "message_type": "poll",
        "content": req.question.strip(),
        "attachment": {"poll_id": poll_id},
        "reply_to": None,
        "reactions": {},
        "delivered_to": [current_user_id],
        "read_by": [current_user_id],
        "is_edited": False,
        "is_pinned": False,
        "is_starred": False,
        "deleted_for": [],
        "deleted_for_everyone": False,
        "status": "sent",
        "created_at": now
    }
    insert_msg = await db.messages.insert_one(msg_doc)
    msg_id = str(insert_msg.inserted_id)
    await db.polls.update_one({"_id": insert_poll.inserted_id}, {"$set": {"message_id": msg_id}})

    # Update conversation's last message
    last_summary = {
        "id": msg_id,
        "sender_id": current_user_id,
        "sender_name": msg_doc["sender_name"],
        "content": f"[Poll] {req.question.strip()}",
        "message_type": "poll",
        "created_at": now.isoformat()
    }
    await db.conversations.update_one(conv_query, {"$set": {"last_message": last_summary, "updated_at": now}})

    # Format response
    formatted = format_poll_response(poll_doc, current_user_id)

    # Broadcast message and poll update via Socket.IO
    msg_doc["id"] = msg_id
    serialized_msg = serialize_doc(msg_doc)
    try:
        for p in conv.get("participants", []):
            p_str = str(p)
            await sio.emit("receive_message", serialized_msg, room=f"user:{p_str}")
            if p_str != current_user_id:
                await sio.emit("conversation_update", {
                    "conversation_id": req.conversation_id,
                    "last_message": last_summary,
                    "unread_increment": True
                }, room=f"user:{p_str}")
        await sio.emit("poll_updated", formatted, room=f"conv:{req.conversation_id}")
    except Exception:
        pass

    return formatted

@router.get("/{poll_id}", response_model=PollResponse)
async def get_poll(poll_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "polls")
    query = tenant_query(tenant_id, {"_id": ObjectId(poll_id)} if ObjectId.is_valid(poll_id) else {"_id": poll_id})
    poll = await db.polls.find_one(query)
    if not poll:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found")

    await require_conversation_member(db, poll.get("conversation_id"), current_user_id, tenant_id=tenant_id)

    poll["id"] = str(poll["_id"])
    return format_poll_response(poll, current_user_id)

@router.post("/{poll_id}/vote", response_model=PollResponse)
async def vote_poll(poll_id: str, req: PollVoteRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "polls")
    query = tenant_query(tenant_id, {"_id": ObjectId(poll_id)} if ObjectId.is_valid(poll_id) else {"_id": poll_id})
    current_uid_str = str(current_user_id)

    for _attempt in range(MAX_VOTE_CAS_RETRIES):
        poll = await db.polls.find_one(query)
        if not poll:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found")

        conv_id = poll.get("conversation_id")
        await require_conversation_member(db, conv_id, current_user_id, tenant_id=tenant_id)

        if _is_poll_closed(poll):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This poll is closed")

        raw_options = poll.get("options")
        if not isinstance(raw_options, list):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Poll options are invalid")

        allow_multiple = bool(poll.get("allow_multiple", False))
        selected_indices = _validate_vote_indices(req.option_indices, raw_options, allow_multiple)

        new_options = copy.deepcopy(raw_options)
        for opt in new_options:
            if not isinstance(opt, dict):
                continue
            existing_votes = _normalize_votes(opt.get("votes", []))
            updated_votes = [uid for uid in existing_votes if uid != current_uid_str]
            if opt.get("index") in selected_indices:
                updated_votes.append(current_uid_str)
            opt["votes"] = updated_votes

        cas_filter = tenant_query(
            tenant_id,
            {
                "_id": poll["_id"],
                "conversation_id": conv_id,
                "is_closed": {"$ne": True},
                "expires_at": poll.get("expires_at"),
                "options": raw_options,
            },
        )
        update_res = await db.polls.update_one(cas_filter, {"$set": {"options": new_options}})
        matched = getattr(update_res, "matched_count", 0) if update_res is not None else 0
        if matched < 1:
            continue

        updated_poll = await db.polls.find_one(tenant_query(tenant_id, {"_id": poll["_id"], "conversation_id": conv_id}))
        if not updated_poll:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found")

        updated_poll["id"] = str(updated_poll["_id"])
        formatted = format_poll_response(updated_poll, current_user_id)

        # Broadcast poll vote update only after a successful CAS write and re-read
        try:
            await sio.emit("poll_updated", formatted, room=f"conv:{updated_poll['conversation_id']}")
        except Exception:
            pass

        return formatted

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Poll vote conflicted with a concurrent update. Please try again.",
    )

def format_poll_response(poll: dict, current_user_id: str) -> dict:
    raw_options = poll.get("options", [])
    options = raw_options if isinstance(raw_options, list) else []
    current_uid_str = str(current_user_id)

    normalized_opts = []
    total_votes = 0
    for opt in options:
        if not isinstance(opt, dict):
            continue
        votes = _normalize_votes(opt.get("votes", []))
        total_votes += len(votes)
        normalized_opts.append((opt, votes))

    formatted_opts = []
    user_votes = []
    for opt, votes in normalized_opts:
        vote_count = len(votes)
        percentage = round((vote_count / total_votes * 100), 1) if total_votes > 0 else 0.0
        if current_uid_str in votes:
            user_votes.append(opt.get("index"))
        formatted_opts.append({
            "index": opt.get("index"),
            "text": opt.get("text"),
            "votes": votes,
            "vote_count": vote_count,
            "percentage": percentage
        })

    return {
        "id": str(poll["_id"]) if "_id" in poll else str(poll["id"]),
        "conversation_id": poll.get("conversation_id"),
        "message_id": poll.get("message_id"),
        "question": poll.get("question"),
        "options": formatted_opts,
        "allow_multiple": poll.get("allow_multiple", False),
        "total_votes": total_votes,
        "created_by": poll.get("created_by"),
        "user_votes": user_votes,
        "is_closed": _is_poll_closed(poll),
        "created_at": poll.get("created_at").isoformat() if isinstance(poll.get("created_at"), datetime) else str(poll.get("created_at", ""))
    }
