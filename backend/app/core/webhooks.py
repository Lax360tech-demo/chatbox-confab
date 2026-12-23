"""Phase 2 Extensible Webhook Foundation with HMAC-SHA256 Signing & Safe URL Validation."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import socket
import time
from typing import Any, Dict, FrozenSet, List, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, status

from app.core.config import settings

logger = logging.getLogger("lax360.webhooks")

SUPPORTED_WEBHOOK_EVENTS: FrozenSet[str] = frozenset({
    "message.created",
    "conversation.created",
    "user.created",
    "user.updated",
    "contact.created",
    "contact.deleted",
})


def generate_webhook_secret() -> tuple[str, str]:
    """Generate a signing secret and non-secret display prefix."""
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    return secret, secret[:12]


def _derive_webhook_keys() -> tuple[bytes, bytes]:
    """Derive separate encryption and MAC keys from WEBHOOK_ENCRYPTION_KEY or SECRET_KEY."""
    master = (os.getenv("WEBHOOK_ENCRYPTION_KEY", "").strip() or settings.SECRET_KEY).encode("utf-8")
    enc_key = hmac.new(master, b"confab:webhook:enc:v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"confab:webhook:mac:v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _sha256_ctr_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Zero-dependency CTR keystream XOR using HMAC-SHA256."""
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        chunk_len = min(len(block), len(data) - offset)
        for i in range(chunk_len):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1
    return bytes(out)


def encrypt_webhook_secret(plaintext_secret: str) -> str:
    """Encrypt a webhook signing secret using Encrypt-then-MAC (versioned `v1:<b64>`)."""
    if not plaintext_secret or not isinstance(plaintext_secret, str):
        raise ValueError("Webhook signing secret must be a non-empty string.")
    enc_key, mac_key = _derive_webhook_keys()
    nonce = secrets.token_bytes(16)
    ciphertext = _sha256_ctr_xor(enc_key, nonce, plaintext_secret.encode("utf-8"))
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    blob = base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")
    return f"v1:{blob}"


def decrypt_webhook_secret(ciphertext_blob: str) -> Optional[str]:
    """Decrypt and authenticate a versioned webhook signing secret; returns None on failure."""
    if not ciphertext_blob or not isinstance(ciphertext_blob, str) or not ciphertext_blob.startswith("v1:"):
        return None
    try:
        raw = base64.urlsafe_b64decode(ciphertext_blob[3:].encode("ascii"))
    except Exception:
        return None
    if len(raw) < 49:  # 16-byte nonce + 32-byte tag + >=1 byte ciphertext
        return None
    nonce, tag, ciphertext = raw[:16], raw[16:48], raw[48:]
    enc_key, mac_key = _derive_webhook_keys()
    expected_tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_tag, tag):
        return None
    try:
        return _sha256_ctr_xor(enc_key, nonce, ciphertext).decode("utf-8")
    except Exception:
        return None


def _is_blocked_ip(ip_obj) -> bool:
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        return True
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        return _is_blocked_ip(mapped)
    return False


def _validate_webhook_url_parts(raw_url: str) -> tuple[str, str]:
    if not raw_url or not isinstance(raw_url, str):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook URL is required.")
    cleaned = raw_url.strip()
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook URL.")

    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook URL must include a hostname.")

    if settings.IS_PRODUCTION:
        if scheme != "https":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Webhook URLs must use HTTPS in production.",
            )
    elif scheme not in ("https", "http"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook URL must use http:// or https://.",
        )

    if settings.IS_PRODUCTION and host in ("localhost", "localhost.localdomain"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook host.")
    return cleaned, host


def _check_resolved_ips(host: str, infos) -> None:
    for info in infos:
        resolved_ip = ipaddress.ip_address(info[4][0])
        if _is_blocked_ip(resolved_ip):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Webhook host resolves to a private or reserved address.",
            )


def validate_webhook_url(raw_url: str) -> str:
    """Validate webhook destination URL synchronously to prevent SSRF and insecure schemes."""
    cleaned, host = _validate_webhook_url_parts(raw_url)
    if settings.IS_PRODUCTION:
        try:
            ip = ipaddress.ip_address(host)
            if _is_blocked_ip(ip):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Private/reserved webhook hosts are not allowed.")
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
                _check_resolved_ips(host, infos)
            except socket.gaierror:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook host could not be resolved.")
    return cleaned


async def async_validate_webhook_url(raw_url: str) -> str:
    """Non-blocking SSRF validation using `asyncio.to_thread` for DNS resolution.

    NOTE: `httpx.AsyncClient` performs its own DNS lookup at connect time, so a narrow
    DNS-rebinding TOCTOU window remains without a custom IP-pinning transport or egress proxy.
    """
    cleaned, host = _validate_webhook_url_parts(raw_url)
    if settings.IS_PRODUCTION:
        try:
            ip = ipaddress.ip_address(host)
            if _is_blocked_ip(ip):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Private/reserved webhook hosts are not allowed.")
        except ValueError:
            try:
                infos = await asyncio.to_thread(socket.getaddrinfo, host, None, 0, socket.SOCK_STREAM)
                _check_resolved_ips(host, infos)
            except socket.gaierror:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook host could not be resolved.")
    return cleaned


def sign_webhook_payload(secret: str, timestamp: int, body_bytes: bytes) -> str:
    """Produce HMAC-SHA256 signature header `t=<unix_ts>,v1=<hex_digest>`."""
    signed_payload = f"{int(timestamp)}.".encode("utf-8") + body_bytes
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={int(timestamp)},v1={digest}"


def verify_webhook_signature(
    secret: str,
    signature_header: str,
    body_bytes: bytes,
    *,
    tolerance_seconds: int = 300,
    now_ts: Optional[int] = None,
) -> bool:
    """Verify an HMAC-SHA256 webhook signature header in constant time."""
    if not secret or not signature_header or not isinstance(signature_header, str):
        return False
    parts: Dict[str, str] = {}
    for segment in signature_header.split(","):
        if "=" in segment:
            k, v = segment.split("=", 1)
            parts[k.strip()] = v.strip()
    raw_ts = parts.get("t")
    sig = parts.get("v1")
    if not raw_ts or not sig:
        return False
    try:
        ts = int(raw_ts)
    except ValueError:
        return False
    current = int(now_ts if now_ts is not None else time.time())
    if abs(current - ts) > tolerance_seconds:
        return False
    expected = sign_webhook_payload(secret, ts, body_bytes).split("v1=", 1)[1]
    return hmac.compare_digest(expected, sig)


def serialize_webhook(doc: dict) -> Dict[str, Any]:
    """Serialize webhook configuration WITHOUT exposing the signing secret."""
    def _iso(val):
        return val.isoformat() if isinstance(val, datetime) else val

    return {
        "webhook_id": doc.get("webhook_id"),
        "tenant_id": doc.get("tenant_id"),
        "url": doc.get("url"),
        "events": list(doc.get("events") or []),
        "description": doc.get("description") or "",
        "secret_prefix": doc.get("secret_prefix"),
        "status": doc.get("status", "active"),
        "created_by": doc.get("created_by"),
        "created_at": _iso(doc.get("created_at")),
    }


def validate_webhook_events(events: List[str]) -> List[str]:
    if not isinstance(events, list) or not events:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one webhook event type is required.",
        )
    cleaned: List[str] = []
    seen = set()
    invalid = []
    for ev in events:
        norm = str(ev or "").strip().lower()
        if norm not in SUPPORTED_WEBHOOK_EVENTS:
            invalid.append(norm or "(empty)")
        elif norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported webhook event(s): {', '.join(invalid)}",
        )
    return cleaned


async def log_webhook_delivery(
    db,
    *,
    tenant_id: str,
    webhook_id: str,
    event_type: str,
    delivery_status: str,
    attempt_count: int = 1,
    response_status: Optional[int] = None,
    error: Optional[str] = None,
) -> None:
    """Persist webhook delivery attempt metadata (never stores secrets)."""
    col = getattr(db, "webhook_deliveries", None)
    if col is None:
        return
    try:
        await col.insert_one({
            "tenant_id": str(tenant_id),
            "webhook_id": str(webhook_id),
            "event_type": str(event_type),
            "status": str(delivery_status),
            "attempt_count": int(attempt_count),
            "response_status": response_status,
            "error": str(error)[:240] if error else None,
            "created_at": datetime.now(timezone.utc),
        })
    except Exception as exc:
        logger.warning("Failed to log webhook delivery for webhook_id=%s: %s", webhook_id, exc)
