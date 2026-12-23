"""Phase 2 API Key Lifecycle, Secure Hashing, Authentication & Scope Enforcement.

API credentials (`X-Confab-API-Key`) are strictly separate from end-user JWTs:
- Only SHA-256 hashes (`key_hash`) are stored in MongoDB (`db.api_keys`).
- Plaintext secrets are generated with 256-bit CSPRNG entropy and returned ONCE
  at creation/rotation time.
- API keys can NEVER substitute for end-user JWT authentication (`get_current_user_id`).
- Tenant identity is derived strictly from the authenticated API key record in DB.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from app.core.rate_limit import enforce_rate_limit
from app.core.tenant import require_active_tenant
from app.database.mongodb import get_database

logger = logging.getLogger("lax360.api_keys")

API_KEY_HEADER_NAME = "X-Confab-API-Key"
api_key_header_scheme = APIKeyHeader(
    name=API_KEY_HEADER_NAME,
    auto_error=False,
    description="Confab tenant server-side API key (e.g. cfb_live_... or cfb_test_...). Never expose in browsers.",
)

VALID_ENVIRONMENTS: FrozenSet[str] = frozenset({"development", "production"})

SCOPE_DESCRIPTIONS: Dict[str, str] = {
    "users:read": "Read and search users within the authenticated tenant.",
    "users:write": "Provision and update permitted user profiles within the tenant.",
    "conversations:read": "List and retrieve conversations within the tenant.",
    "conversations:write": "Create private conversations between tenant users.",
    "messages:read": "Read paginated message history in tenant conversations.",
    "messages:write": "Send messages in tenant conversations on behalf of verified members.",
    "contacts:read": "List contacts for tenant users.",
    "contacts:write": "Add and remove contacts for tenant users.",
    "webhooks:read": "List supported webhook events and delivery metadata.",
    "webhooks:write": "Manage webhook endpoints for the tenant.",
    "realtime:token": "Issue short-lived end-user Socket.IO authentication tokens.",
    "usage:read": "Read API usage statistics for the authenticated tenant.",
}
VALID_API_SCOPES: FrozenSet[str] = frozenset(SCOPE_DESCRIPTIONS.keys())

DEFAULT_RATE_LIMIT_PER_MIN = 120
DEFAULT_TENANT_RATE_LIMIT_PER_MIN = 600


@dataclass(frozen=True)
class ApiKeyContext:
    key_id: str
    tenant_id: str
    environment: str
    scopes: FrozenSet[str]
    rate_limit_per_minute: int
    key_prefix: str
    name: str

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def hash_api_key(raw_key: str) -> str:
    """Return SHA-256 hex digest of an API key secret."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key(environment: str = "development") -> Tuple[str, str, str]:
    """Generate a CSPRNG API key and return (raw_secret, key_hash, key_prefix)."""
    env = str(environment or "development").strip().lower()
    if env not in VALID_ENVIRONMENTS:
        raise ValueError(f"Invalid API key environment: {env}")
    prefix_tag = "cfb_live_" if env == "production" else "cfb_test_"
    raw_secret = f"{prefix_tag}{secrets.token_urlsafe(32)}"
    key_hash = hash_api_key(raw_secret)
    key_prefix = raw_secret[:17]
    return raw_secret, key_hash, key_prefix


def validate_scopes(scopes: List[str]) -> List[str]:
    """Validate and deduplicate requested API key scopes."""
    if not isinstance(scopes, list) or not scopes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one valid API scope is required.",
        )
    cleaned: List[str] = []
    seen = set()
    invalid = []
    for s in scopes:
        norm = str(s or "").strip().lower()
        if norm not in VALID_API_SCOPES:
            invalid.append(norm or "(empty)")
        elif norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid API scope(s): {', '.join(invalid)}",
        )
    return cleaned


def serialize_api_key(doc: dict) -> Dict[str, Any]:
    """Serialize an API key metadata record. NEVER exposes key_hash or raw secret."""
    def _iso(val):
        if isinstance(val, datetime):
            return val.isoformat()
        return val

    return {
        "key_id": doc.get("key_id"),
        "tenant_id": doc.get("tenant_id"),
        "name": doc.get("name"),
        "description": doc.get("description") or "",
        "environment": doc.get("environment"),
        "key_prefix": doc.get("key_prefix"),
        "scopes": list(doc.get("scopes") or []),
        "status": doc.get("status"),
        "rate_limit_per_minute": int(doc.get("rate_limit_per_minute") or DEFAULT_RATE_LIMIT_PER_MIN),
        "expires_at": _iso(doc.get("expires_at")),
        "last_used_at": _iso(doc.get("last_used_at")),
        "created_by": doc.get("created_by"),
        "created_at": _iso(doc.get("created_at")),
        "revoked_by": doc.get("revoked_by"),
        "revoked_at": _iso(doc.get("revoked_at")),
        "rotated_from_key_id": doc.get("rotated_from_key_id"),
        "replaced_by_key_id": doc.get("replaced_by_key_id"),
    }


async def record_api_key_audit(
    db,
    *,
    tenant_id: str,
    key_id: str,
    action: str,
    actor_user_id: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Write an immutable audit entry for API key lifecycle events (never logs secrets)."""
    col = getattr(db, "api_key_audit", None)
    if col is None:
        return
    try:
        await col.insert_one({
            "tenant_id": str(tenant_id),
            "key_id": str(key_id),
            "action": str(action),
            "actor_user_id": str(actor_user_id),
            "metadata": dict(metadata or {}),
            "timestamp": datetime.now(timezone.utc),
        })
    except Exception as exc:
        logger.warning("Failed to persist api_key_audit action=%s key_id=%s: %s", action, key_id, exc)


async def authenticate_api_key(
    api_key: Optional[str] = Security(api_key_header_scheme),
    request: Request = None,
) -> ApiKeyContext:
    """Authenticate an inbound /api/v1 request using X-Confab-API-Key (fail closed)."""
    auth_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing API key.",
        headers={"WWW-Authenticate": "ApiKey"},
    )
    if not api_key or not isinstance(api_key, str):
        raise auth_exc
    cleaned = api_key.strip()
    if not cleaned.startswith(("cfb_live_", "cfb_test_")) or len(cleaned) < 24:
        raise auth_exc

    db = get_database()
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable.",
        )

    presented_hash = hash_api_key(cleaned)
    key_doc = await db.api_keys.find_one({"key_hash": presented_hash})
    if not isinstance(key_doc, dict):
        raise auth_exc

    if key_doc.get("status") != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key has been revoked.",
        )

    now = datetime.now(timezone.utc)
    expires_at = key_doc.get("expires_at")
    if isinstance(expires_at, datetime):
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if now >= expires_at:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key has expired.",
            )

    tenant_id = str(key_doc.get("tenant_id") or "").strip().lower()
    if not tenant_id:
        raise auth_exc

    # Enforce active tenant status (suspended/disabled rejected with 403).
    await require_active_tenant(db, tenant_id)

    key_limit = max(1, int(key_doc.get("rate_limit_per_minute") or DEFAULT_RATE_LIMIT_PER_MIN))
    key_id = str(key_doc.get("key_id") or "")

    # Process-local sliding-window rate limits per key and per tenant.
    # (For multi-worker/replica production deployments, back rate_limiter with Redis.)
    enforce_rate_limit("api_v1:key", key_id, limit=key_limit, window_seconds=60)
    enforce_rate_limit("api_v1:tenant", tenant_id, limit=DEFAULT_TENANT_RATE_LIMIT_PER_MIN, window_seconds=60)

    # Best-effort last_used_at timestamp update (never fails the request).
    try:
        await db.api_keys.update_one(
            {"key_id": key_id, "tenant_id": tenant_id},
            {"$set": {"last_used_at": now}},
        )
    except Exception:
        pass

    scopes = frozenset(str(s).strip().lower() for s in (key_doc.get("scopes") or []) if s)
    return ApiKeyContext(
        key_id=key_id,
        tenant_id=tenant_id,
        environment=str(key_doc.get("environment") or "development"),
        scopes=scopes,
        rate_limit_per_minute=key_limit,
        key_prefix=str(key_doc.get("key_prefix") or ""),
        name=str(key_doc.get("name") or ""),
    )


def require_api_scope(required_scope: str) -> Callable:
    """FastAPI dependency enforcing an exact API key scope."""
    async def _checker(ctx: ApiKeyContext = Depends(authenticate_api_key)) -> ApiKeyContext:
        if not ctx.has_scope(required_scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"API key is missing required scope: {required_scope}",
            )
        return ctx

    return _checker
