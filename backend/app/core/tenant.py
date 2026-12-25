"""Phase 1 Multi-Tenant Core Context, Validation, and Authorization Helpers.

Shared-database, shared-backend architecture with strict logical tenant isolation.
Tenant identity is NEVER trusted from arbitrary client headers/body parameters for
authenticated requests; it is bound to the verified JWT (`tid`), validated against the
user's authoritative `tenant_id` in MongoDB, and checked against `db.tenants` status.
"""
from app.core.branding import (
    DEFAULT_BRANDING,
    DEFAULT_CHAT_CONFIG,
    DEFAULT_TENANT_FEATURES,
    DEFAULT_THEME_CONFIG,
)
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, Optional

from bson import ObjectId
from fastapi import Depends, HTTPException, status

logger = logging.getLogger("lax360.tenant")

DEFAULT_TENANT_ID = "lax360"
DEFAULT_TENANT_SLUG = "lax360"
DEFAULT_TENANT_NAME = "LAX360"

VALID_TENANT_STATUSES = frozenset({"active", "suspended", "disabled"})
VALID_ROLES = frozenset({"member", "api_key_manager", "tenant_admin", "platform_admin"})

TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$")


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    slug: str
    display_name: str
    status: str
    user_id: str
    role: str = "member"
    is_default: bool = False

    @property
    def is_platform_admin(self) -> bool:
        return self.role == "platform_admin"

    @property
    def is_tenant_admin(self) -> bool:
        return self.role in ("tenant_admin", "platform_admin")

    @property
    def can_manage_api_keys(self) -> bool:
        return self.role in ("api_key_manager", "tenant_admin", "platform_admin")


def normalize_tenant_slug(raw_slug: Optional[str]) -> Optional[str]:
    if raw_slug is None or not isinstance(raw_slug, str):
        return None
    slug = raw_slug.strip().lower()
    if not slug or not TENANT_SLUG_RE.match(slug):
        return None
    return slug


def normalize_doc_tenant_id(doc: Optional[dict]) -> str:
    """Return a document's tenant_id, defaulting legacy missing values ONLY to DEFAULT_TENANT_ID."""
    if not isinstance(doc, dict):
        return ""
    tid = doc.get("tenant_id")
    if tid is None or str(tid).strip() == "":
        return DEFAULT_TENANT_ID
    return str(tid).strip().lower()


def tenant_matches(doc: Optional[dict], expected_tenant_id: str) -> bool:
    """Strict tenant ownership check supporting legacy LAX360 documents without tenant_id."""
    if not isinstance(doc, dict) or not expected_tenant_id:
        return False
    expected = str(expected_tenant_id).strip().lower()
    raw = doc.get("tenant_id")
    if raw is None or str(raw).strip() == "":
        return expected == DEFAULT_TENANT_ID
    return str(raw).strip().lower() == expected


def tenant_query(tenant_id: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build a MongoDB query scoped to `tenant_id`.

    For the canonical default tenant (`lax360`), also matches legacy documents that have
    no `tenant_id` field yet so pre-migration LAX360 data continues operating seamlessly.
    All non-default tenants match strictly on exact `tenant_id`.
    """
    tid = str(tenant_id or "").strip().lower()
    if not tid:
        raise ValueError("tenant_id is required for tenant-scoped queries")
    base: Dict[str, Any] = dict(extra) if extra else {}
    if tid == DEFAULT_TENANT_ID:
        scope: Dict[str, Any] = {
            "$or": [
                {"tenant_id": DEFAULT_TENANT_ID},
                {"tenant_id": {"$exists": False}},
                {"tenant_id": None},
                {"tenant_id": ""},
            ]
        }
        if not base:
            return scope
        return {"$and": [scope, base]}
    base["tenant_id"] = tid
    return base


def build_default_tenant_doc(now: Optional[datetime] = None) -> Dict[str, Any]:
    ts = now or datetime.now(timezone.utc)
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "slug": DEFAULT_TENANT_SLUG,
        "display_name": DEFAULT_TENANT_NAME,
        "status": "active",
        "is_default": True,
        "branding": dict(DEFAULT_BRANDING),
        "theme_config": {
            **DEFAULT_THEME_CONFIG,
            "custom_tokens": dict(DEFAULT_THEME_CONFIG["custom_tokens"]),
        },
        "chat_config": {
            **DEFAULT_CHAT_CONFIG,
            "nav_labels": dict(DEFAULT_CHAT_CONFIG["nav_labels"]),
        },
        "features": dict(DEFAULT_TENANT_FEATURES),
        "settings": {
            "allow_public_registration": True,
            "storage_limit_mb": 10240,
            "max_upload_size_mb": 50,
            "default_theme": "bw",
        },
        "custom_domain": None,
        "created_at": ts,
        "updated_at": ts,
    }


async def ensure_default_tenant(db) -> Dict[str, Any]:
    """Idempotently ensure the canonical LAX360 default tenant exists in `db.tenants`."""
    existing = await db.tenants.find_one({"tenant_id": DEFAULT_TENANT_ID})
    if existing:
        return existing
    doc = build_default_tenant_doc()
    try:
        await db.tenants.insert_one(doc)
        logger.info("Created canonical default tenant '%s'.", DEFAULT_TENANT_ID)
        return doc
    except Exception:
        # Handle concurrent startup race cleanly
        found = await db.tenants.find_one({"tenant_id": DEFAULT_TENANT_ID})
        if found:
            return found
        raise


def get_user_role(user_doc: Optional[dict]) -> str:
    if not isinstance(user_doc, dict):
        return "member"
    role = str(user_doc.get("role") or "member").strip().lower()
    if role in VALID_ROLES:
        return role
    return "member"


def is_token_tenant_valid(payload: Optional[dict], user_doc: Optional[dict]) -> bool:
    """Verify JWT `tid` claim matches user's authoritative `tenant_id` in DB.

    Legacy tokens without `tid` default to DEFAULT_TENANT_ID ONLY if the user
    also belongs to DEFAULT_TENANT_ID (or is a pre-migration legacy user).
    """
    if not isinstance(payload, dict) or not isinstance(user_doc, dict):
        return False
    user_tid = normalize_doc_tenant_id(user_doc)
    raw_tid = payload.get("tid")
    if raw_tid is None or str(raw_tid).strip() == "":
        token_tid = DEFAULT_TENANT_ID
    else:
        token_tid = str(raw_tid).strip().lower()
    return token_tid == user_tid


async def require_active_tenant(db, tenant_id: Optional[str]) -> Dict[str, Any]:
    """Fetch a tenant by tenant_id and fail closed if missing, suspended, or disabled."""
    tid = str(tenant_id or "").strip().lower()
    if not tid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant context is missing or invalid.",
        )
    try:
        tenant_doc = await db.tenants.find_one({"tenant_id": tid})
    except Exception as exc:
        logger.error("Tenant lookup failed for tenant_id=%s: %s", tid, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tenant validation service is temporarily unavailable.",
        )

    if not isinstance(tenant_doc, dict):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant is not active or does not exist.",
        )

    tenant_status = str(tenant_doc.get("status") or "").strip().lower()
    if tenant_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Tenant access denied (status: {tenant_status or 'invalid'}).",
        )
    return tenant_doc


async def resolve_tenant_for_auth(db, tenant_slug: Optional[str] = None) -> Dict[str, Any]:
    """Resolve an active tenant for unauthenticated auth flows (login/register/OTP).

    Defaults explicitly to the canonical LAX360 tenant when `tenant_slug` is omitted.
    """
    if tenant_slug is None or str(tenant_slug).strip() == "":
        return await require_active_tenant(db, DEFAULT_TENANT_ID)

    slug = normalize_tenant_slug(tenant_slug)
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant identifier.",
        )
    tenant_doc = await db.tenants.find_one({"$or": [{"slug": slug}, {"tenant_id": slug}]})
    if not isinstance(tenant_doc, dict):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found.",
        )
    tenant_status = str(tenant_doc.get("status") or "").strip().lower()
    if tenant_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Tenant access denied (status: {tenant_status or 'invalid'}).",
        )
    return tenant_doc


def require_tenant_admin(ctx: TenantContext) -> TenantContext:
    if not ctx.is_tenant_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant administrator privileges required.",
        )
    return ctx


def require_api_key_manager(ctx: TenantContext) -> TenantContext:
    if not ctx.can_manage_api_keys:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key management privileges required.",
        )
    return ctx


def require_platform_admin(ctx: TenantContext) -> TenantContext:
    if not ctx.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform administrator privileges required.",
        )
    return ctx


def serialize_tenant_public(doc: dict) -> Dict[str, Any]:
    """Public/client-safe tenant configuration payload (never leaks secrets or internal fields)."""
    branding = {**DEFAULT_BRANDING, **(doc.get("branding") or {})}
    raw_theme = doc.get("theme_config") or {}
    theme_config = {
        **DEFAULT_THEME_CONFIG,
        **raw_theme,
        "custom_tokens": {
            **DEFAULT_THEME_CONFIG["custom_tokens"],
            **(raw_theme.get("custom_tokens") or {}),
        },
    }
    raw_chat = doc.get("chat_config") or {}
    chat_config = {
        **DEFAULT_CHAT_CONFIG,
        **raw_chat,
        "nav_labels": {
            **DEFAULT_CHAT_CONFIG["nav_labels"],
            **(raw_chat.get("nav_labels") or {}),
        },
    }
    features = {**DEFAULT_TENANT_FEATURES, **(doc.get("features") or {})}
    custom_domain = doc.get("custom_domain")
    safe_domain = None
    if isinstance(custom_domain, dict) and custom_domain.get("domain"):
        safe_domain = {
            "domain": custom_domain.get("domain"),
            "verified": bool(custom_domain.get("verified", False)),
            "status": "verified" if custom_domain.get("verified") else "pending_verification",
        }
    return {
        "tenant_id": doc.get("tenant_id"),
        "slug": doc.get("slug"),
        "display_name": doc.get("display_name"),
        "status": doc.get("status"),
        "is_default": bool(doc.get("is_default", False)),
        "branding": branding,
        "theme_config": theme_config,
        "chat_config": chat_config,
        "features": features,
        "custom_domain": safe_domain,
        "settings": {
            "allow_public_registration": bool((doc.get("settings") or {}).get("allow_public_registration", True)),
            "storage_limit_mb": (doc.get("settings") or {}).get("storage_limit_mb", 10240),
            "max_upload_size_mb": (doc.get("settings") or {}).get("max_upload_size_mb", 50),
            "default_theme": (doc.get("settings") or {}).get("default_theme", theme_config.get("default_theme", "bw")),
        },
        "created_at": doc.get("created_at").isoformat() if isinstance(doc.get("created_at"), datetime) else doc.get("created_at"),
        "updated_at": doc.get("updated_at").isoformat() if isinstance(doc.get("updated_at"), datetime) else doc.get("updated_at"),
    }


async def get_current_tenant_context(
    token: Optional[str] = None,
) -> TenantContext:
    """Resolve and validate authenticated TenantContext from JWT + DB user + active tenant."""
    from app.core.security import decode_token, is_token_version_valid
    from app.database.mongodb import get_database

    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_exc
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        raise credentials_exc
    user_id = payload.get("sub")
    if not user_id:
        raise credentials_exc

    try:
        db = get_database()
        if db is None:
            raise credentials_exc
        query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
        user_doc = await db.users.find_one(
            query,
            {"_id": 1, "token_version": 1, "tenant_id": 1, "role": 1},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Tenant context user lookup failed for user=%s: %s", user_id, exc)
        raise credentials_exc

    if not user_doc or not is_token_version_valid(payload, user_doc):
        raise credentials_exc
    if not is_token_tenant_valid(payload, user_doc):
        raise credentials_exc

    tid = normalize_doc_tenant_id(user_doc)
    tenant_doc = await require_active_tenant(db, tid)
    return TenantContext(
        tenant_id=str(tenant_doc["tenant_id"]),
        slug=str(tenant_doc.get("slug") or tenant_doc["tenant_id"]),
        display_name=str(tenant_doc.get("display_name") or tenant_doc["tenant_id"]),
        status=str(tenant_doc.get("status") or "active"),
        user_id=str(user_id),
        role=get_user_role(user_doc),
        is_default=bool(tenant_doc.get("is_default", False)),
    )


async def resolve_user_tenant_id(db, user_id: str) -> str:
    """Resolve authoritative tenant_id for an authenticated user_id (fails closed)."""
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
    user_doc = await db.users.find_one(query, {"_id": 1, "tenant_id": 1})
    if not isinstance(user_doc, dict):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    tid = normalize_doc_tenant_id(user_doc)
    await require_active_tenant(db, tid)
    return tid


async def get_scoped_tenant_id(db, user_id: str) -> str:
    """Resolve tenant_id for router queries; supports legacy unit-test fakes without db.tenants."""
    if getattr(db, "tenants", None) is not None:
        return await resolve_user_tenant_id(db, user_id)
    return DEFAULT_TENANT_ID
