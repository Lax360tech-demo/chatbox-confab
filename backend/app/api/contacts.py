from datetime import datetime, timezone
import logging
import re
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends, Query, Request
from app.database.mongodb import get_database
from app.core.authz import PUBLIC_USER_PROJECTION, build_public_user_profile
from app.core.rate_limit import enforce_rate_limit, get_client_ip
from app.core.security import get_current_user_id
from app.core.tenant import get_scoped_tenant_id, resolve_user_tenant_id, tenant_query
from app.schemas.contact import ContactCreateRequest, ContactUpdateRequest, ContactResponse, CategoryCreateRequest, CategoryResponse
from app.sockets.socket_manager import sio
from app.utils.helpers import clean_phone_number, validate_phone_number, get_phone_search_filter, serialize_doc

logger = logging.getLogger("lax360.contacts")
router = APIRouter(prefix="/contacts", tags=["Contacts"])

_PUBLIC_ENRICHED_FIELDS = ("profile_picture", "username", "signature_emoji", "about")
_PRESENCE_ENRICHED_FIELDS = ("online_status", "last_seen")


def _normalize_registration_lookup_phone(raw_phone: str) -> tuple[str, int]:
    """Normalize and validate a full phone number for registration lookup.

    Accepts valid international E.164 numbers (7-15 digits with country code,
    optional separators) or full 10-15 digit numbers without '+', and rejects
    partial/incomplete queries.
    """
    cleaned = (raw_phone or "").strip()
    digits = re.sub(r"[^\d]", "", cleaned)
    if not digits:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid international mobile number (e.g. +919876543210).",
        )

    candidate = f"+{digits}"
    if not cleaned.startswith("+") and len(digits) < 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid full mobile number with country code (e.g. +919876543210).",
        )

    if not validate_phone_number(candidate):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid international mobile number (e.g. +919876543210).",
        )

    return candidate, len(digits)


async def _is_in_target_contacts(db, target_user_id: str, viewer_user_id: str, *, tenant_id: str = "lax360") -> bool:
    """Return True only if target user saved viewer in the target user's own contacts (same tenant)."""
    if not target_user_id or not viewer_user_id or str(target_user_id) == str(viewer_user_id):
        return False
    doc = await db.contacts.find_one(
        tenant_query(
            tenant_id,
            {
                "owner_id": str(target_user_id),
                "registered_user_id": str(viewer_user_id),
            },
        ),
        {"_id": 1},
    )
    return doc is not None


async def _get_users_who_saved_me(db, current_user_id: str, *, tenant_id: str = "lax360") -> set[str]:
    """Batch-fetch user IDs who have saved `current_user_id` in their own contacts (same tenant)."""
    rows = await db.contacts.find(
        tenant_query(tenant_id, {"registered_user_id": str(current_user_id)}),
        {"owner_id": 1},
    ).to_list(length=1000)
    return {str(r["owner_id"]) for r in rows if r.get("owner_id")}


def _clear_enriched_fields(target_doc: dict) -> None:
    """Remove any stale enriched profile/presence fields from a contact dict."""
    for field in (*_PUBLIC_ENRICHED_FIELDS, *_PRESENCE_ENRICHED_FIELDS):
        target_doc.pop(field, None)


def _apply_public_profile_enrichment(
    target_doc: dict,
    user_doc: dict,
    *,
    is_self: bool,
    is_contact: bool,
) -> None:
    """Enrich a contact dict using strictly allowlisted, privacy-filtered user fields.

    Explicitly overwrites/clears hidden fields so stale private data is never retained.
    """
    public_profile = build_public_user_profile(
        user_doc,
        is_self=is_self,
        is_contact=is_contact,
    )
    for field in _PUBLIC_ENRICHED_FIELDS:
        target_doc[field] = public_profile.get(field, "")
    for field in _PRESENCE_ENRICHED_FIELDS:
        if field in public_profile:
            target_doc[field] = public_profile[field]
        else:
            target_doc.pop(field, None)


@router.get("/check-registration")
async def check_registration(
    phone: str = Query(..., description="Full international mobile number to check"),
    current_user_id: str = Depends(get_current_user_id),
    request: Request = None,
):
    ip = get_client_ip(request)
    if ip != "unknown":
        enforce_rate_limit("contacts_check_reg:ip", ip, limit=30, window_seconds=300)
    enforce_rate_limit("contacts_check_reg:user", str(current_user_id), limit=20, window_seconds=300)
    normalized_phone, digit_count = _normalize_registration_lookup_phone(phone)
    db = get_database()
    tenant_id = await resolve_user_tenant_id(db, current_user_id) if getattr(db, "tenants", None) is not None else "lax360"
    # Use exact match for valid shorter E.164 numbers (<10 digits) to avoid suffix collisions.
    base_filter = {"phone_number": normalized_phone} if digit_count < 10 else get_phone_search_filter(normalized_phone)
    user = await db.users.find_one(tenant_query(tenant_id, base_filter), PUBLIC_USER_PROJECTION)
    if user:
        target_id = str(user["_id"])
        is_self = target_id == str(current_user_id)
        is_contact = False if is_self else await _is_in_target_contacts(db, target_id, current_user_id, tenant_id=tenant_id)
        public_profile = build_public_user_profile(user, is_self=is_self, is_contact=is_contact)
        return {
            "is_registered": True,
            "user": public_profile,
        }
    return {"is_registered": False, "user": None}

@router.post("", response_model=ContactResponse)
async def add_contact(req: ContactCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    
    # 1. Clean and validate phone number
    normalized_phone = clean_phone_number(req.country_code, req.mobile_number)
    if not validate_phone_number(normalized_phone):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid mobile number."
        )

    # 2. Check if user is adding their own number
    my_user = await db.users.find_one(
        {"_id": ObjectId(current_user_id) if ObjectId.is_valid(current_user_id) else current_user_id},
        PUBLIC_USER_PROJECTION,
    )
    if my_user and my_user.get("phone_number") == normalized_phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot add your own mobile number as a contact."
        )

    # 3. Check whether mobile number belongs to an existing registered user IN THIS TENANT
    registered_user = await db.users.find_one(
        tenant_query(tenant_id, get_phone_search_filter(normalized_phone)),
        PUBLIC_USER_PROJECTION,
    )

    # 4. Check if contact already saved by this user in this tenant
    phone_filter = get_phone_search_filter(normalized_phone)
    phone_filter["owner_id"] = current_user_id
    existing_contact = await db.contacts.find_one(tenant_query(tenant_id, phone_filter))
    
    if existing_contact:
        # Instead of blocking the user, refresh and update the existing contact's registration status!
        update_data = {
            "updated_at": datetime.now(timezone.utc),
            "contact_name": req.contact_name.strip() or existing_contact.get("contact_name")
        }
        if req.contact_emoji is not None:
            update_data["contact_emoji"] = req.contact_emoji
        if registered_user:
            update_data["registration_status"] = "registered"
            update_data["registered_user_id"] = str(registered_user["_id"])
            update_data["phone_number"] = registered_user.get("phone_number", normalized_phone)
        
        await db.contacts.update_one({"_id": existing_contact["_id"]}, {"$set": update_data})
        updated = await db.contacts.find_one({"_id": existing_contact["_id"]})
        updated["id"] = str(updated["_id"])
        if registered_user:
            target_id = str(registered_user["_id"])
            is_self = target_id == str(current_user_id)
            is_contact = False if is_self else await _is_in_target_contacts(db, target_id, current_user_id, tenant_id=tenant_id)
            _apply_public_profile_enrichment(updated, registered_user, is_self=is_self, is_contact=is_contact)
        else:
            _clear_enriched_fields(updated)

        ser = serialize_doc(updated)
        try:
            await sio.emit("contact_updated", ser, room=f"user:{current_user_id}")
        except Exception:
            pass
        return ser

    now = datetime.now(timezone.utc)
    contact_doc = {
        "tenant_id": tenant_id,
        "owner_id": current_user_id,
        "contact_name": req.contact_name.strip(),
        "contact_emoji": req.contact_emoji or "",
        "phone_number": registered_user["phone_number"] if registered_user else normalized_phone,
        "country_code": req.country_code.strip(),
        "registered_user_id": str(registered_user["_id"]) if registered_user else None,
        "registration_status": "registered" if registered_user else "unregistered",
        "categories": req.categories or [],
        "created_at": now,
        "updated_at": now
    }

    insert_result = await db.contacts.insert_one(contact_doc)
    contact_doc["id"] = str(insert_result.inserted_id)

    # Enrich with privacy-filtered public profile info if registered
    if registered_user:
        target_id = str(registered_user["_id"])
        is_self = target_id == str(current_user_id)
        is_contact = False if is_self else await _is_in_target_contacts(db, target_id, current_user_id, tenant_id=tenant_id)
        _apply_public_profile_enrichment(contact_doc, registered_user, is_self=is_self, is_contact=is_contact)
    else:
        _clear_enriched_fields(contact_doc)

    ser = serialize_doc(contact_doc)
    try:
        await sio.emit("contact_updated", ser, room=f"user:{current_user_id}")
    except Exception:
        pass
    return ser

@router.get("", response_model=list[ContactResponse])
async def list_contacts(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    cursor = db.contacts.find(tenant_query(tenant_id, {"owner_id": current_user_id})).sort("contact_name", 1)
    contacts = await cursor.to_list(length=1000)

    # Single batch lookup of users who saved current_user_id (same tenant).
    saved_me_ids = await _get_users_who_saved_me(db, current_user_id, tenant_id=tenant_id)

    results = []
    for c in contacts:
        c["id"] = str(c["_id"])
        
        # Check if registered user exists (auto-update if registered meanwhile)
        if c.get("phone_number"):
            was_unregistered = c.get("registration_status") != "registered" or not c.get("registered_user_id")
            registered_user = await db.users.find_one(
                tenant_query(tenant_id, get_phone_search_filter(c["phone_number"])),
                PUBLIC_USER_PROJECTION,
            )
            if registered_user:
                reg_id_str = str(registered_user["_id"])
                c["registration_status"] = "registered"
                c["registered_user_id"] = reg_id_str
                is_self = reg_id_str == str(current_user_id)
                is_contact = False if is_self else (reg_id_str in saved_me_ids)
                _apply_public_profile_enrichment(c, registered_user, is_self=is_self, is_contact=is_contact)
                # Persist updated status in MongoDB
                if was_unregistered:
                    await db.contacts.update_one(
                        {"_id": c["_id"]},
                        {"$set": {
                            "registration_status": "registered",
                            "registered_user_id": reg_id_str,
                            "phone_number": registered_user.get("phone_number", c["phone_number"])
                        }}
                    )
            else:
                c["registration_status"] = "unregistered"
                c["registered_user_id"] = None
                _clear_enriched_fields(c)
        else:
            _clear_enriched_fields(c)
        
        results.append(serialize_doc(c))
    return results

@router.put("/{contact_id}", response_model=ContactResponse)
async def update_contact(contact_id: str, req: ContactUpdateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(
        tenant_id,
        {
            "_id": ObjectId(contact_id) if ObjectId.is_valid(contact_id) else contact_id,
            "owner_id": current_user_id,
        },
    )
    contact = await db.contacts.find_one(query)
    if not contact:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")

    update_fields = {"updated_at": datetime.now(timezone.utc)}
    if req.contact_name is not None:
        update_fields["contact_name"] = req.contact_name.strip()
    if req.contact_emoji is not None:
        update_fields["contact_emoji"] = req.contact_emoji
    if req.categories is not None:
        update_fields["categories"] = req.categories

    await db.contacts.update_one(query, {"$set": update_fields})
    updated = await db.contacts.find_one(query)
    updated["id"] = str(updated["_id"])

    # Enrich with privacy-filtered public profile info if registered
    if updated.get("registered_user_id"):
        reg_id_str = str(updated["registered_user_id"])
        reg_id = ObjectId(reg_id_str) if ObjectId.is_valid(reg_id_str) else reg_id_str
        reg_user = await db.users.find_one(tenant_query(tenant_id, {"_id": reg_id}), PUBLIC_USER_PROJECTION)
        if reg_user:
            target_id = str(reg_user["_id"])
            is_self = target_id == str(current_user_id)
            is_contact = False if is_self else await _is_in_target_contacts(db, target_id, current_user_id, tenant_id=tenant_id)
            _apply_public_profile_enrichment(updated, reg_user, is_self=is_self, is_contact=is_contact)
        else:
            _clear_enriched_fields(updated)
    else:
        _clear_enriched_fields(updated)

    ser = serialize_doc(updated)
    try:
        await sio.emit("contact_updated", ser, room=f"user:{current_user_id}")
    except Exception:
        pass
    return ser

@router.delete("/{contact_id}")
async def delete_contact(contact_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(
        tenant_id,
        {
            "_id": ObjectId(contact_id) if ObjectId.is_valid(contact_id) else contact_id,
            "owner_id": current_user_id,
        },
    )
    res = await db.contacts.delete_one(query)
    if res.deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    
    try:
        await sio.emit("contact_deleted", {"contact_id": contact_id}, room=f"user:{current_user_id}")
    except Exception:
        pass
    return {"success": True, "message": "Contact deleted successfully"}

# Contact Categories ("My Lists")
@router.get("/categories/all", response_model=list[CategoryResponse])
async def get_my_categories(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    cursor = db.categories.find(tenant_query(tenant_id, {"user_id": current_user_id}))
    cats = await cursor.to_list(length=100)
    # If user has no custom categories yet, initialize defaults: Favorites, Personal, Business, Family, Friends
    if not cats:
        defaults = ["Favorites", "Personal", "Business", "Family", "Friends"]
        now = datetime.now(timezone.utc)
        docs = [
            {"tenant_id": tenant_id, "user_id": current_user_id, "category_name": d, "contact_ids": [], "created_at": now}
            for d in defaults
        ]
        await db.categories.insert_many(docs)
        cursor = db.categories.find(tenant_query(tenant_id, {"user_id": current_user_id}))
        cats = await cursor.to_list(length=100)

    results = []
    for c in cats:
        c["id"] = str(c["_id"])
        results.append(serialize_doc(c))
    return results

@router.post("/categories", response_model=CategoryResponse)
async def create_category(req: CategoryCreateRequest, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    cat_name = req.category_name.strip()
    existing = await db.categories.find_one(
        tenant_query(tenant_id, {"user_id": current_user_id, "category_name": cat_name})
    )
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Category already exists")

    new_cat = {
        "tenant_id": tenant_id,
        "user_id": current_user_id,
        "category_name": cat_name,
        "contact_ids": [],
        "created_at": datetime.now(timezone.utc)
    }
    res = await db.categories.insert_one(new_cat)
    new_cat["id"] = str(res.inserted_id)
    return serialize_doc(new_cat)

@router.delete("/categories/{category_id}")
async def delete_category(category_id: str, current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    tenant_id = await get_scoped_tenant_id(db, current_user_id)
    query = tenant_query(
        tenant_id,
        {
            "_id": ObjectId(category_id) if ObjectId.is_valid(category_id) else category_id,
            "user_id": current_user_id,
        },
    )
    await db.categories.delete_one(query)
    return {"success": True, "message": "Category deleted"}
