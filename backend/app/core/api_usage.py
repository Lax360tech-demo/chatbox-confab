"""Phase 2 Tenant-Aware API Usage Tracking & Aggregation."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("lax360.api_usage")


async def record_api_usage(
    db,
    *,
    tenant_id: str,
    key_id: str,
    method: str,
    path: str,
    status_code: int,
) -> None:
    """Persist an API usage event (never stores secrets, headers, or request payloads)."""
    col = getattr(db, "api_usage_logs", None)
    if col is None:
        return
    now = datetime.now(timezone.utc)
    hour_bucket = now.strftime("%Y-%m-%dT%H:00:00Z")
    try:
        await col.insert_one({
            "tenant_id": str(tenant_id),
            "key_id": str(key_id),
            "method": str(method).upper(),
            "path": str(path)[:200],
            "status_code": int(status_code),
            "hour_bucket": hour_bucket,
            "timestamp": now,
        })
    except Exception as exc:
        logger.warning("Failed to record API usage event for tenant=%s: %s", tenant_id, exc)


async def get_api_usage_stats(
    db,
    tenant_id: str,
    *,
    hours: int = 24,
    key_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Aggregate tenant-scoped API usage statistics over the requested time window."""
    window_hours = max(1, min(int(hours or 24), 720))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

    col = getattr(db, "api_usage_logs", None)
    if col is None:
        return {
            "tenant_id": tenant_id,
            "window_hours": window_hours,
            "total_requests": 0,
            "success_count": 0,
            "error_count": 0,
            "rate_limited_count": 0,
            "by_endpoint": [],
            "by_status": {},
            "by_key": {},
            "by_hour": [],
            "recent_activity": [],
        }

    query: Dict[str, Any] = {"tenant_id": str(tenant_id)}
    if key_id:
        query["key_id"] = str(key_id)
    rows = await col.find(query).to_list(length=10_000)

    filtered = []
    for r in rows:
        ts = r.get("timestamp")
        if isinstance(ts, datetime):
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts < cutoff:
                continue
        filtered.append(r)

    endpoint_counts: Counter = Counter()
    status_counts: Counter = Counter()
    key_counts: Counter = Counter()
    hour_counts: Counter = Counter()
    success_count = 0
    error_count = 0
    rate_limited_count = 0

    for r in filtered:
        sc = int(r.get("status_code") or 0)
        if 200 <= sc < 400:
            success_count += 1
        else:
            error_count += 1
        if sc == 429:
            rate_limited_count += 1
        ep = f"{r.get('method', 'GET')} {r.get('path', '')}"
        endpoint_counts[ep] += 1
        status_counts[str(sc)] += 1
        key_counts[str(r.get("key_id") or "unknown")] += 1
        if r.get("hour_bucket"):
            hour_counts[str(r["hour_bucket"])] += 1

    sorted_recent = sorted(
        filtered,
        key=lambda r: (
            r.get("timestamp").replace(tzinfo=timezone.utc)
            if isinstance(r.get("timestamp"), datetime) and r.get("timestamp").tzinfo is None
            else (r.get("timestamp") if isinstance(r.get("timestamp"), datetime) else datetime.min.replace(tzinfo=timezone.utc))
        ),
        reverse=True,
    )[:25]

    recent_activity = [
        {
            "method": str(r.get("method") or "GET").upper(),
            "path": str(r.get("path") or ""),
            "status_code": int(r.get("status_code") or 0),
            "key_id": str(r.get("key_id") or "unknown"),
            "timestamp": (
                r.get("timestamp").isoformat()
                if isinstance(r.get("timestamp"), datetime)
                else r.get("timestamp")
            ),
        }
        for r in sorted_recent
    ]

    return {
        "tenant_id": tenant_id,
        "window_hours": window_hours,
        "total_requests": len(filtered),
        "success_count": success_count,
        "error_count": error_count,
        "rate_limited_count": rate_limited_count,
        "by_endpoint": [
            {"endpoint": ep, "count": cnt}
            for ep, cnt in endpoint_counts.most_common(25)
        ],
        "by_status": dict(status_counts),
        "by_key": dict(key_counts),
        "by_hour": [
            {"hour": hr, "count": cnt}
            for hr, cnt in sorted(hour_counts.items())
        ],
        "recent_activity": recent_activity,
    }
