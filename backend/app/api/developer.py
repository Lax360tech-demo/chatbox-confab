"""Phase 2 Developer Portal Management API (API Keys, Audit, Usage, Webhooks).

Authenticated strictly via end-user JWT (`get_current_tenant_context_dep`).
Requires `tenant_admin` or `platform_admin` role. Every query/mutation is scoped
to `ctx.tenant_id`; one tenant can NEVER read, rotate, or revoke another tenant's keys.
"""
from datetime import datetime, timedelta, timezone
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.api_keys import (
    DEFAULT_RATE_LIMIT_PER_MIN,
    SCOPE_DESCRIPTIONS,
    VALID_ENVIRONMENTS,
    generate_api_key,
    record_api_key_audit,
    serialize_api_key,
    validate_scopes,
)
from app.core.api_usage import get_api_usage_stats
from app.core.security import get_current_tenant_context_dep
from app.core.tenant import TenantContext, require_api_key_manager, require_tenant_admin
from app.core.webhooks import (
    SUPPORTED_WEBHOOK_EVENTS,
    encrypt_webhook_secret,
    generate_webhook_secret,
    serialize_webhook,
    validate_webhook_events,
    validate_webhook_url,
)
from app.database.mongodb import get_database
from app.schemas.developer import ApiKeyCreateRequest, WebhookCreateRequest

logger = logging.getLogger("lax360.developer")
router = APIRouter(prefix="/developer", tags=["Developer Platform"])


@router.get("/scopes")
async def list_supported_scopes(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """List all supported API key scopes and descriptions."""
    require_api_key_manager(ctx)
    return {
        "scopes": [
            {"scope": scope, "description": desc}
            for scope, desc in sorted(SCOPE_DESCRIPTIONS.items())
        ]
    }


@router.post("/keys", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    req: ApiKeyCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Create a new tenant API key. The plaintext `secret` is returned ONLY in this response."""
    require_api_key_manager(ctx)
    env = str(req.environment or "development").strip().lower()
    if env not in VALID_ENVIRONMENTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Environment must be 'development' or 'production'.",
        )
    scopes = validate_scopes(req.scopes)
    raw_secret, key_hash, key_prefix = generate_api_key(env)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=req.expires_in_days) if req.expires_in_days else None
    key_id = f"key_{uuid.uuid4().hex}"

    doc = {
        "key_id": key_id,
        "tenant_id": ctx.tenant_id,
        "name": req.name.strip(),
        "description": (req.description or "").strip(),
        "environment": env,
        "key_prefix": key_prefix,
        "key_hash": key_hash,
        "scopes": scopes,
        "status": "active",
        "rate_limit_per_minute": int(req.rate_limit_per_minute or DEFAULT_RATE_LIMIT_PER_MIN),
        "expires_at": expires_at,
        "last_used_at": None,
        "created_by": ctx.user_id,
        "created_at": now,
        "revoked_by": None,
        "revoked_at": None,
        "rotated_from_key_id": None,
        "replaced_by_key_id": None,
    }
    db = get_database()
    await db.api_keys.insert_one(doc)
    await record_api_key_audit(
        db,
        tenant_id=ctx.tenant_id,
        key_id=key_id,
        action="created",
        actor_user_id=ctx.user_id,
        metadata={"environment": env, "scopes": scopes},
    )
    payload = serialize_api_key(doc)
    payload["secret"] = raw_secret
    return payload


@router.get("/keys")
async def list_api_keys(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """List API key metadata for the caller's tenant (secrets and hashes are never returned)."""
    require_api_key_manager(ctx)
    db = get_database()
    rows = await db.api_keys.find({"tenant_id": ctx.tenant_id}).sort("created_at", -1).to_list(length=200)
    return {"keys": [serialize_api_key(r) for r in rows]}


@router.get("/keys/{key_id}")
async def get_api_key(
    key_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Retrieve metadata for one API key owned by the caller's tenant."""
    require_api_key_manager(ctx)
    db = get_database()
    doc = await db.api_keys.find_one({"key_id": key_id, "tenant_id": ctx.tenant_id})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
    return serialize_api_key(doc)


@router.post("/keys/{key_id}/rotate")
async def rotate_api_key(
    key_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Atomically revoke an active key and issue a replacement with the same configuration."""
    require_api_key_manager(ctx)
    db = get_database()
    now = datetime.now(timezone.utc)
    new_key_id = f"key_{uuid.uuid4().hex}"

    # Atomic conditional revocation prevents concurrent rotation races.
    # Also ensure expired keys are rejected BEFORE mutating status.
    old_doc = await db.api_keys.find_one_and_update(
        {
            "key_id": key_id,
            "tenant_id": ctx.tenant_id,
            "status": "active",
            "$or": [
                {"expires_at": None},
                {"expires_at": {"$exists": False}},
                {"expires_at": {"$gt": now}},
            ],
        },
        {
            "$set": {
                "status": "revoked",
                "revoked_by": ctx.user_id,
                "revoked_at": now,
                "replaced_by_key_id": new_key_id,
            }
        },
    )
    if not old_doc:
        exists = await db.api_keys.find_one({"key_id": key_id, "tenant_id": ctx.tenant_id})
        if not exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
        old_exp = exists.get("expires_at")
        if isinstance(old_exp, datetime):
            if old_exp.tzinfo is None:
                old_exp = old_exp.replace(tzinfo=timezone.utc)
            if now >= old_exp:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Expired API keys cannot be rotated. Create a new key instead.",
                )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="API key is already revoked.")

    env = str(old_doc.get("environment") or "development")
    raw_secret, key_hash, key_prefix = generate_api_key(env)
    old_exp = old_doc.get("expires_at")
    if isinstance(old_exp, datetime):
        if old_exp.tzinfo is None:
            old_exp = old_exp.replace(tzinfo=timezone.utc)
        remaining = max(timedelta(days=1), old_exp - now)
        new_exp = now + min(remaining, timedelta(days=365))
    else:
        new_exp = now + timedelta(days=90)

    new_doc = {
        "key_id": new_key_id,
        "tenant_id": ctx.tenant_id,
        "name": old_doc.get("name"),
        "description": old_doc.get("description") or "",
        "environment": env,
        "key_prefix": key_prefix,
        "key_hash": key_hash,
        "scopes": list(old_doc.get("scopes") or []),
        "status": "active",
        "rate_limit_per_minute": int(old_doc.get("rate_limit_per_minute") or DEFAULT_RATE_LIMIT_PER_MIN),
        "expires_at": new_exp,
        "last_used_at": None,
        "created_by": ctx.user_id,
        "created_at": now,
        "revoked_by": None,
        "revoked_at": None,
        "rotated_from_key_id": key_id,
        "replaced_by_key_id": None,
    }
    await db.api_keys.insert_one(new_doc)
    await record_api_key_audit(
        db,
        tenant_id=ctx.tenant_id,
        key_id=key_id,
        action="rotated",
        actor_user_id=ctx.user_id,
        metadata={"replaced_by_key_id": new_key_id},
    )
    await record_api_key_audit(
        db,
        tenant_id=ctx.tenant_id,
        key_id=new_key_id,
        action="created",
        actor_user_id=ctx.user_id,
        metadata={"rotated_from_key_id": key_id, "environment": env, "scopes": new_doc["scopes"]},
    )
    payload = serialize_api_key(new_doc)
    payload["secret"] = raw_secret
    return payload


@router.delete("/keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Revoke an API key immediately so it can no longer authenticate."""
    require_api_key_manager(ctx)
    db = get_database()
    now = datetime.now(timezone.utc)
    updated = await db.api_keys.find_one_and_update(
        {"key_id": key_id, "tenant_id": ctx.tenant_id, "status": "active"},
        {"$set": {"status": "revoked", "revoked_by": ctx.user_id, "revoked_at": now}},
    )
    if not updated:
        exists = await db.api_keys.find_one({"key_id": key_id, "tenant_id": ctx.tenant_id})
        if not exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
        return {"success": True, "key_id": key_id, "status": "revoked", "already_revoked": True}

    await record_api_key_audit(
        db,
        tenant_id=ctx.tenant_id,
        key_id=key_id,
        action="revoked",
        actor_user_id=ctx.user_id,
    )
    return {"success": True, "key_id": key_id, "status": "revoked"}


@router.get("/keys/{key_id}/audit")
async def get_api_key_audit(
    key_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Retrieve lifecycle audit events for an API key belonging to the caller's tenant."""
    require_tenant_admin(ctx)
    db = get_database()
    key_doc = await db.api_keys.find_one({"key_id": key_id, "tenant_id": ctx.tenant_id}, {"_id": 1})
    if not key_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
    col = getattr(db, "api_key_audit", None)
    if col is None:
        return {"events": []}
    rows = await col.find({"key_id": key_id, "tenant_id": ctx.tenant_id}).sort("timestamp", -1).to_list(length=100)
    return {
        "events": [
            {
                "key_id": r.get("key_id"),
                "action": r.get("action"),
                "actor_user_id": r.get("actor_user_id"),
                "metadata": r.get("metadata") or {},
                "timestamp": r.get("timestamp").isoformat() if isinstance(r.get("timestamp"), datetime) else r.get("timestamp"),
            }
            for r in rows
        ]
    }


@router.get("/usage")
async def get_developer_usage(
    hours: int = Query(24, ge=1, le=720),
    key_id: Optional[str] = Query(None),
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Return aggregated API usage statistics for the caller's tenant."""
    require_tenant_admin(ctx)
    db = get_database()
    return await get_api_usage_stats(db, ctx.tenant_id, hours=hours, key_id=key_id)


@router.post("/webhooks", status_code=status.HTTP_201_CREATED)
async def create_webhook(
    req: WebhookCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Register a tenant webhook endpoint. Returns signing secret ONLY once."""
    require_tenant_admin(ctx)
    url = validate_webhook_url(req.url)
    events = validate_webhook_events(req.events)
    raw_secret, secret_prefix = generate_webhook_secret()
    secret_ciphertext = encrypt_webhook_secret(raw_secret)
    webhook_id = f"wh_{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    doc = {
        "webhook_id": webhook_id,
        "tenant_id": ctx.tenant_id,
        "url": url,
        "events": events,
        "description": (req.description or "").strip(),
        "secret_prefix": secret_prefix,
        "secret_ciphertext": secret_ciphertext,
        "status": "active",
        "created_by": ctx.user_id,
        "created_at": now,
    }
    db = get_database()
    await db.webhooks.insert_one(doc)
    payload = serialize_webhook(doc)
    payload["signing_secret"] = raw_secret
    return payload


@router.get("/webhooks")
async def list_webhooks(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_tenant_admin(ctx)
    db = get_database()
    rows = await db.webhooks.find({"tenant_id": ctx.tenant_id}).sort("created_at", -1).to_list(length=100)
    return {
        "supported_events": sorted(SUPPORTED_WEBHOOK_EVENTS),
        "webhooks": [serialize_webhook(r) for r in rows],
    }


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_tenant_admin(ctx)
    db = get_database()
    res = await db.webhooks.delete_one({"webhook_id": webhook_id, "tenant_id": ctx.tenant_id})
    if getattr(res, "deleted_count", 0) < 1:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found.")
    return {"success": True, "webhook_id": webhook_id}


@router.get("/webhooks/{webhook_id}/deliveries")
async def list_webhook_deliveries(
    webhook_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_tenant_admin(ctx)
    db = get_database()
    wh = await db.webhooks.find_one({"webhook_id": webhook_id, "tenant_id": ctx.tenant_id}, {"_id": 1})
    if not wh:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found.")
    col = getattr(db, "webhook_deliveries", None)
    if col is None:
        return {"deliveries": []}
    rows = await col.find({"webhook_id": webhook_id, "tenant_id": ctx.tenant_id}).sort("created_at", -1).to_list(length=100)
    return {
        "deliveries": [
            {
                "webhook_id": r.get("webhook_id"),
                "event_type": r.get("event_type"),
                "status": r.get("status"),
                "attempt_count": r.get("attempt_count", 1),
                "response_status": r.get("response_status"),
                "error": r.get("error"),
                "created_at": r.get("created_at").isoformat() if isinstance(r.get("created_at"), datetime) else r.get("created_at"),
            }
            for r in rows
        ]
    }
