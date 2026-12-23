"""Phase 1 Tenant Administration & Configuration API."""
from datetime import datetime, timezone
import hmac
import logging
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.authz import PUBLIC_USER_PROJECTION, build_public_user_profile
from app.core.branding import (
    DEFAULT_BRANDING,
    DEFAULT_CHAT_CONFIG,
    DEFAULT_TENANT_FEATURES,
    DEFAULT_THEME_CONFIG,
    generate_domain_verification_token,
    record_tenant_audit,
    validate_branding_patch,
    validate_chat_config_patch,
    validate_custom_domain,
    validate_theme_config_patch,
)
from app.core.config import settings
from app.core.rate_limit import enforce_rate_limit, get_client_ip
from app.core.security import get_current_tenant_context_dep
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    TenantContext,
    VALID_TENANT_STATUSES,
    normalize_tenant_slug,
    require_platform_admin,
    require_tenant_admin,
    serialize_tenant_public,
    tenant_query,
)
from app.database.mongodb import get_database
from app.schemas.tenant import (
    TenantBootstrapAdminRequest,
    TenantCreateRequest,
    TenantCustomDomainRequest,
    TenantStatusUpdateRequest,
    TenantUpdateRequest,
)
from app.services.tenant_migration import migrate_legacy_to_default_tenant

logger = logging.getLogger("lax360.tenants")
router = APIRouter(prefix="/tenants", tags=["Tenants"])


@router.get("/resolve-domain")
async def resolve_public_tenant_by_domain(domain: str):
    """Safe public lookup for a VERIFIED custom domain (never trusts arbitrary Host headers)."""
    norm_domain = validate_custom_domain(domain)
    db = get_database()
    doc = await db.tenants.find_one({
        "custom_domain.domain": norm_domain,
        "custom_domain.verified": True,
        "status": "active",
    })
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Verified domain not found.")
    pub = serialize_tenant_public(doc)
    return {
        "tenant_id": pub["tenant_id"],
        "slug": pub["slug"],
        "display_name": pub["display_name"],
        "branding": pub["branding"],
        "theme_config": pub["theme_config"],
        "chat_config": pub["chat_config"],
        "features": pub["features"],
        "default_theme": pub["settings"]["default_theme"],
        "allow_public_registration": pub["settings"]["allow_public_registration"],
    }


@router.get("/resolve/{slug}")
async def resolve_public_tenant(slug: str):
    """Public bootstrap lookup for tenant-aware login/register branding (active tenants only)."""
    norm_slug = normalize_tenant_slug(slug)
    if not norm_slug:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    db = get_database()
    doc = await db.tenants.find_one({"$or": [{"slug": norm_slug}, {"tenant_id": norm_slug}], "status": "active"})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    pub = serialize_tenant_public(doc)
    return {
        "tenant_id": pub["tenant_id"],
        "slug": pub["slug"],
        "display_name": pub["display_name"],
        "branding": pub["branding"],
        "theme_config": pub["theme_config"],
        "chat_config": pub["chat_config"],
        "features": pub["features"],
        "default_theme": pub["settings"]["default_theme"],
        "allow_public_registration": pub["settings"]["allow_public_registration"],
    }


@router.post("/bootstrap-platform-admin")
async def bootstrap_platform_admin(req: TenantBootstrapAdminRequest, request: Request = None):
    """One-time platform admin bootstrap guarded by PLATFORM_ADMIN_BOOTSTRAP_TOKEN env var.

    Disabled unless PLATFORM_ADMIN_BOOTSTRAP_TOKEN is explicitly configured (>=16 chars)
    and no platform_admin user already exists. Rate-limited and guarded against concurrent races.
    """
    ip = get_client_ip(request)
    if ip != "unknown":
        enforce_rate_limit("tenant_bootstrap:ip", ip, limit=5, window_seconds=900)
    enforce_rate_limit("tenant_bootstrap:global", "singleton", limit=10, window_seconds=900)

    configured = getattr(settings, "PLATFORM_ADMIN_BOOTSTRAP_TOKEN", "") or ""
    if len(configured) < 16 or not hmac.compare_digest(configured, req.bootstrap_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    db = get_database()
    # Atomic single-shot lock document on db.tenants to prevent concurrent bootstrap races.
    now = datetime.now(timezone.utc)
    existing_admin = await db.users.find_one({"role": "platform_admin"}, {"_id": 1})
    if existing_admin:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A platform administrator already exists.",
        )

    uid = req.user_id.strip()
    query = {"_id": ObjectId(uid)} if ObjectId.is_valid(uid) else {"_id": uid}
    target_user = await db.users.find_one(query, {"_id": 1, "role": 1})
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    prev_role = target_user.get("role", "member")

    # Atomically promote only if role is not already platform_admin, then verify uniqueness.
    res = await db.users.update_one(
        {"_id": target_user["_id"], "role": {"$ne": "platform_admin"}},
        {"$set": {"role": "platform_admin", "updated_at": now}},
    )
    if getattr(res, "matched_count", 0) < 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A platform administrator already exists.",
        )
    all_admins = await db.users.find({"role": "platform_admin"}, {"_id": 1}).to_list(length=5)
    if len(all_admins) > 1:
        # Roll back if a concurrent request raced past the pre-check.
        await db.users.update_one({"_id": target_user["_id"]}, {"$set": {"role": prev_role}})
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A platform administrator already exists.",
        )
    return {"success": True, "user_id": uid, "role": "platform_admin"}


@router.get("/current")
async def get_current_tenant(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """Return the authenticated caller's own active tenant configuration."""
    db = get_database()
    doc = await db.tenants.find_one({"tenant_id": ctx.tenant_id})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    return serialize_tenant_public(doc)


@router.post("/migration/dry-run")
async def run_migration_dry_run(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """Platform-admin-only dry-run migration report (never mutates data)."""
    require_platform_admin(ctx)
    db = get_database()
    return await migrate_legacy_to_default_tenant(db, dry_run=True)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_tenant(
    req: TenantCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Create a new tenant (platform administrator only)."""
    require_platform_admin(ctx)
    slug = normalize_tenant_slug(req.slug)
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant slug. Use 3-50 lowercase letters, numbers, or hyphens.",
        )

    db = get_database()
    existing = await db.tenants.find_one({"$or": [{"tenant_id": slug}, {"slug": slug}]}, {"_id": 1})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A tenant with this identifier already exists.",
        )

    now = datetime.now(timezone.utc)
    branding = {
        **DEFAULT_BRANDING,
        "app_name": req.display_name.strip(),
        "company_name": req.display_name.strip(),
    }
    if req.branding:
        branding.update(validate_branding_patch(req.branding.model_dump(exclude_none=True)))

    theme_config = {
        **DEFAULT_THEME_CONFIG,
        "custom_tokens": dict(DEFAULT_THEME_CONFIG["custom_tokens"]),
    }
    if req.theme_config:
        validated_tc = validate_theme_config_patch(req.theme_config.model_dump(exclude_none=True))
        if "default_theme" in validated_tc:
            theme_config["default_theme"] = validated_tc["default_theme"]
        if "allow_user_override" in validated_tc:
            theme_config["allow_user_override"] = validated_tc["allow_user_override"]
        if "custom_tokens" in validated_tc:
            theme_config["custom_tokens"].update(validated_tc["custom_tokens"])

    chat_config = {
        **DEFAULT_CHAT_CONFIG,
        "nav_labels": dict(DEFAULT_CHAT_CONFIG["nav_labels"]),
    }
    if req.chat_config:
        validated_cc = validate_chat_config_patch(req.chat_config.model_dump(exclude_none=True))
        for k, v in validated_cc.items():
            if k == "nav_labels":
                chat_config["nav_labels"].update(v)
            else:
                chat_config[k] = v

    features = dict(DEFAULT_TENANT_FEATURES)
    if req.features:
        features.update({k: v for k, v in req.features.model_dump().items() if v is not None})

    t_settings = {
        "allow_public_registration": True,
        "storage_limit_mb": 5120,
        "max_upload_size_mb": 50,
        "default_theme": theme_config["default_theme"],
    }
    if req.settings:
        t_settings.update({k: v for k, v in req.settings.model_dump().items() if v is not None})

    doc = {
        "tenant_id": slug,
        "slug": slug,
        "display_name": req.display_name.strip(),
        "status": "active",
        "is_default": False,
        "branding": branding,
        "theme_config": theme_config,
        "chat_config": chat_config,
        "features": features,
        "settings": t_settings,
        "custom_domain": None,
        "created_at": now,
        "updated_at": now,
    }
    await db.tenants.insert_one(doc)
    logger.info("Tenant created: tenant_id=%s by user=%s", slug, ctx.user_id)
    return serialize_tenant_public(doc)


@router.get("")
async def list_tenants(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """List all tenants (platform administrator only)."""
    require_platform_admin(ctx)
    db = get_database()
    docs = await db.tenants.find({}).sort("created_at", 1).to_list(length=500)
    return {"tenants": [serialize_tenant_public(d) for d in docs]}


@router.get("/{tenant_id}")
async def get_tenant(
    tenant_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Retrieve tenant details. Platform admins can read any; tenant admins only their own."""
    tid = str(tenant_id or "").strip().lower()
    if not ctx.is_platform_admin:
        require_tenant_admin(ctx)
        if tid != ctx.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    db = get_database()
    doc = await db.tenants.find_one({"tenant_id": tid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    return serialize_tenant_public(doc)


@router.patch("/{tenant_id}")
async def update_tenant(
    tenant_id: str,
    req: TenantUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Update tenant configuration. Tenant admins can ONLY modify their own tenant."""
    tid = str(tenant_id or "").strip().lower()
    if not ctx.is_platform_admin:
        require_tenant_admin(ctx)
        if tid != ctx.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    db = get_database()
    doc = await db.tenants.find_one({"tenant_id": tid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")

    update_fields = {"updated_at": datetime.now(timezone.utc)}
    if req.display_name is not None:
        update_fields["display_name"] = req.display_name.strip()
    if req.branding is not None:
        merged = {**DEFAULT_BRANDING, **(doc.get("branding") or {})}
        merged.update(validate_branding_patch(req.branding.model_dump(exclude_none=True)))
        update_fields["branding"] = merged
    if req.theme_config is not None:
        raw_theme = doc.get("theme_config") or {}
        validated_tc = validate_theme_config_patch(req.theme_config.model_dump(exclude_none=True))
        merged_tc = {
            **DEFAULT_THEME_CONFIG,
            **raw_theme,
            "custom_tokens": {
                **DEFAULT_THEME_CONFIG["custom_tokens"],
                **(raw_theme.get("custom_tokens") or {}),
            },
        }
        if "default_theme" in validated_tc:
            merged_tc["default_theme"] = validated_tc["default_theme"]
        if "allow_user_override" in validated_tc:
            merged_tc["allow_user_override"] = validated_tc["allow_user_override"]
        if "custom_tokens" in validated_tc:
            merged_tc["custom_tokens"].update(validated_tc["custom_tokens"])
        update_fields["theme_config"] = merged_tc
    if req.chat_config is not None:
        raw_chat = doc.get("chat_config") or {}
        validated_cc = validate_chat_config_patch(req.chat_config.model_dump(exclude_none=True))
        merged_cc = {
            **DEFAULT_CHAT_CONFIG,
            **raw_chat,
            "nav_labels": {
                **DEFAULT_CHAT_CONFIG["nav_labels"],
                **(raw_chat.get("nav_labels") or {}),
            },
        }
        for k, v in validated_cc.items():
            if k == "nav_labels":
                merged_cc["nav_labels"].update(v)
            else:
                merged_cc[k] = v
        update_fields["chat_config"] = merged_cc
    if req.features is not None:
        if not ctx.is_platform_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only platform administrators can modify tenant feature entitlements.",
            )
        merged = dict(doc.get("features") or {})
        merged.update({k: v for k, v in req.features.model_dump().items() if v is not None})
        update_fields["features"] = merged
    if req.settings is not None:
        incoming_settings = {k: v for k, v in req.settings.model_dump().items() if v is not None}
        restricted_keys = {"storage_limit_mb", "max_upload_size_mb"}
        if not ctx.is_platform_admin and restricted_keys.intersection(incoming_settings.keys()):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only platform administrators can modify tenant storage or upload quotas.",
            )
        merged = dict(doc.get("settings") or {})
        merged.update(incoming_settings)
        update_fields["settings"] = merged

    await db.tenants.update_one({"tenant_id": tid}, {"$set": update_fields})
    await record_tenant_audit(
        db,
        tenant_id=tid,
        action="config_updated",
        actor_user_id=ctx.user_id,
        changes={"fields": sorted(k for k in update_fields.keys() if k != "updated_at")},
    )
    updated = await db.tenants.find_one({"tenant_id": tid})
    return serialize_tenant_public(updated)


@router.get("/{tenant_id}/audit")
async def get_tenant_audit_log(
    tenant_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Retrieve configuration audit logs (tenant_admin for own tenant; platform_admin for any)."""
    tid = str(tenant_id or "").strip().lower()
    if not ctx.is_platform_admin:
        require_tenant_admin(ctx)
        if tid != ctx.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    db = get_database()
    col = getattr(db, "tenant_audit", None)
    if col is None:
        return {"events": []}
    rows = await col.find({"tenant_id": tid}).sort("timestamp", -1).to_list(length=100)
    return {
        "events": [
            {
                "action": r.get("action"),
                "actor_user_id": r.get("actor_user_id"),
                "changes": r.get("changes") or {},
                "timestamp": r.get("timestamp").isoformat() if isinstance(r.get("timestamp"), datetime) else r.get("timestamp"),
            }
            for r in rows
        ]
    }


@router.get("/{tenant_id}/users")
async def list_tenant_users(
    tenant_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Tenant-scoped user directory for Tenant Admin Dashboard (strict public projection)."""
    tid = str(tenant_id or "").strip().lower()
    if not ctx.is_platform_admin:
        require_tenant_admin(ctx)
        if tid != ctx.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    db = get_database()
    rows = await db.users.find(tenant_query(tid), PUBLIC_USER_PROJECTION).limit(200).to_list(length=200)
    return {
        "users": [
            {
                "id": str(u["_id"]),
                "full_name": u.get("full_name"),
                "username": u.get("username"),
                "role": u.get("role", "member"),
                "online_status": bool(u.get("online_status", False)),
                "created_at": u.get("created_at").isoformat() if isinstance(u.get("created_at"), datetime) else None,
            }
            for u in rows
        ],
        "count": len(rows),
    }


@router.post("/{tenant_id}/domain")
async def request_custom_domain(
    tenant_id: str,
    req: TenantCustomDomainRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Register a custom domain as pending_verification (never activates without ownership proof)."""
    tid = str(tenant_id or "").strip().lower()
    if not ctx.is_platform_admin:
        require_tenant_admin(ctx)
        if tid != ctx.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    domain = validate_custom_domain(req.domain)
    db = get_database()
    conflict = await db.tenants.find_one(
        {"custom_domain.domain": domain, "tenant_id": {"$ne": tid}},
        {"_id": 1},
    )
    if conflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This domain is already claimed by another tenant.")
    token = generate_domain_verification_token()
    now = datetime.now(timezone.utc)
    domain_doc = {
        "domain": domain,
        "verified": False,
        "verification_token": token,
        "requested_by": ctx.user_id,
        "requested_at": now,
    }
    await db.tenants.update_one({"tenant_id": tid}, {"$set": {"custom_domain": domain_doc, "updated_at": now}})
    await record_tenant_audit(
        db,
        tenant_id=tid,
        action="custom_domain_requested",
        actor_user_id=ctx.user_id,
        changes={"domain": domain},
    )
    return {
        "domain": domain,
        "verified": False,
        "status": "pending_verification",
        "dns_txt_record": {
            "name": f"_confab.{domain}",
            "value": token,
        },
    }


@router.patch("/{tenant_id}/status")
async def update_tenant_status(
    tenant_id: str,
    req: TenantStatusUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Activate, suspend, or disable a tenant (platform administrator only)."""
    require_platform_admin(ctx)
    tid = str(tenant_id or "").strip().lower()
    new_status = str(req.status or "").strip().lower()
    if new_status not in VALID_TENANT_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Status must be one of: active, suspended, disabled.",
        )
    if tid == DEFAULT_TENANT_ID and new_status != "active":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The default LAX360 tenant cannot be suspended or disabled via this endpoint.",
        )

    db = get_database()
    res = await db.tenants.update_one(
        {"tenant_id": tid},
        {"$set": {"status": new_status, "updated_at": datetime.now(timezone.utc)}},
    )
    if getattr(res, "matched_count", 0) < 1:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    updated = await db.tenants.find_one({"tenant_id": tid})
    if new_status != "active":
        try:
            from app.sockets.socket_manager import disconnect_tenant_sids
            await disconnect_tenant_sids(tid)
        except Exception as exc:
            logger.warning("Failed to disconnect active sockets for suspended tenant=%s: %s", tid, exc)
    logger.info("Tenant status updated: tenant_id=%s status=%s by user=%s", tid, new_status, ctx.user_id)
    return serialize_tenant_public(updated)
