from datetime import datetime, timedelta, timezone
import hashlib
import logging
from typing import Optional, Any
import uuid
from bson import ObjectId
import jwt
import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OAuth2PasswordBearer
from app.core.config import settings
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    TenantContext,
    get_current_tenant_context,
    get_user_role,
    is_token_tenant_valid,
    normalize_doc_tenant_id,
    require_active_tenant,
)
from app.database.mongodb import get_database

logger = logging.getLogger("lax360.security")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login", auto_error=False)
bearer_scheme = HTTPBearer(
    auto_error=False,
    bearerFormat="JWT",
    description="JWT access token (paste the access_token without the 'Bearer ' prefix).",
)


def hash_password(password: str) -> str:
    pwd_bytes = password.encode("utf-8")
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(pwd_bytes, salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False


def hash_token(token: str) -> str:
    """Return a SHA-256 hex digest so plaintext refresh tokens are never persisted."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_user_token_version(user_doc: Optional[dict]) -> int:
    """Return the user's numeric token_version (defaults to 0 for legacy user docs)."""
    if not isinstance(user_doc, dict):
        return 0
    raw = user_doc.get("token_version", 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return 0
    return raw


def is_token_version_valid(payload: Optional[dict], user_doc: Optional[dict]) -> bool:
    """Verify JWT `tv` claim matches user's current `token_version`.

    Legacy tokens without `tv` are treated as version 0 so existing sessions keep working
    until the user explicitly logs out or resets their password (which increments `token_version`).
    """
    if not isinstance(payload, dict) or not isinstance(user_doc, dict):
        return False
    expected_tv = get_user_token_version(user_doc)
    raw_tv = payload.get("tv", 0)
    if isinstance(raw_tv, bool) or not isinstance(raw_tv, int) or raw_tv < 0:
        return False
    return raw_tv == expected_tv


def create_access_token(
    subject: str | Any,
    expires_delta: Optional[timedelta] = None,
    *,
    token_version: int = 0,
    tenant_id: str = DEFAULT_TENANT_ID,
    role: str = "member",
) -> str:
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode = {
        "exp": expire,
        "iat": now,
        "jti": uuid.uuid4().hex,
        "sub": str(subject),
        "type": "access",
        "tv": max(0, int(token_version)),
        "tid": str(tenant_id or DEFAULT_TENANT_ID).strip().lower(),
        "role": str(role or "member").strip().lower(),
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_socket_token(
    subject: str | Any,
    *,
    ttl_seconds: int = 300,
    token_version: int = 0,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> str:
    """Mint a short-lived Socket.IO-only JWT (`type: 'socket'`) that CANNOT authenticate REST routes."""
    now = datetime.now(timezone.utc)
    clamped_ttl = max(60, min(int(ttl_seconds), 900))
    expire = now + timedelta(seconds=clamped_ttl)
    to_encode = {
        "exp": expire,
        "iat": now,
        "jti": uuid.uuid4().hex,
        "sub": str(subject),
        "type": "socket",
        "tv": max(0, int(token_version)),
        "tid": str(tenant_id or DEFAULT_TENANT_ID).strip().lower(),
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(
    subject: str | Any,
    *,
    family_id: Optional[str] = None,
    token_version: int = 0,
    tenant_id: str = DEFAULT_TENANT_ID,
    expires_delta: Optional[timedelta] = None,
) -> str:
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode = {
        "exp": expire,
        "iat": now,
        "jti": uuid.uuid4().hex,
        "fid": family_id or uuid.uuid4().hex,
        "sub": str(subject),
        "type": "refresh",
        "tv": max(0, int(token_version)),
        "tid": str(tenant_id or DEFAULT_TENANT_ID).strip().lower(),
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    if not token or not isinstance(token, str):
        return None
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        if not isinstance(payload, dict):
            return None
        return payload
    except jwt.PyJWTError:
        return None


async def get_current_tenant_context_dep(
    token: Optional[str] = Depends(oauth2_scheme),
    bearer_creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> TenantContext:
    """FastAPI dependency returning validated authenticated TenantContext."""
    if not token and isinstance(bearer_creds, HTTPAuthorizationCredentials):
        token = bearer_creds.credentials
    return await get_current_tenant_context(token=token)


async def get_current_user_id(
    token: Optional[str] = Depends(oauth2_scheme),
    bearer_creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    if not token and isinstance(bearer_creds, HTTPAuthorizationCredentials):
        token = bearer_creds.credentials
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_exception
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        raise credentials_exception
    user_id: Optional[str] = payload.get("sub")
    if not user_id:
        raise credentials_exception

    # Fail closed if DB is unavailable, user no longer exists, token_version or tenant mismatches.
    try:
        db = get_database()
        if db is None:
            raise credentials_exception
        query = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
        user_doc = await db.users.find_one(query, {"_id": 1, "token_version": 1, "tenant_id": 1, "role": 1})
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Access token revocation lookup failed for user=%s: %s", user_id, exc)
        raise credentials_exception

    if not user_doc or not is_token_version_valid(payload, user_doc):
        raise credentials_exception
    if not is_token_tenant_valid(payload, user_doc):
        raise credentials_exception

    # If a tenants collection is present, enforce active tenant status (suspended/disabled rejected).
    tenants_col = getattr(db, "tenants", None)
    if tenants_col is not None:
        tid = normalize_doc_tenant_id(user_doc)
        await require_active_tenant(db, tid)
    return str(user_id)
