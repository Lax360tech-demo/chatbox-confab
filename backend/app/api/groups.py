from datetime import datetime, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends
from app.database.mongodb import get_database
from app.core.authz import PUBLIC_USER_PROJECTION, build_public_user_profile
from app.core.branding import require_tenant_feature
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, tenant_query
from app.schemas.group import GroupCreateRequest, GroupUpdateRequest, GroupMemberActionRequest, GroupResponse
from app.sockets.socket_manager import sio
from app.utils.helpers import serialize_doc

router = APIRouter(prefix="/groups", tags=["Groups"])


async def _get_saved_me_ids(db, viewer_user_id: str, candidate_ids: list[str], *, tenant_id: str = "lax360") -> set[str]:
    """Batch-fetch candidate user IDs who saved `viewer_user_id` in their own contacts (same tenant)."""
    targets = [str(uid) for uid in candidate_ids if str(uid) != str(viewer_user_id)]
    if not targets:
        return set()
    rows = await db.contacts.find(
        tenant_query(
            tenant_id,
            {
                "owner_id": {"$in": targets},
                "registered_user_id": str(viewer_user_id),
            },
        ),
        {"owner_id": 1},
    ).to_list(length=len(targets))
    return {str(r["owner_id"]) for r in rows if r.get("owner_id")}


def _build_member_detail(user_doc: dict, role: str, *, is_self: bool, is_contact: bool) -> dict:
    public_profile = build_public_user_profile(user_doc, is_self=is_self, is_contact=is_contact)
    return {
        "id": public_profile["id"],
        "full_name": public_profile["full_name"],
        "username": public_profile["username"],
        "profile_picture": public_profile["profile_picture"],
        "signature_emoji": public_profile["signature_emoji"],
        "role": role,
    }

def _normalize_id(raw_id) -> str:
    """Strip whitespace and canonicalize valid ObjectId hex strings to lowercase."""
    id_str = str(raw_id).strip() if raw_id is not None else ""
    if id_str and ObjectId.is_valid(id_str):
        return str(ObjectId(id_str))
    return id_str


def _is_id_in_list(values, user_id) -> bool:
    """Fail-closed string-normalized membership/role check."""
    target = _normalize_id(user_id)
    if not isinstance(values, list) or not target:
        return False
    return target in {_normalize_id(v) for v in values if v is not None}


def _is_admin_or_creator(group: dict, user_id) -> bool:
    """Preserve existing co-admin and creator permissions with normalized IDs."""
    target = _normalize_id(user_id)
    if not target:
        return False
    return target == _normalize_id(group.get("creator_id")) or _is_id_in_list(group.get("admins"), target)


@router.post("", response_model=GroupResponse)
async def create_group(req: GroupCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")

    # Validate, normalize, and deduplicate all submitted member IDs before any DB write or event.
    creator_id = _normalize_id(current_user_id)
    candidate_member_ids = []
    seen_candidates = set()
    for raw_mid in req.member_ids:
        if raw_mid is None or str(raw_mid).strip() == "":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Member ID cannot be blank")
        mid = _normalize_id(raw_mid)
        if mid == creator_id:
            continue
        if not ObjectId.is_valid(mid):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid member user ID")
        if mid not in seen_candidates:
            seen_candidates.add(mid)
            candidate_member_ids.append(mid)

    # Ensure creator is included exactly once using canonical string IDs.
    all_members = [creator_id, *candidate_member_ids]

    # Single user lookup using PUBLIC_USER_PROJECTION: validates every submitted
    # member exists BEFORE any DB insert or event, and reuses results for member_details.
    member_obj_ids = [ObjectId(m) for m in all_members if ObjectId.is_valid(m)]
    members_list = await db.users.find(
        tenant_query(tenant_id, {"_id": {"$in": member_obj_ids}}),
        PUBLIC_USER_PROJECTION,
    ).to_list(length=max(100, len(member_obj_ids)))
    found_ids = {str(u["_id"]) for u in members_list}
    if any(mid not in found_ids for mid in candidate_member_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="One or more member users do not exist")

    now = datetime.now(timezone.utc)
    group_doc = {
        "tenant_id": tenant_id,
        "group_name": req.group_name.strip(),
        "group_picture": req.group_picture or "",
        "description": req.description or "",
        "creator_id": creator_id,
        "admins": [creator_id],
        "members": all_members,
        "created_at": now,
        "updated_at": now
    }

    insert_grp = await db.groups.insert_one(group_doc)
    group_id = str(insert_grp.inserted_id)
    group_doc["id"] = group_id

    # Create associated group conversation scoped to tenant
    conv_doc = {
        "tenant_id": tenant_id,
        "type": "group",
        "participants": all_members,
        "group_id": group_id,
        "last_message": {
            "id": "",
            "sender_id": creator_id,
            "sender_name": "System",
            "content": f"Group '{req.group_name.strip()}' created",
            "message_type": "text",
            "created_at": now.isoformat()
        },
        "created_at": now,
        "updated_at": now
    }
    insert_conv = await db.conversations.insert_one(conv_doc)
    group_doc["conversation_id"] = str(insert_conv.inserted_id)

    # Privacy-filter member details using the already-fetched PUBLIC_USER_PROJECTION list
    saved_me_ids = await _get_saved_me_ids(db, creator_id, [str(u["_id"]) for u in members_list], tenant_id=tenant_id)
    group_doc["member_details"] = [
        _build_member_detail(
            u,
            "creator" if str(u["_id"]) == creator_id else "member",
            is_self=(str(u["_id"]) == creator_id),
            is_contact=(str(u["_id"]) in saved_me_ids),
        )
        for u in members_list
    ]

    serialized = serialize_doc(group_doc)
    # Socket.IO broadcast to other members must not leak creator's contacts-only avatar view.
    peer_group_doc = dict(group_doc)
    peer_group_doc["member_details"] = [
        _build_member_detail(
            u,
            "creator" if str(u["_id"]) == creator_id else "member",
            is_self=False,
            is_contact=False,
        )
        for u in members_list
    ]
    peer_serialized = serialize_doc(peer_group_doc)

    # CRITICAL: Notify every member via Socket.IO room user:<user_id> so group automatically appears in everyone's chat list!
    for mid in all_members:
        try:
            payload = serialized if str(mid) == creator_id else peer_serialized
            await sio.emit("group_created", payload, room=f"user:{mid}")
        except Exception:
            pass

    return serialized

@router.get("/{group_id}", response_model=GroupResponse)
async def get_group(group_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")
    base_q = {"_id": ObjectId(group_id)} if ObjectId.is_valid(group_id) else {"_id": group_id}
    group = await db.groups.find_one(tenant_query(tenant_id, base_q))
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    if not _is_id_in_list(group.get("members"), current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this group")

    canonical_group_id = str(group["_id"])
    group["id"] = canonical_group_id
    creator_norm = _normalize_id(group.get("creator_id"))
    raw_members = group.get("members", [])
    raw_admins = group.get("admins", [])
    members_norm = [_normalize_id(m) for m in raw_members if m is not None] if isinstance(raw_members, list) else []
    admins_norm = [_normalize_id(a) for a in raw_admins if a is not None] if isinstance(raw_admins, list) else []
    group["creator_id"] = creator_norm
    group["members"] = members_norm
    group["admins"] = admins_norm
    
    # Find conversation_id
    conv = await db.conversations.find_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}))
    group["conversation_id"] = str(conv["_id"]) if conv else None

    # Fetch member details with public projection and privacy filtering (same tenant)
    member_obj_ids = [ObjectId(m) for m in members_norm if ObjectId.is_valid(m)]
    members_cursor = db.users.find(tenant_query(tenant_id, {"_id": {"$in": member_obj_ids}}), PUBLIC_USER_PROJECTION)
    members_list = await members_cursor.to_list(length=100)
    saved_me_ids = await _get_saved_me_ids(db, current_user_id, [str(u["_id"]) for u in members_list], tenant_id=tenant_id)
    group["member_details"] = [
        _build_member_detail(
            u,
            "creator" if str(u["_id"]) == creator_norm else ("admin" if _is_id_in_list(admins_norm, u["_id"]) else "member"),
            is_self=(str(u["_id"]) == str(current_user_id)),
            is_contact=(str(u["_id"]) in saved_me_ids),
        )
        for u in members_list
    ]

    return serialize_doc(group)

@router.put("/{group_id}", response_model=GroupResponse)
async def update_group(group_id: str, req: GroupUpdateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")
    query = tenant_query(tenant_id, {"_id": ObjectId(group_id)} if ObjectId.is_valid(group_id) else {"_id": group_id})
    group = await db.groups.find_one(query)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    if not _is_admin_or_creator(group, current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only admins can edit group information")

    update_fields = {"updated_at": datetime.now(timezone.utc)}
    if req.group_name is not None:
        update_fields["group_name"] = req.group_name.strip()
    if req.group_picture is not None:
        update_fields["group_picture"] = req.group_picture
    if req.description is not None:
        update_fields["description"] = req.description.strip()

    await db.groups.update_one(query, {"$set": update_fields})
    updated_group = await db.groups.find_one(query)
    canonical_group_id = str(updated_group["_id"])
    updated_group["id"] = canonical_group_id

    # Broadcast update to group room and member user rooms
    conv = await db.conversations.find_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}))
    if conv:
        conv_id = str(conv["_id"])
        updated_group["conversation_id"] = conv_id
        ser = serialize_doc(updated_group)
        raw_members = updated_group.get("members", [])
        members_list = raw_members if isinstance(raw_members, list) else []
        try:
            await sio.emit("group_updated", ser, room=f"conv:{conv_id}")
            for m in members_list:
                await sio.emit("group_updated", ser, room=f"user:{_normalize_id(m)}")
        except Exception:
            pass

    return serialize_doc(updated_group)

@router.post("/{group_id}/members")
async def add_group_member(group_id: str, req: GroupMemberActionRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")
    query = tenant_query(tenant_id, {"_id": ObjectId(group_id)} if ObjectId.is_valid(group_id) else {"_id": group_id})
    group = await db.groups.find_one(query)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    if not _is_admin_or_creator(group, current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only admins can add members")

    canonical_group_id = str(group["_id"])

    requested_ids = []
    if req.user_ids:
        requested_ids.extend(req.user_ids)
    if req.user_id:
        requested_ids.append(req.user_id)
    # Deduplicate normalized IDs while preserving order
    unique_ids = list(dict.fromkeys([_normalize_id(uid) for uid in requested_ids if uid and str(uid).strip()]))
    if not unique_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one user_id is required")

    raw_members = group.get("members", [])
    existing_members = {_normalize_id(m) for m in raw_members if m is not None} if isinstance(raw_members, list) else set()
    candidate_ids = [uid for uid in unique_ids if uid not in existing_members]
    if not candidate_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected user(s) are already members")

    # Verify target users exist IN THIS TENANT
    valid_obj_ids = [ObjectId(uid) for uid in candidate_ids if ObjectId.is_valid(uid)]
    found_cursor = db.users.find(tenant_query(tenant_id, {"_id": {"$in": valid_obj_ids}}), {"_id": 1})
    found_users = await found_cursor.to_list(length=len(valid_obj_ids) or 1)
    to_add = [str(u["_id"]) for u in found_users]
    if not to_add:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No valid registered users found")

    now = datetime.now(timezone.utc)
    await db.groups.update_one(
        query,
        {"$addToSet": {"members": {"$each": to_add}}, "$set": {"updated_at": now}}
    )
    await db.conversations.update_one(
        tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}),
        {
            "$addToSet": {"participants": {"$each": to_add}},
            "$pull": {"deleted_for": {"$in": to_add}},
            "$set": {"updated_at": now},
        }
    )

    # Notify via Socket.IO
    conv = await db.conversations.find_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}))
    if conv:
        conv_id = str(conv["_id"])
        all_members = list(existing_members | set(to_add))
        try:
            for uid in to_add:
                await sio.emit("member_added", {"group_id": canonical_group_id, "user_id": uid}, room=f"conv:{conv_id}")
                await sio.emit("group_created", {"group_id": canonical_group_id, "conversation_id": conv_id}, room=f"user:{uid}")
            for m in all_members:
                await sio.emit("group_updated", {"group_id": canonical_group_id, "conversation_id": conv_id}, room=f"user:{m}")
        except Exception:
            pass

    count = len(to_add)
    msg = "Member added successfully" if count == 1 else f"{count} members added successfully"
    return {"success": True, "added_user_ids": to_add, "message": msg}

@router.delete("/{group_id}/members/{user_id}")
async def remove_group_member(group_id: str, user_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")
    query = tenant_query(tenant_id, {"_id": ObjectId(group_id)} if ObjectId.is_valid(group_id) else {"_id": group_id})
    group = await db.groups.find_one(query)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    if not _is_admin_or_creator(group, current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only admins can remove members")

    canonical_group_id = str(group["_id"])
    target_user_id = _normalize_id(user_id)
    if target_user_id == _normalize_id(group.get("creator_id")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot remove the group creator")

    await db.groups.update_one(query, {"$pull": {"members": target_user_id, "admins": target_user_id}})
    await db.conversations.update_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}), {"$pull": {"participants": target_user_id}})

    conv = await db.conversations.find_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}))
    if conv:
        raw_members = group.get("members", [])
        members_list = raw_members if isinstance(raw_members, list) else []
        try:
            await sio.emit("member_removed", {"group_id": canonical_group_id, "user_id": target_user_id}, room=f"conv:{str(conv['_id'])}")
            await sio.emit("conversation_deleted", {"conversation_id": str(conv["_id"])}, room=f"user:{target_user_id}")
            for m in members_list:
                m_norm = _normalize_id(m)
                if m_norm and m_norm != target_user_id:
                    await sio.emit("group_updated", {"group_id": canonical_group_id, "conversation_id": str(conv["_id"])}, room=f"user:{m_norm}")
        except Exception:
            pass

    return {"success": True, "message": "Member removed successfully"}

@router.post("/{group_id}/leave")
async def leave_group(group_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    await require_tenant_feature(db, tenant_id, "group_messaging")
    query = tenant_query(tenant_id, {"_id": ObjectId(group_id)} if ObjectId.is_valid(group_id) else {"_id": group_id})
    group = await db.groups.find_one(query)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    if not _is_id_in_list(group.get("members"), current_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this group")

    canonical_group_id = str(group["_id"])
    caller_id = _normalize_id(current_user_id)

    await db.groups.update_one(query, {"$pull": {"members": caller_id, "admins": caller_id}})
    await db.conversations.update_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}), {"$pull": {"participants": caller_id}})

    conv = await db.conversations.find_one(tenant_query(tenant_id, {"type": "group", "group_id": canonical_group_id}))
    if conv:
        raw_members = group.get("members", [])
        members_list = raw_members if isinstance(raw_members, list) else []
        try:
            await sio.emit("member_removed", {"group_id": canonical_group_id, "user_id": caller_id}, room=f"conv:{str(conv['_id'])}")
            await sio.emit("conversation_deleted", {"conversation_id": str(conv["_id"])}, room=f"user:{caller_id}")
            for m in members_list:
                m_norm = _normalize_id(m)
                if m_norm and m_norm != caller_id:
                    await sio.emit("group_updated", {"group_id": canonical_group_id, "conversation_id": str(conv["_id"])}, room=f"user:{m_norm}")
        except Exception:
            pass

    return {"success": True, "message": "You left the group"}
