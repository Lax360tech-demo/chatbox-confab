from datetime import datetime, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException, status, Depends, Request
from app.database.mongodb import get_database
from app.core.rate_limit import enforce_ip_and_identifier_limit, enforce_rate_limit, get_client_ip
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_current_user_id,
    get_user_token_version,
    hash_password,
    hash_token,
    is_token_version_valid,
    verify_password,
)
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    get_user_role,
    is_token_tenant_valid,
    normalize_doc_tenant_id,
    require_active_tenant,
    resolve_tenant_for_auth,
    tenant_query,
)


async def _resolve_auth_tenant_id(db, tenant_slug: str | None) -> str:
    """Resolve active tenant_id for auth flows; defaults explicitly to lax360."""
    if getattr(db, "tenants", None) is not None:
        tenant_doc = await resolve_tenant_for_auth(db, tenant_slug)
        return str(tenant_doc["tenant_id"])
    # Backward compatibility for minimal unit-test fakes without a tenants collection.
    if tenant_slug is None or str(tenant_slug).strip() == "":
        return DEFAULT_TENANT_ID
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant validation unavailable.")


async def _store_refresh_token(
    db,
    *,
    refresh_token: str,
    user_id: str,
    token_version: int,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> None:
    """Persist only the SHA-256 hash and metadata of a newly issued refresh token."""
    payload = decode_token(refresh_token)
    if not payload:
        raise RuntimeError("Failed to decode newly created refresh token.")
    exp_ts = payload.get("exp")
    expires_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc) if isinstance(exp_ts, (int, float)) else datetime.now(timezone.utc)
    now = datetime.now(timezone.utc)
    await db.refresh_tokens.insert_one({
        "token_hash": hash_token(refresh_token),
        "jti": payload.get("jti"),
        "family_id": payload.get("fid"),
        "user_id": str(user_id),
        "tenant_id": str(tenant_id or DEFAULT_TENANT_ID).strip().lower(),
        "token_version": int(token_version),
        "created_at": now,
        "expires_at": expires_at,
        "revoked": False,
        "revoked_at": None,
        "revoked_reason": None,
        "replaced_by_jti": None,
    })


async def _revoke_user_refresh_tokens(db, user_id: str, reason: str, *, tenant_id: str | None = None) -> None:
    """Revoke all active refresh tokens belonging to a user (scoped to tenant when provided)."""
    now = datetime.now(timezone.utc)
    flt = {"user_id": str(user_id), "revoked": {"$ne": True}}
    if tenant_id:
        flt = tenant_query(tenant_id, flt)
    await db.refresh_tokens.update_many(
        flt,
        {"$set": {"revoked": True, "revoked_at": now, "revoked_reason": reason}},
    )
from app.schemas.auth import SendOtpRequest, VerifyOtpRequest, RegisterRequest, LoginRequest, RefreshTokenRequest, ForgotPasswordRequest, TokenResponse
from app.services.otp_service import OTPService
from app.utils.helpers import clean_phone_number, validate_phone_number, serialize_doc

router = APIRouter(prefix="/auth", tags=["Authentication"])

@router.post("/send-otp")
async def send_otp(req: SendOtpRequest, request: Request = None):
    # Validate format
    phone = req.phone_number.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    enforce_ip_and_identifier_limit(
        scope="auth_send_otp",
        request=request,
        identifier=phone,
        ip_limit=10,
        identifier_limit=3,
        window_seconds=900,
    )
    if not validate_phone_number(phone):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid international mobile number with country code (e.g. +919876543210)"
        )
    db = get_database()
    tenant_id = await _resolve_auth_tenant_id(db, req.tenant_slug)
    result = await OTPService.send_otp(phone, tenant_id=tenant_id)
    return result

@router.post("/verify-otp")
async def verify_otp(req: VerifyOtpRequest, request: Request = None):
    phone = req.phone_number.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    enforce_ip_and_identifier_limit(
        scope="auth_verify_otp",
        request=request,
        identifier=phone,
        ip_limit=15,
        identifier_limit=5,
        window_seconds=900,
    )
    db = get_database()
    tenant_id = await _resolve_auth_tenant_id(db, req.tenant_slug)
    is_valid = await OTPService.verify_otp(phone, req.otp_code, tenant_id=tenant_id)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code"
        )
    return {"success": True, "message": "Phone number successfully verified"}

@router.post("/register", response_model=TokenResponse)
async def register(req: RegisterRequest, request: Request = None):
    db = get_database()
    phone = req.phone_number.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    enforce_ip_and_identifier_limit(
        scope="auth_register",
        request=request,
        identifier=phone,
        ip_limit=10,
        identifier_limit=5,
        window_seconds=900,
    )

    if not validate_phone_number(phone):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid mobile number with country code"
        )

    tenant_id = await _resolve_auth_tenant_id(db, req.tenant_slug)
    if getattr(db, "tenants", None) is not None:
        tenant_doc = await db.tenants.find_one({"tenant_id": tenant_id}, {"settings": 1})
        t_settings = (tenant_doc or {}).get("settings") or {}
        if t_settings.get("allow_public_registration", True) is False:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Public registration is disabled for this tenant.",
            )

    # Check if phone already registered within this tenant
    existing_phone = await db.users.find_one(tenant_query(tenant_id, {"phone_number": phone}), {"_id": 1})
    if existing_phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This mobile number is already registered. Please login instead."
        )

    # Check username within this tenant
    username_clean = req.username.strip().lower()
    existing_user = await db.users.find_one(tenant_query(tenant_id, {"username": username_clean}), {"_id": 1})
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username is already taken. Please choose another username."
        )

    # Atomically consume a verified, unused, unexpired OTP BEFORE creating the user (P0-C1).
    otp_consumed = await OTPService.consume_verified_otp(phone, tenant_id=tenant_id)
    if not otp_consumed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Phone number must be verified with a valid OTP before registration."
        )

    now = datetime.now(timezone.utc)
    new_user_doc = {
        "tenant_id": tenant_id,
        "role": "member",
        "full_name": req.full_name.strip(),
        "username": username_clean,
        "phone_number": phone,
        "phone_verified": True,
        "password_hash": hash_password(req.password),
        "profile_picture": req.profile_picture or "",
        "about": req.about or "Hey there! I am using Lax360 Meetings.",
        "signature_emoji": req.signature_emoji or "🚀",
        "theme": "bw",
        "privacy_settings": {
            "last_seen": "everyone",
            "online_status": "everyone",
            "profile_picture": "everyone",
            "about": "everyone",
            "read_receipts": True,
            "chronicle_privacy": "contacts"
        },
        "notification_settings": {
            "messages": True,
            "groups": True,
            "calls": True,
            "sound": True,
            "preview": True
        },
        "created_at": now,
        "updated_at": now,
        "last_seen": now,
        "online_status": True
    }

    insert_result = await db.users.insert_one(new_user_doc)
    user_id = str(insert_result.inserted_id)

    # Important requirement: Automatically update saved contacts within THIS TENANT only!
    import re
    digits = re.sub(r'[^\d]', '', phone)[-10:] if len(re.sub(r'[^\d]', '', phone)) >= 10 else re.sub(r'[^\d]', '', phone)
    await db.contacts.update_many(
        tenant_query(
            tenant_id,
            {"$or": [
                {"phone_number": phone},
                {"phone_number": f"+{digits}"},
                {"phone_number": digits},
                {"phone_number": {"$regex": f"{digits}$"}}
            ]},
        ),
        {"$set": {"registration_status": "registered", "registered_user_id": user_id}}
    )

    # Create tokens bound to tenant_id
    access_token = create_access_token(user_id, token_version=0, tenant_id=tenant_id, role="member")
    refresh_token = create_refresh_token(user_id, token_version=0, tenant_id=tenant_id)
    await _store_refresh_token(db, refresh_token=refresh_token, user_id=user_id, token_version=0, tenant_id=tenant_id)

    new_user_doc["_id"] = user_id
    del new_user_doc["password_hash"]

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": serialize_doc(new_user_doc)
    }

@router.post("/login", response_model=TokenResponse)
async def login(req: LoginRequest, request: Request = None):
    db = get_database()
    identifier = req.identifier.strip()
    enforce_ip_and_identifier_limit(
        scope="auth_login",
        request=request,
        identifier=identifier,
        ip_limit=20,
        identifier_limit=10,
        window_seconds=900,
    )
    
    tenant_id = await _resolve_auth_tenant_id(db, req.tenant_slug)

    # Try finding user by phone_number or username within this tenant
    user = await db.users.find_one(
        tenant_query(
            tenant_id,
            {
                "$or": [
                    {"phone_number": identifier},
                    {"phone_number": "+" + identifier.lstrip("+")},
                    {"username": identifier.lower()}
                ]
            },
        )
    )

    if not user or not verify_password(req.password, user.get("password_hash", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials."
        )

    user_id = str(user["_id"])
    user_tenant_id = normalize_doc_tenant_id(user)
    user_role = get_user_role(user)
    token_version = get_user_token_version(user)
    access_token = create_access_token(user_id, token_version=token_version, tenant_id=user_tenant_id, role=user_role)
    refresh_token = create_refresh_token(user_id, token_version=token_version, tenant_id=user_tenant_id)
    await _store_refresh_token(db, refresh_token=refresh_token, user_id=user_id, token_version=token_version, tenant_id=user_tenant_id)

    # Update last seen and online
    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"last_seen": datetime.now(timezone.utc), "online_status": True}}
    )

    user_data = dict(user)
    user_data["_id"] = user_id
    user_data.pop("password_hash", None)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": serialize_doc(user_data)
    }

@router.post("/refresh")
async def refresh_token(req: RefreshTokenRequest, request: Request = None):
    ip = get_client_ip(request)
    if ip != "unknown":
        enforce_rate_limit("auth_refresh:ip", ip, limit=30, window_seconds=900)
    payload = decode_token(req.refresh_token)
    if not payload or payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token"
        )
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token")
    db = get_database()
    query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    user = await db.users.find_one(query, {"_id": 1, "token_version": 1, "tenant_id": 1, "role": 1})
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    if not is_token_version_valid(payload, user):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token has been revoked")
    if not is_token_tenant_valid(payload, user):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token tenant mismatch")

    user_tenant_id = normalize_doc_tenant_id(user)
    if getattr(db, "tenants", None) is not None:
        await require_active_tenant(db, user_tenant_id)
    user_role = get_user_role(user)

    now = datetime.now(timezone.utc)
    token_version = get_user_token_version(user)
    presented_hash = hash_token(req.refresh_token)
    record = await db.refresh_tokens.find_one(tenant_query(user_tenant_id, {"token_hash": presented_hash}))

    family_id = None
    if record is not None:
        family_id = record.get("family_id")
        if record.get("revoked") is True:
            # Reuse detection: replay of an already-rotated token compromises the whole family.
            if record.get("revoked_reason") == "rotated" and family_id:
                await db.refresh_tokens.update_many(
                    tenant_query(user_tenant_id, {"family_id": family_id, "revoked": {"$ne": True}}),
                    {"$set": {"revoked": True, "revoked_at": now, "revoked_reason": "reuse_detected"}},
                )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token has been revoked")

        record_expiry = record.get("expires_at")
        if isinstance(record_expiry, datetime):
            if record_expiry.tzinfo is None:
                record_expiry = record_expiry.replace(tzinfo=timezone.utc)
            if now >= record_expiry:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token")

        new_access_token = create_access_token(user_id, token_version=token_version, tenant_id=user_tenant_id, role=user_role)
        new_refresh_token = create_refresh_token(user_id, family_id=family_id, token_version=token_version, tenant_id=user_tenant_id)
        new_payload = decode_token(new_refresh_token)
        new_jti = new_payload.get("jti") if new_payload else None

        rotated = await db.refresh_tokens.find_one_and_update(
            tenant_query(user_tenant_id, {"_id": record["_id"], "revoked": {"$ne": True}}),
            {
                "$set": {
                    "revoked": True,
                    "revoked_at": now,
                    "revoked_reason": "rotated",
                    "replaced_by_jti": new_jti,
                }
            },
        )
        if rotated is None:
            # Concurrent rotation race: treat as reuse and revoke the token family.
            if family_id:
                await db.refresh_tokens.update_many(
                    tenant_query(user_tenant_id, {"family_id": family_id, "revoked": {"$ne": True}}),
                    {"$set": {"revoked": True, "revoked_at": now, "revoked_reason": "reuse_detected"}},
                )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token has been revoked")
    else:
        # Newly issued Batch 2E tokens (carrying jti) must exist in db.refresh_tokens.
        if payload.get("jti"):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked refresh token")
        # Legacy pre-Batch-2E token migration: allow one-time upgrade while token_version == 0.
        if token_version != 0 or user_tenant_id != DEFAULT_TENANT_ID:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token has been revoked")
        new_access_token = create_access_token(user_id, token_version=token_version, tenant_id=user_tenant_id, role=user_role)
        new_refresh_token = create_refresh_token(user_id, token_version=token_version, tenant_id=user_tenant_id)
        new_payload = decode_token(new_refresh_token)
        new_jti = new_payload.get("jti") if new_payload else None
        exp_ts = payload.get("exp")
        legacy_expires_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc) if isinstance(exp_ts, (int, float)) else now
        # Tombstone the legacy token hash so it cannot be replayed while token_version == 0.
        await db.refresh_tokens.insert_one({
            "token_hash": presented_hash,
            "jti": None,
            "family_id": new_payload.get("fid") if new_payload else None,
            "user_id": str(user_id),
            "tenant_id": user_tenant_id,
            "token_version": token_version,
            "created_at": now,
            "expires_at": legacy_expires_at,
            "revoked": True,
            "revoked_at": now,
            "revoked_reason": "legacy_migrated",
            "replaced_by_jti": new_jti,
        })

    await _store_refresh_token(db, refresh_token=new_refresh_token, user_id=str(user_id), token_version=token_version, tenant_id=user_tenant_id)
    return {
        "access_token": new_access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer"
    }

@router.post("/forgot-password")
async def forgot_password(req: ForgotPasswordRequest, request: Request = None):
    db = get_database()
    phone = req.phone_number.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    enforce_ip_and_identifier_limit(
        scope="auth_forgot_password",
        request=request,
        identifier=phone,
        ip_limit=10,
        identifier_limit=5,
        window_seconds=900,
    )
    tenant_id = await _resolve_auth_tenant_id(db, req.tenant_slug)

    is_valid = await OTPService.verify_otp(phone, req.otp_code, tenant_id=tenant_id)
    if not is_valid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")

    # Atomically consume OTP so it cannot be replayed on forgot-password or registration.
    consumed = await OTPService.consume_verified_otp(phone, tenant_id=tenant_id)
    if not consumed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")

    user = await db.users.find_one(tenant_query(tenant_id, {"phone_number": phone}), {"_id": 1})
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found with this mobile number")

    await db.users.update_one(
        tenant_query(tenant_id, {"_id": user["_id"]}),
        {
            "$set": {"password_hash": hash_password(req.new_password)},
            "$inc": {"token_version": 1},
        },
    )
    await _revoke_user_refresh_tokens(db, str(user["_id"]), reason="password_reset", tenant_id=tenant_id)
    return {"success": True, "message": "Password updated successfully. Please log in with your new password."}

@router.post("/logout")
async def logout(current_user_id: str = Depends(get_current_user_id)):
    db = get_database()
    query = {"_id": ObjectId(current_user_id)} if ObjectId.is_valid(current_user_id) else {"_id": current_user_id}
    user_doc = await db.users.find_one(query, {"_id": 1, "tenant_id": 1})
    tenant_id = normalize_doc_tenant_id(user_doc) if user_doc else DEFAULT_TENANT_ID
    await db.users.update_one(
        query,
        {
            "$set": {"online_status": False, "last_seen": datetime.now(timezone.utc)},
            "$inc": {"token_version": 1},
        },
    )
    await _revoke_user_refresh_tokens(db, str(current_user_id), reason="logout", tenant_id=tenant_id)
    return {"success": True, "message": "Logged out successfully"}
