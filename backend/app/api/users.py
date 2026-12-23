import logging
import re
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends, Query, Request
from app.database.mongodb import get_database
from app.core.authz import (
    PUBLIC_USER_PROJECTION,
    build_public_user_profile,
    get_related_peer_ids,
)
from app.core.rate_limit import enforce_rate_limit, get_client_ip
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, resolve_user_tenant_id, tenant_query
from app.schemas.user import UserUpdateRequest, UserThemeRequest, UserResponse
from app.sockets.socket_manager import sio
from app.utils.helpers import serialize_doc, validate_phone_number

logger = logging.getLogger("lax360.users")
router = APIRouter(prefix="/users", tags=["Users"])

@router.get("/me", response_model=UserResponse)
async def get_my_profile(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    query = {"_id": ObjectId(current_user_id)} if ObjectId.is_valid(current_user_id) else {"_id": current_user_id}
    user = await db.users.find_one(query, PUBLIC_USER_PROJECTION)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user["id"] = str(user["_id"])
    return serialize_doc(user)

@router.put("/me", response_model=UserResponse)
async def update_my_profile(req: UserUpdateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = {"_id": ObjectId(current_user_id)} if ObjectId.is_valid(current_user_id) else {"_id": current_user_id}
    
    update_data = {}
    if req.full_name is not None:
        update_data["full_name"] = req.full_name.strip()
    if req.username is not None:
        new_username = req.username.strip().lower()
        # Ensure unique within the caller's tenant if changed
        existing = await db.users.find_one(
            tenant_query(
                tenant_id,
                {"username": new_username, "_id": {"$ne": ObjectId(current_user_id) if ObjectId.is_valid(current_user_id) else current_user_id}},
            ),
            {"_id": 1},
        )
        if existing:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username is already taken")
        update_data["username"] = new_username
    if req.about is not None:
        update_data["about"] = req.about.strip()
    if req.profile_picture is not None:
        update_data["profile_picture"] = req.profile_picture
    if req.signature_emoji is not None:
        update_data["signature_emoji"] = req.signature_emoji
    if req.theme is not None:
        update_data["theme"] = req.theme
    if req.privacy_settings is not None:
        update_data["privacy_settings"] = req.privacy_settings.model_dump()
    if req.notification_settings is not None:
        update_data["notification_settings"] = req.notification_settings.model_dump()

    update_data["updated_at"] = datetime.now(timezone.utc)

    await db.users.update_one(query, {"$set": update_data})
    updated_user = await db.users.find_one(query, PUBLIC_USER_PROJECTION)
    if not updated_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    updated_user["id"] = str(updated_user["_id"])
    serialized = serialize_doc(updated_user)

    # Real-time synchronization: emit allowlisted public profile only to self and authorized peers
    self_profile_payload = build_public_user_profile(updated_user, is_self=True)
    try:
        await sio.emit("user_profile_updated", self_profile_payload, room=f"user:{current_user_id}")
    except Exception as exc:
        logger.warning("Failed to emit self user_profile_updated for %s: %s", current_user_id, exc)

    try:
        peer_ids, saved_contact_ids = await get_related_peer_ids(db, current_user_id, tenant_id=tenant_id)
        if peer_ids:
            contact_payload = build_public_user_profile(updated_user, is_contact=True)
            non_contact_payload = build_public_user_profile(updated_user, is_contact=False)
            for peer_id in peer_ids:
                payload = contact_payload if peer_id in saved_contact_ids else non_contact_payload
                await sio.emit("user_profile_updated", payload, room=f"user:{peer_id}")
    except Exception as exc:
        # Fail safely: never fall back to a global broadcast.
        logger.warning("Failed to emit peer user_profile_updated for %s: %s", current_user_id, exc)

    return serialized

@router.put("/theme")
async def update_theme(req: UserThemeRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    query = {"_id": ObjectId(current_user_id)} if ObjectId.is_valid(current_user_id) else {"_id": current_user_id}
    await db.users.update_one(query, {"$set": {"theme": req.theme, "updated_at": datetime.now(timezone.utc)}})
    try:
        await sio.emit("user_theme_updated", {"user_id": current_user_id, "theme": req.theme}, room=f"user:{current_user_id}")
    except Exception:
        pass
    return {"success": True, "theme": req.theme}

@router.get("/search")
async def search_users(
    q: str = Query(..., min_length=1),
    current_user_id: str = Depends(get_current_user_id),
    request: Request = None,
):
    ip = get_client_ip(request)
    if ip != "unknown":
        enforce_rate_limit("users_search:ip", ip, limit=40, window_seconds=300)
    enforce_rate_limit("users_search:user", str(current_user_id), limit=30, window_seconds=300)
    db = get_database()
    tenant_id = await resolve_user_tenant_id(db, current_user_id) if getattr(db, "tenants", None) is not None else "lax360"
    raw_q = q.strip()
    regex_pattern = re.compile(re.escape(raw_q), re.IGNORECASE)

    # Exclude current user from search
    self_id = ObjectId(current_user_id) if ObjectId.is_valid(current_user_id) else current_user_id

    or_clauses = [
        {"username": regex_pattern},
        {"full_name": regex_pattern},
    ]
    # Only allow exact normalized E.164 phone-number matching (no partial/suffix enumeration).
    digits = re.sub(r"[^\d]", "", raw_q)
    if raw_q.startswith("+") and digits and validate_phone_number(f"+{digits}"):
        or_clauses.append({"phone_number": f"+{digits}"})

    # Search in registered users within the caller's tenant with public projection
    cursor = db.users.find(
        tenant_query(
            tenant_id,
            {
                "_id": {"$ne": self_id},
                "$or": or_clauses,
            },
        ),
        PUBLIC_USER_PROJECTION,
    ).limit(20)

    users = await cursor.to_list(length=20)
    if not users:
        return []

    # Batch-check which target users have saved current_user_id in their own contacts (same tenant).
    target_ids = [str(u["_id"]) for u in users]
    reverse_rows = await db.contacts.find(
        tenant_query(
            tenant_id,
            {
                "owner_id": {"$in": target_ids},
                "registered_user_id": str(current_user_id),
            },
        ),
        {"owner_id": 1},
    ).to_list(length=len(target_ids))
    saved_me_ids = {str(r["owner_id"]) for r in reverse_rows if r.get("owner_id")}

    results = []
    for u in users:
        uid_str = str(u["_id"])
        public_profile = build_public_user_profile(
            u,
            is_self=False,
            is_contact=(uid_str in saved_me_ids),
        )
        results.append({
            "id": public_profile["id"],
            "full_name": public_profile["full_name"],
            "username": public_profile["username"],
            "profile_picture": public_profile["profile_picture"],
            "about": public_profile["about"],
            "signature_emoji": public_profile["signature_emoji"],
            "online_status": public_profile.get("online_status", False),
            "last_seen": public_profile.get("last_seen"),
            "is_registered": True,
        })
    return results

@router.get("/{user_id}")
async def get_user_by_id(user_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    base_q = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    u = await db.users.find_one(tenant_query(tenant_id, base_q), PUBLIC_USER_PROJECTION)
    if not u:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    target_id = str(u["_id"])
    is_self = target_id == str(current_user_id)
    is_contact = False
    if not is_self:
        contact_doc = await db.contacts.find_one(
            tenant_query(
                tenant_id,
                {
                    "owner_id": target_id,
                    "registered_user_id": str(current_user_id),
                },
            ),
            {"_id": 1},
        )
        is_contact = contact_doc is not None

    public_profile = build_public_user_profile(u, is_self=is_self, is_contact=is_contact)
    return {
        "id": public_profile["id"],
        "full_name": public_profile["full_name"],
        "username": public_profile["username"],
        "profile_picture": public_profile["profile_picture"],
        "about": public_profile["about"],
        "signature_emoji": public_profile["signature_emoji"],
        "online_status": public_profile.get("online_status", False),
        "last_seen": public_profile.get("last_seen"),
        "is_registered": True,
    }
