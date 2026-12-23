"""Phase 4 Reliable Background Webhook Delivery Queue & Retry Engine.

Guarantees:
- Durable job records in `db.webhook_jobs`.
- Exponential backoff with bounded retries and dead-letter status.
- Re-validates destination URLs for SSRF at delivery time.
- Disables HTTP redirects (`follow_redirects=False`) and enforces short timeouts.
- Signs payloads with HMAC-SHA256 (`X-Confab-Signature`).
- Never logs signing secrets or full sensitive payloads.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import time
import uuid
from typing import Any, Callable, Dict, Optional

import httpx

from pymongo.errors import DuplicateKeyError

from app.core.webhooks import (
    async_validate_webhook_url,
    decrypt_webhook_secret,
    log_webhook_delivery,
    sign_webhook_payload,
)

logger = logging.getLogger("lax360.webhook_dispatcher")

DEFAULT_MAX_RETRIES = 5
BASE_BACKOFF_SECONDS = 5
MAX_BACKOFF_SECONDS = 3600
DEFAULT_LEASE_SECONDS = 60


def compute_next_backoff_seconds(attempt_count: int) -> int:
    delay = BASE_BACKOFF_SECONDS * (2 ** max(0, attempt_count - 1))
    return min(MAX_BACKOFF_SECONDS, delay)


async def enqueue_webhook_job(
    db,
    *,
    tenant_id: str,
    webhook_id: str,
    url: str,
    event_type: str,
    payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> Dict[str, Any]:
    """Create a durable pending webhook job record."""
    now = datetime.now(timezone.utc)
    job_id = f"whj_{uuid.uuid4().hex}"
    idem_key = idempotency_key or f"{webhook_id}:{event_type}:{uuid.uuid4().hex}"
    job_doc = {
        "job_id": job_id,
        "idempotency_key": idem_key,
        "tenant_id": str(tenant_id),
        "webhook_id": str(webhook_id),
        "url": str(url),
        "event_type": str(event_type),
        "payload": dict(payload or {}),
        "status": "pending",
        "attempt_count": 0,
        "max_retries": max(1, int(max_retries)),
        "next_attempt_at": now,
        "last_error": None,
        "last_status_code": None,
        "created_at": now,
        "updated_at": now,
    }
    await db.webhook_jobs.insert_one(job_doc)
    return job_doc


async def process_webhook_job(
    db,
    job_doc: dict,
    *,
    signing_secret: str,
    worker_id: Optional[str] = None,
    http_post: Optional[Callable] = None,
) -> Dict[str, Any]:
    """Execute one delivery attempt with SSRF checks, HMAC signing, backoff & dead-lettering."""
    now = datetime.now(timezone.utc)
    job_id = job_doc["job_id"]
    tenant_id = job_doc["tenant_id"]
    webhook_id = job_doc["webhook_id"]
    attempt = int(job_doc.get("attempt_count") or 0) + 1
    max_retries = max(1, int(job_doc.get("max_retries") or DEFAULT_MAX_RETRIES))
    owner_filter: Dict[str, Any] = {"job_id": job_id, "tenant_id": tenant_id}
    if worker_id is not None:
        owner_filter["claimed_by"] = str(worker_id)

    # Re-validate destination URL asynchronously at delivery time (non-blocking DNS).
    try:
        safe_url = await async_validate_webhook_url(job_doc.get("url", ""))
    except Exception:
        await db.webhook_jobs.update_one(
            owner_filter,
            {
                "$set": {
                    "status": "dead_letter",
                    "attempt_count": attempt,
                    "last_error": "url_validation_failed",
                    "claimed_by": None,
                    "lease_expires_at": None,
                    "updated_at": now,
                }
            },
        )
        await log_webhook_delivery(
            db,
            tenant_id=tenant_id,
            webhook_id=webhook_id,
            event_type=job_doc["event_type"],
            delivery_status="dead_letter",
            attempt_count=attempt,
            error="URL validation failed",
        )
        return {"status": "dead_letter", "attempt_count": attempt}

    body_bytes = json.dumps(job_doc.get("payload") or {}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig_header = sign_webhook_payload(signing_secret, int(time.time()), body_bytes)
    headers = {
        "Content-Type": "application/json",
        "X-Confab-Signature": sig_header,
        "X-Confab-Event": str(job_doc.get("event_type", "")),
        "X-Confab-Delivery-Id": str(job_doc.get("idempotency_key", job_id)),
    }

    status_code: Optional[int] = None
    error_msg: Optional[str] = None
    try:
        if http_post is not None:
            resp = await http_post(safe_url, content=body_bytes, headers=headers)
            status_code = int(getattr(resp, "status_code", 0))
        else:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                resp = await client.post(safe_url, content=body_bytes, headers=headers)
                status_code = resp.status_code
        if 200 <= status_code < 300:
            await db.webhook_jobs.update_one(
                owner_filter,
                {
                    "$set": {
                        "status": "delivered",
                        "attempt_count": attempt,
                        "last_status_code": status_code,
                        "last_error": None,
                        "claimed_by": None,
                        "lease_expires_at": None,
                        "updated_at": now,
                    }
                },
            )
            await log_webhook_delivery(
                db,
                tenant_id=tenant_id,
                webhook_id=webhook_id,
                event_type=job_doc["event_type"],
                delivery_status="delivered",
                attempt_count=attempt,
                response_status=status_code,
            )
            return {"status": "delivered", "attempt_count": attempt, "response_status": status_code}
        error_msg = f"HTTP {status_code}"
    except httpx.TimeoutException:
        error_msg = "timeout"
    except httpx.ConnectError:
        error_msg = "connection_failed"
    except httpx.HTTPError:
        error_msg = "http_transport_error"
    except Exception:
        error_msg = "delivery_error"

    # Schedule exponential backoff retry or transition to dead_letter when max_retries reached.
    if attempt >= max_retries:
        new_status = "dead_letter"
        next_attempt_at = None
    else:
        new_status = "retrying"
        next_attempt_at = now + timedelta(seconds=compute_next_backoff_seconds(attempt))

    await db.webhook_jobs.update_one(
        owner_filter,
        {
            "$set": {
                "status": new_status,
                "attempt_count": attempt,
                "last_status_code": status_code,
                "last_error": error_msg,
                "next_attempt_at": next_attempt_at,
                "claimed_by": None,
                "lease_expires_at": None,
                "updated_at": now,
            }
        },
    )
    await log_webhook_delivery(
        db,
        tenant_id=tenant_id,
        webhook_id=webhook_id,
        event_type=job_doc["event_type"],
        delivery_status=new_status,
        attempt_count=attempt,
        response_status=status_code,
        error=error_msg,
    )
    return {
        "status": new_status,
        "attempt_count": attempt,
        "response_status": status_code,
        "error": error_msg,
    }


async def dispatch_webhook_event(
    db,
    *,
    tenant_id: str,
    event_type: str,
    payload: Dict[str, Any],
    event_id: Optional[str] = None,
) -> int:
    """Enqueue durable webhook jobs for all active tenant webhooks subscribed to `event_type`.

    Returns the number of newly enqueued jobs. Duplicate `(webhook_id, event_id)` jobs are ignored.
    """
    wh_col = getattr(db, "webhooks", None)
    jobs_col = getattr(db, "webhook_jobs", None)
    if wh_col is None or jobs_col is None:
        return 0
    try:
        webhooks = await wh_col.find({
            "tenant_id": str(tenant_id),
            "status": "active",
            "events": str(event_type),
        }).to_list(length=100)
    except Exception as exc:
        logger.warning("Failed to lookup webhooks for tenant=%s event=%s: %s", tenant_id, event_type, exc)
        return 0

    enqueued = 0
    evt_ref = str(event_id or uuid.uuid4().hex)
    envelope = {
        "event": str(event_type),
        "event_id": evt_ref,
        "tenant_id": str(tenant_id),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": dict(payload or {}),
    }
    for wh in webhooks:
        wh_id = wh.get("webhook_id")
        wh_url = wh.get("url")
        if not wh_id or not wh_url:
            continue
        idem_key = f"{wh_id}:{event_type}:{evt_ref}"
        try:
            await enqueue_webhook_job(
                db,
                tenant_id=str(tenant_id),
                webhook_id=str(wh_id),
                url=str(wh_url),
                event_type=str(event_type),
                payload=envelope,
                idempotency_key=idem_key,
            )
            enqueued += 1
        except DuplicateKeyError:
            continue
        except Exception as exc:
            logger.warning("Failed to enqueue webhook job webhook_id=%s event=%s: %s", wh_id, event_type, exc)
    return enqueued


async def claim_next_due_webhook_job(
    db,
    *,
    worker_id: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> Optional[dict]:
    """Atomically claim one due webhook job (or recover an expired worker lease)."""
    jobs_col = getattr(db, "webhook_jobs", None)
    if jobs_col is None:
        return None
    ts = now or datetime.now(timezone.utc)
    lease_until = ts + timedelta(seconds=max(5, int(lease_seconds)))
    query = {
        "$or": [
            {
                "status": {"$in": ["pending", "retrying"]},
                "next_attempt_at": {"$lte": ts},
            },
            {
                "status": "processing",
                "lease_expires_at": {"$lte": ts},
            },
        ]
    }
    return await jobs_col.find_one_and_update(
        query,
        {
            "$set": {
                "status": "processing",
                "claimed_by": str(worker_id),
                "lease_expires_at": lease_until,
                "updated_at": ts,
            }
        },
    )


async def process_due_webhook_jobs(
    db,
    *,
    limit: int = 20,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    worker_id: Optional[str] = None,
    http_post: Optional[Callable] = None,
) -> int:
    """Atomically claim and process due `pending`/`retrying` (or expired-lease) webhook jobs."""
    jobs_col = getattr(db, "webhook_jobs", None)
    wh_col = getattr(db, "webhooks", None)
    if jobs_col is None or wh_col is None:
        return 0

    wid = str(worker_id or f"worker_{uuid.uuid4().hex[:8]}")
    processed = 0
    for _ in range(max(1, int(limit))):
        now = datetime.now(timezone.utc)
        try:
            job = await claim_next_due_webhook_job(db, worker_id=wid, lease_seconds=lease_seconds, now=now)
        except Exception as exc:
            logger.warning("Failed to claim due webhook job: %s", exc)
            break
        if not job:
            break

        try:
            tenant_id = job.get("tenant_id")
            webhook_id = job.get("webhook_id")
            wh = await wh_col.find_one({"webhook_id": webhook_id, "tenant_id": tenant_id, "status": "active"})
            secret = decrypt_webhook_secret(wh.get("secret_ciphertext", "")) if wh else None
            if not secret:
                next_attempt = int(job.get("attempt_count") or 0) + 1
                await jobs_col.update_one(
                    {"job_id": job["job_id"], "tenant_id": tenant_id},
                    {
                        "$set": {
                            "status": "dead_letter",
                            "attempt_count": next_attempt,
                            "last_error": "webhook_secret_unavailable",
                            "claimed_by": None,
                            "lease_expires_at": None,
                            "updated_at": now,
                        }
                    },
                )
                await log_webhook_delivery(
                    db,
                    tenant_id=str(tenant_id),
                    webhook_id=str(webhook_id),
                    event_type=str(job.get("event_type", "")),
                    delivery_status="dead_letter",
                    attempt_count=next_attempt,
                    error="webhook_secret_unavailable",
                )
                processed += 1
                continue
            await process_webhook_job(db, job, signing_secret=secret, worker_id=wid, http_post=http_post)
            processed += 1
        except Exception as exc:
            logger.warning("Webhook worker error for job_id=%s: %s", job.get("job_id"), exc)
    return processed
