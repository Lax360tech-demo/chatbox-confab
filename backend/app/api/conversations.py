from datetime import datetime, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends
from app.database.mongodb import get_database
from app.core.authz import PUBLIC_USER_PROJECTION, build_public_user_profile, require_conversation_member
from app.core.branding import require_tenant_feature
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, tenant_query
from app.schemas.conversation import ConversationCreateRequest, ConversationSettingsRequest, ConversationResponse
from app.utils.helpers import serialize_doc

router = APIRouter(prefix="/conversations", tags=["Conversations"])


def _is_user_in_list(values, user_id: str) -> bool:
    """Fail-closed string-normalized membership check."""
    if not isinstance(values, list) or user_id is None or str(user_id).strip() == "":
        return False
    return str(user_id) in {str(v) for v in values if v is not None}


@router.post("", response_model=ConversationResponse)
async def create_or_get_conversation(req: ConversationCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    
    if req.type == "private":
        await require_tenant_feature(db, tenant_id, "private_messaging")
        if not req.recipient_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="recipient_id is required for private conversation")
        
        recipient_id_raw = str(req.recipient_id).strip()
        if not recipient_id_raw:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="recipient_id is required for private conversation")
        recipient_id = str(ObjectId(recipient_id_raw)) if ObjectId.is_valid(recipient_id_raw) else recipient_id_raw
        if recipient_id == str(current_user_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot start a private conversation with yourself")

        # Check if conversation already exists between these 2 users within THIS tenant
        existing = await db.conversations.find_one(
            tenant_query(
                tenant_id,
                {
                    "type": "private",
                    "participants": {"$all": [current_user_id, recipient_id], "$size": 2},
                },
            )
        )
        if existing:
            # Unhide conversation if previously deleted by this user
            if _is_user_in_list(existing.get("deleted_for"), current_user_id):
                await db.conversations.update_one({"_id": existing["_id"]}, {"$pull": {"deleted_for": current_user_id}})
                existing["deleted_for"] = [u for u in existing.get("deleted_for", []) if str(u) != str(current_user_id)]
            return await enrich_conversation(existing, current_user_id, db, tenant_id=tenant_id)

        # Validate recipient exists IN THIS TENANT before inserting a new private conversation
        recipient_base = {"_id": ObjectId(recipient_id)} if ObjectId.is_valid(recipient_id) else {"_id": recipient_id}
        recipient = await db.users.find_one(tenant_query(tenant_id, recipient_base), {"_id": 1})
        if not recipient:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipient not found")
        canonical_recipient_id = str(recipient["_id"])
        if canonical_recipient_id == str(current_user_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot start a private conversation with yourself")

        # Create new private conversation bound to tenant_id
        now = datetime.now(timezone.utc)
        doc = {
            "tenant_id": tenant_id,
            "type": "private",
            "participants": [current_user_id, canonical_recipient_id],
            "group_id": None,
            "last_message": None,
            "created_at": now,
            "updated_at": now
        }
        res = await db.conversations.insert_one(doc)
        doc["_id"] = res.inserted_id
        return await enrich_conversation(doc, current_user_id, db, tenant_id=tenant_id)

    elif req.type == "group":
        await require_tenant_feature(db, tenant_id, "group_messaging")
        if not req.group_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="group_id is required for group conversation")

        group_id_raw = str(req.group_id).strip()
        if not group_id_raw:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="group_id is required for group conversation")
        canonical_group_id = str(ObjectId(group_id_raw)) if ObjectId.is_valid(group_id_raw) else group_id_raw
        
        existing = await db.conversations.find_one(
            tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id})
        )
        if existing:
            if not _is_user_in_list(existing.get("participants"), current_user_id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You are not a participant in this conversation",
                )
            return await enrich_conversation(existing, current_user_id, db, tenant_id=tenant_id)
        
        # Else fetch group within THIS tenant and create conversation (members only)
        group_base = {"_id": ObjectId(canonical_group_id)} if ObjectId.is_valid(canonical_group_id) else {"_id": canonical_group_id}
        group = await db.groups.find_one(tenant_query(tenant_id, group_base))
        if not group:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

        members = group.get("members")
        if not _is_user_in_list(members, current_user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not a member of this group",
            )

        normalized_members = [str(m) for m in members if m is not None]
        group_id_str = str(group["_id"])

        now = datetime.now(timezone.utc)
        doc = {
            "tenant_id": tenant_id,
            "type": "group",
            "participants": normalized_members,
            "group_id": group_id_str,
            "last_message": None,
            "created_at": now,
            "updated_at": now
        }
        res = await db.conversations.insert_one(doc)
        doc["_id"] = res.inserted_id
        return await enrich_conversation(doc, current_user_id, db, tenant_id=tenant_id)

@router.get("", response_model=list[ConversationResponse])
async def list_conversations(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    cursor = db.conversations.find(
        tenant_query(
            tenant_id,
            {
                "participants": current_user_id,
                "deleted_for": {"$ne": current_user_id},
            },
        )
    ).sort("updated_at", -1)
    convs = await cursor.to_list(length=200)

    results = []
    for c in convs:
        enriched = await enrich_conversation(c, current_user_id, db, tenant_id=tenant_id)
        results.append(enriched)
    return results

@router.get("/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(conversation_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    conv = await require_conversation_member(db, conversation_id, current_user_id, tenant_id=tenant_id)
    return await enrich_conversation(conv, current_user_id, db, tenant_id=tenant_id)

@router.put("/{conversation_id}/settings")
async def update_conversation_settings(conversation_id: str, req: ConversationSettingsRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    # Per-user preferences only: any conversation member is authorized (no group-admin check).
    conv = await require_conversation_member(db, conversation_id, current_user_id, tenant_id=tenant_id)
    conv_id_str = str(conv["_id"])
    query = tenant_query(tenant_id, {"user_id": current_user_id, "conversation_id": conv_id_str})
    update_data = {}
    if req.wallpaper is not None:
        update_data["wallpaper"] = req.wallpaper
    if req.muted is not None:
        update_data["muted"] = req.muted
    if req.archived is not None:
        update_data["archived"] = req.archived
    if req.pinned is not None:
        update_data["pinned"] = req.pinned

    if update_data:
        update_data["tenant_id"] = tenant_id
        update_data["updated_at"] = datetime.now(timezone.utc)
        await db.chat_settings.update_one(query, {"$set": update_data}, upsert=True)

    return {"success": True, "message": "Conversation settings updated"}

@router.delete("/{conversation_id}")
async def delete_conversation(conversation_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    conv = await require_conversation_member(db, conversation_id, current_user_id, tenant_id=tenant_id)
    conv_query = tenant_query(tenant_id, {"_id": conv["_id"]})
    conv_id_str = str(conv["_id"])

    # Mark conversation as deleted for current user
    await db.conversations.update_one(conv_query, {"$addToSet": {"deleted_for": current_user_id}})
    
    # Hide all existing messages in this conversation for current user
    await db.messages.update_many(
        tenant_query(tenant_id, {"conversation_id": conv_id_str}),
        {"$addToSet": {"deleted_for": current_user_id}}
    )
    
    # Clean up chat settings for this user
    await db.chat_settings.delete_one(tenant_query(tenant_id, {"user_id": current_user_id, "conversation_id": conv_id_str}))

    # Emit socket notification
    try:
        from app.sockets.socket_manager import sio
        await sio.emit("conversation_deleted", {"conversation_id": conv_id_str}, room=f"user:{current_user_id}")
    except Exception:
        pass

    return {"success": True, "message": "Conversation deleted"}

async def enrich_conversation(conv: dict, current_user_id: str, db, *, tenant_id: str = "lax360") -> dict:
    conv_id = str(conv["_id"])
    raw_participants = conv.get("participants", [])
    participants = raw_participants if isinstance(raw_participants, list) else []
    normalized_participants = [str(p) for p in participants if p is not None]

    # Fetch participant user objects with public projection (same tenant only)
    part_obj_ids = [ObjectId(p) for p in normalized_participants if ObjectId.is_valid(p)]
    users_cursor = db.users.find(tenant_query(tenant_id, {"_id": {"$in": part_obj_ids}}), PUBLIC_USER_PROJECTION)
    user_list = await users_cursor.to_list(length=100)

    # Single batch lookup of participants who saved current_user_id in their own contacts (same tenant)
    participant_ids = [str(u["_id"]) for u in user_list if str(u["_id"]) != str(current_user_id)]
    saved_me_ids = set()
    if participant_ids:
        reverse_rows = await db.contacts.find(
            tenant_query(
                tenant_id,
                {
                    "owner_id": {"$in": participant_ids},
                    "registered_user_id": str(current_user_id),
                },
            ),
            {"owner_id": 1},
        ).to_list(length=len(participant_ids))
        saved_me_ids = {str(r["owner_id"]) for r in reverse_rows if r.get("owner_id")}

    # Fetch contacts of current user (same tenant)
    contacts_cursor = db.contacts.find(tenant_query(tenant_id, {"owner_id": current_user_id}))
    user_contacts = await contacts_cursor.to_list(length=500)
    contact_by_uid = {}
    contact_by_phone = {}
    for c in user_contacts:
        if c.get("registered_user_id"):
            contact_by_uid[str(c["registered_user_id"])] = c
        if c.get("phone_number"):
            contact_by_phone[c["phone_number"]] = c
    
    participant_details = []
    for u in user_list:
        uid_str = str(u["_id"])
        matched_contact = contact_by_uid.get(uid_str) or contact_by_phone.get(u.get("phone_number"))
        custom_name = matched_contact.get("contact_name") if matched_contact else None
        custom_emoji = matched_contact.get("contact_emoji") if matched_contact else None

        is_self = uid_str == str(current_user_id)
        is_contact = False if is_self else (uid_str in saved_me_ids)
        public_profile = build_public_user_profile(u, is_self=is_self, is_contact=is_contact)

        participant_details.append({
            "id": public_profile["id"],
            "full_name": public_profile["full_name"],
            "contact_name": custom_name,
            "display_name": custom_name or public_profile["full_name"],
            "contact_emoji": custom_emoji,
            "signature_emoji": custom_emoji or public_profile["signature_emoji"],
            "username": public_profile["username"],
            "profile_picture": public_profile["profile_picture"],
            "online_status": public_profile.get("online_status", False),
            "last_seen": public_profile.get("last_seen"),
        })

    # Group details
    group_details = None
    if conv.get("type") == "group" and conv.get("group_id"):
        gid = ObjectId(conv["group_id"]) if ObjectId.is_valid(conv["group_id"]) else conv["group_id"]
        grp = await db.groups.find_one(tenant_query(tenant_id, {"_id": gid}))
        if grp:
            raw_creator_id = grp.get("creator_id")
            raw_admins = grp.get("admins", [])
            normalized_admins = [str(a) for a in raw_admins if a is not None] if isinstance(raw_admins, list) else []
            raw_members = grp.get("members", [])
            members_count = len(raw_members) if isinstance(raw_members, list) else 0
            group_details = {
                "id": str(grp["_id"]),
                "group_name": grp.get("group_name"),
                "group_picture": grp.get("group_picture", ""),
                "description": grp.get("description", ""),
                "creator_id": str(raw_creator_id) if raw_creator_id is not None else None,
                "admins": normalized_admins,
                "members_count": members_count,
            }

    # Fetch user specific settings (wallpaper, muted, archived, pinned)
    c_settings = await db.chat_settings.find_one(
        tenant_query(tenant_id, {"user_id": current_user_id, "conversation_id": conv_id})
    ) or {}

    # Calculate unread messages count for this user (same tenant)
    unread_count = await db.messages.count_documents(
        tenant_query(
            tenant_id,
            {
                "conversation_id": conv_id,
                "sender_id": {"$ne": current_user_id},
                "read_by": {"$ne": current_user_id},
                "deleted_for": {"$ne": current_user_id},
                "deleted_for_everyone": {"$ne": True},
            },
        )
    )

    return {
        "id": conv_id,
        "type": conv.get("type", "private"),
        "participants": normalized_participants,
        "participant_details": participant_details,
        "group_id": conv.get("group_id"),
        "group_details": group_details,
        "last_message": conv.get("last_message"),
        "unread_count": unread_count,
        "wallpaper": c_settings.get("wallpaper"),
        "is_muted": c_settings.get("muted", False),
        "is_archived": c_settings.get("archived", False),
        "is_pinned": c_settings.get("pinned", False),
        "created_at": conv.get("created_at").isoformat() if isinstance(conv.get("created_at"), datetime) else str(conv.get("created_at", "")),
        "updated_at": conv.get("updated_at").isoformat() if isinstance(conv.get("updated_at"), datetime) else str(conv.get("updated_at", ""))
    }
