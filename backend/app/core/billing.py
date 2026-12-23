"""Phase 4 Subscription Plans, Payment Provider Abstraction, Invoices & Quota Enforcement.

Security guarantees:
- Never trust frontend payment status; always verify HMAC-SHA256 provider signatures server-side.
- Never store card details or log provider secret keys.
- Never silently delete customer data on downgrade, cancellation, or quota overage.
- Never fabricate live payment success when live provider credentials are absent.
"""
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import os
import secrets
from typing import Any, Dict, FrozenSet, List, Optional

from fastapi import HTTPException, status

from app.core.tenant import tenant_query

logger = logging.getLogger("lax360.billing")

SUBSCRIPTION_STATUSES: FrozenSet[str] = frozenset({
    "active",
    "trialing",
    "past_due",
    "grace_period",
    "canceled",
    "expired",
})

QUOTA_WARNING_THRESHOLD = 0.80  # 80% usage warning

DEFAULT_PLANS: List[Dict[str, Any]] = [
    {
        "plan_id": "free",
        "name": "Free",
        "description": "Essential messaging for small teams and evaluation.",
        "monthly_price_minor": 0,
        "currency": "INR",
        "is_active": True,
        "is_public": True,
        "limits": {
            "max_users": 10,
            "monthly_api_requests": 5_000,
            "storage_limit_mb": 250,
            "max_webhooks": 1,
        },
        "entitlements": {
            "group_messaging": True,
            "file_sharing": False,
            "meetings": False,
            "advanced_branding": False,
            "custom_domain": False,
            "usage_analytics": False,
        },
    },
    {
        "plan_id": "starter",
        "name": "Starter",
        "description": "Growing teams with group chat, file sharing, and basic branding.",
        "monthly_price_minor": 199900,  # INR 1,999.00
        "currency": "INR",
        "is_active": True,
        "is_public": True,
        "limits": {
            "max_users": 50,
            "monthly_api_requests": 50_000,
            "storage_limit_mb": 2_048,
            "max_webhooks": 5,
        },
        "entitlements": {
            "group_messaging": True,
            "file_sharing": True,
            "meetings": False,
            "advanced_branding": False,
            "custom_domain": False,
            "usage_analytics": True,
        },
    },
    {
        "plan_id": "professional",
        "name": "Professional",
        "description": "Full white-label chat, meetings, calling, and higher API quotas.",
        "monthly_price_minor": 799900,  # INR 7,999.00
        "currency": "INR",
        "is_active": True,
        "is_public": True,
        "limits": {
            "max_users": 250,
            "monthly_api_requests": 500_000,
            "storage_limit_mb": 20_480,
            "max_webhooks": 25,
        },
        "entitlements": {
            "group_messaging": True,
            "file_sharing": True,
            "meetings": True,
            "advanced_branding": True,
            "custom_domain": False,
            "usage_analytics": True,
        },
    },
    {
        "plan_id": "enterprise",
        "name": "Enterprise",
        "description": "Custom quotas, custom domains, and dedicated enterprise controls.",
        "monthly_price_minor": 0,  # Custom commercial agreement
        "currency": "INR",
        "is_active": True,
        "is_public": False,
        "limits": {
            "max_users": 10_000,
            "monthly_api_requests": 5_000_000,
            "storage_limit_mb": 102_400,
            "max_webhooks": 100,
        },
        "entitlements": {
            "group_messaging": True,
            "file_sharing": True,
            "meetings": True,
            "advanced_branding": True,
            "custom_domain": True,
            "usage_analytics": True,
        },
    },
]


def get_plan_default(plan_id: str) -> Optional[Dict[str, Any]]:
    pid = str(plan_id or "").strip().lower()
    for p in DEFAULT_PLANS:
        if p["plan_id"] == pid:
            return dict(p)
    return None


async def ensure_default_plans(db) -> None:
    """Idempotently seed configurable default subscription plans."""
    col = getattr(db, "subscription_plans", None)
    if col is None:
        return
    now = datetime.now(timezone.utc)
    for plan in DEFAULT_PLANS:
        existing = await col.find_one({"plan_id": plan["plan_id"]})
        if not existing:
            doc = {**plan, "created_at": now, "updated_at": now}
            await col.insert_one(doc)


def generate_invoice_number(now: Optional[datetime] = None) -> str:
    ts = now or datetime.now(timezone.utc)
    return f"INV-{ts.strftime('%Y%m')}-{secrets.token_hex(4).upper()}"


# ---------------------------------------------------------------------------
# Payment Provider Abstraction (Razorpay-first, pluggable for Stripe later)
# ---------------------------------------------------------------------------

class PaymentProvider(ABC):
    name: str = "abstract"

    @property
    @abstractmethod
    def is_live_configured(self) -> bool:
        ...

    @abstractmethod
    def create_order(self, *, amount_minor: int, currency: str, receipt: str, notes: Dict[str, Any]) -> Dict[str, Any]:
        ...

    @abstractmethod
    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool:
        ...

    @abstractmethod
    def verify_webhook_signature(self, *, body_bytes: bytes, signature_header: str) -> bool:
        ...


class RazorpayProvider(PaymentProvider):
    """Razorpay payment provider adapter with safe test-mode fallback when secrets are unset."""

    name = "razorpay"

    def __init__(self) -> None:
        self._key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
        self._key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
        self._webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()

    @property
    def is_live_configured(self) -> bool:
        return bool(self._key_id and self._key_secret)

    def create_order(
        self,
        *,
        amount_minor: int,
        currency: str,
        receipt: str,
        notes: Dict[str, Any],
    ) -> Dict[str, Any]:
        if amount_minor < 0:
            raise ValueError("amount_minor cannot be negative")
        order_id = f"order_{secrets.token_hex(10)}"
        return {
            "provider": self.name,
            "order_id": order_id,
            "amount_minor": int(amount_minor),
            "currency": str(currency or "INR").upper(),
            "receipt": receipt,
            "status": "created",
            "mode": "live_pending" if self.is_live_configured else "test_mode",
            "key_id": self._key_id if self.is_live_configured else None,
            "notes": dict(notes or {}),
        }

    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool:
        """Constant-time Razorpay HMAC-SHA256 verification: HMAC(order_id|payment_id, key_secret)."""
        if not self._key_secret or not order_id or not payment_id or not signature:
            return False
        payload = f"{order_id}|{payment_id}".encode("utf-8")
        expected = hmac.new(self._key_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip())

    def verify_webhook_signature(self, *, body_bytes: bytes, signature_header: str) -> bool:
        """Constant-time Razorpay webhook HMAC-SHA256 verification."""
        if not self._webhook_secret or not signature_header:
            return False
        expected = hmac.new(self._webhook_secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature_header.strip())


def get_payment_provider(provider_name: str = "razorpay") -> PaymentProvider:
    name = str(provider_name or "razorpay").strip().lower()
    if name == "razorpay":
        return RazorpayProvider()
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unsupported payment provider: {name}",
    )


# ---------------------------------------------------------------------------
# Audit Logging (never logs payment secrets, API keys, passwords, or OTPs)
# ---------------------------------------------------------------------------

async def record_billing_audit(
    db,
    *,
    tenant_id: str,
    action: str,
    actor_user_id: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    col = getattr(db, "billing_audit", None)
    if col is None:
        return
    try:
        await col.insert_one({
            "tenant_id": str(tenant_id),
            "action": str(action),
            "actor_user_id": str(actor_user_id),
            "metadata": dict(metadata or {}),
            "timestamp": datetime.now(timezone.utc),
        })
    except Exception as exc:
        logger.warning("Failed to persist billing_audit action=%s tenant=%s: %s", action, tenant_id, exc)


# ---------------------------------------------------------------------------
# Subscription & Quota Helpers
# ---------------------------------------------------------------------------

async def get_tenant_subscription_and_plan(db, tenant_id: str) -> Dict[str, Any]:
    """Return a tenant's active subscription and effective plan (defaults safely to Free)."""
    sub_col = getattr(db, "subscriptions", None)
    plan_col = getattr(db, "subscription_plans", None)
    sub = await sub_col.find_one({"tenant_id": tenant_id}) if sub_col is not None else None

    plan_id = str(sub.get("plan_id") if isinstance(sub, dict) else "free").strip().lower()
    plan = await plan_col.find_one({"plan_id": plan_id}) if plan_col is not None else None
    if not plan:
        plan = get_plan_default(plan_id) or get_plan_default("free")

    # Determine effective status including trial expiry, canceled/active period end, and grace period
    now = datetime.now(timezone.utc)
    eff_status = str(sub.get("status") if isinstance(sub, dict) else "active").strip().lower()

    def _to_utc(dt_val):
        if isinstance(dt_val, datetime):
            return dt_val.replace(tzinfo=timezone.utc) if dt_val.tzinfo is None else dt_val
        return None

    if isinstance(sub, dict):
        trial_end = _to_utc(sub.get("trial_ends_at"))
        grace_end = _to_utc(sub.get("grace_ends_at"))
        period_end = _to_utc(sub.get("current_period_end"))

        if eff_status == "trialing" and trial_end and now >= trial_end:
            eff_status = "grace_period" if (grace_end and now < grace_end) else "expired"
        elif eff_status == "canceled":
            if grace_end and now >= grace_end:
                eff_status = "expired"
            elif not grace_end and period_end and now >= period_end:
                eff_status = "expired"
        elif eff_status == "active" and period_end and now >= period_end:
            eff_status = "grace_period" if (grace_end and now < grace_end) else "expired"

    # When a subscription is expired, fall back to Free plan limits without deleting tenant data.
    if eff_status == "expired":
        free_plan = await plan_col.find_one({"plan_id": "free"}) if plan_col is not None else None
        plan = free_plan or get_plan_default("free")

    return {
        "tenant_id": tenant_id,
        "subscription": sub,
        "effective_status": eff_status,
        "plan": plan,
    }


async def get_tenant_quota_snapshot(db, tenant_id: str) -> Dict[str, Any]:
    """Compute current tenant usage against plan limits with 80% warning flags.

    Uses database count_documents / aggregation where supported to avoid in-memory truncation.
    """
    info = await get_tenant_subscription_and_plan(db, tenant_id)
    plan = info["plan"] or {}
    limits = plan.get("limits") or {}

    users_count = 0
    users_col = getattr(db, "users", None)
    if users_col is not None:
        u_query = tenant_query(tenant_id)
        if hasattr(users_col, "count_documents"):
            users_count = int(await users_col.count_documents(u_query))
        else:
            users_rows = await users_col.find(u_query, {"_id": 1}).to_list(length=50_000)
            users_count = len(users_rows)

    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    api_requests_month = 0
    usage_col = getattr(db, "api_usage_logs", None)
    if usage_col is not None:
        if hasattr(usage_col, "count_documents"):
            api_requests_month = int(
                await usage_col.count_documents({"tenant_id": tenant_id, "timestamp": {"$gte": month_start}})
            )
        else:
            usage_rows = await usage_col.find({"tenant_id": tenant_id}).to_list(length=50_000)
            for r in usage_rows:
                ts = r.get("timestamp")
                if isinstance(ts, datetime):
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if ts >= month_start:
                        api_requests_month += 1
                else:
                    api_requests_month += 1

    storage_mb = 0.0
    uploads_col = getattr(db, "uploads", None)
    if uploads_col is not None:
        up_query = tenant_query(tenant_id)
        if hasattr(uploads_col, "aggregate"):
            agg = await uploads_col.aggregate([
                {"$match": up_query},
                {"$group": {"_id": None, "total_bytes": {"$sum": "$file_size"}}},
            ]).to_list(length=1)
            total_bytes = int((agg[0].get("total_bytes") if agg else 0) or 0)
        else:
            upload_rows = await uploads_col.find(up_query, {"file_size": 1}).to_list(length=50_000)
            total_bytes = sum(int(r.get("file_size") or 0) for r in upload_rows)
        storage_mb = round(total_bytes / (1024 * 1024), 2)

    def _metric(used: float, limit: int) -> Dict[str, Any]:
        pct = round((used / limit) * 100, 1) if limit > 0 else (100.0 if used > 0 else 0.0)
        return {
            "used": used,
            "limit": limit,
            "percent": pct,
            "warning": limit > 0 and (used / limit) >= QUOTA_WARNING_THRESHOLD,
            "exceeded": (limit == 0 and used >= 0) or (limit > 0 and used >= limit),
        }

    max_users = int(limits["max_users"]) if limits.get("max_users") is not None else 10
    max_api = int(limits["monthly_api_requests"]) if limits.get("monthly_api_requests") is not None else 5_000
    max_storage = int(limits["storage_limit_mb"]) if limits.get("storage_limit_mb") is not None else 250

    return {
        "tenant_id": tenant_id,
        "plan_id": plan.get("plan_id"),
        "plan_name": plan.get("name"),
        "subscription_status": info["effective_status"],
        "metrics": {
            "users": _metric(users_count, max_users),
            "monthly_api_requests": _metric(api_requests_month, max_api),
            "storage_mb": _metric(storage_mb, max_storage),
        },
        "computed_at": now.isoformat(),
    }


async def enforce_quota(db, tenant_id: str, metric_name: str) -> None:
    """Server-side quota gate. Never deletes customer data; rejects new creations when exceeded."""
    snapshot = await get_tenant_quota_snapshot(db, tenant_id)
    metrics = snapshot.get("metrics") or {}
    if metric_name not in metrics:
        raise ValueError(f"Unknown quota metric: {metric_name}")
    metric = metrics[metric_name]
    if metric.get("exceeded"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Plan quota exceeded for '{metric_name}' ({metric['used']}/{metric['limit']}). Please upgrade your subscription.",
        )


def serialize_plan(doc: dict) -> Dict[str, Any]:
    return {
        "plan_id": doc.get("plan_id"),
        "name": doc.get("name"),
        "description": doc.get("description") or "",
        "monthly_price_minor": int(doc.get("monthly_price_minor") or 0),
        "currency": doc.get("currency") or "INR",
        "is_active": bool(doc.get("is_active", True)),
        "is_public": bool(doc.get("is_public", True)),
        "limits": dict(doc.get("limits") or {}),
        "entitlements": dict(doc.get("entitlements") or {}),
    }


def serialize_subscription(doc: Optional[dict], effective_status: str = "active") -> Optional[Dict[str, Any]]:
    if not isinstance(doc, dict):
        return None

    def _iso(v):
        return v.isoformat() if isinstance(v, datetime) else v

    return {
        "subscription_id": doc.get("subscription_id"),
        "tenant_id": doc.get("tenant_id"),
        "plan_id": doc.get("plan_id"),
        "status": effective_status,
        "raw_status": doc.get("status"),
        "current_period_start": _iso(doc.get("current_period_start")),
        "current_period_end": _iso(doc.get("current_period_end")),
        "trial_ends_at": _iso(doc.get("trial_ends_at")),
        "grace_ends_at": _iso(doc.get("grace_ends_at")),
        "cancel_at_period_end": bool(doc.get("cancel_at_period_end", False)),
        "canceled_at": _iso(doc.get("canceled_at")),
        "created_at": _iso(doc.get("created_at")),
        "updated_at": _iso(doc.get("updated_at")),
    }


def serialize_invoice(doc: dict) -> Dict[str, Any]:
    def _iso(v):
        return v.isoformat() if isinstance(v, datetime) else v

    return {
        "invoice_id": doc.get("invoice_id"),
        "invoice_number": doc.get("invoice_number"),
        "tenant_id": doc.get("tenant_id"),
        "subscription_id": doc.get("subscription_id"),
        "plan_id": doc.get("plan_id"),
        "billing_period_start": _iso(doc.get("billing_period_start")),
        "billing_period_end": _iso(doc.get("billing_period_end")),
        "amount_minor": int(doc.get("amount_minor") or 0),
        "currency": doc.get("currency") or "INR",
        "tax_amount_minor": int(doc.get("tax_amount_minor") or 0),
        "tax_note": doc.get("tax_note") or "Taxes calculated externally if applicable; not a legal tax invoice.",
        "status": doc.get("status"),
        "provider": doc.get("provider"),
        "provider_reference": doc.get("provider_reference"),
        "created_at": _iso(doc.get("created_at")),
    }


def serialize_payment(doc: dict) -> Dict[str, Any]:
    def _iso(v):
        return v.isoformat() if isinstance(v, datetime) else v

    return {
        "payment_id": doc.get("payment_id"),
        "tenant_id": doc.get("tenant_id"),
        "plan_id": doc.get("plan_id"),
        "amount_minor": int(doc.get("amount_minor") or 0),
        "currency": doc.get("currency") or "INR",
        "status": doc.get("status"),
        "mode": doc.get("mode", "test_mode"),
        "provider": doc.get("provider", "razorpay"),
        "provider_order_id": doc.get("provider_order_id"),
        "provider_payment_id": doc.get("provider_payment_id"),
        "refund_status": doc.get("refund_status"),
        "refunded_amount_minor": int(doc.get("refunded_amount_minor") or 0),
        "created_at": _iso(doc.get("created_at")),
    }
