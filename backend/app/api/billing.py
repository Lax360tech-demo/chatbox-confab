"""Phase 4 Billing, Subscriptions, Invoices, Payments & Platform Admin API.

Strict RBAC:
- `/api/billing/tenant/*`: `tenant_admin` (strictly scoped to `ctx.tenant_id`).
- `/api/billing/admin/*`: `platform_admin` ONLY (tenant admins receive 403).
- `/api/billing/webhooks/razorpay`: HMAC-SHA256 signature-verified and idempotent.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pymongo.errors import DuplicateKeyError

from app.core.billing import (
    SUBSCRIPTION_STATUSES,
    ensure_default_plans,
    generate_invoice_number,
    get_payment_provider,
    get_plan_default,
    get_tenant_quota_snapshot,
    get_tenant_subscription_and_plan,
    record_billing_audit,
    serialize_invoice,
    serialize_payment,
    serialize_plan,
    serialize_subscription,
)
from app.core.security import get_current_tenant_context_dep
from app.core.tenant import TenantContext, require_platform_admin, require_tenant_admin
from app.database.mongodb import get_database
from app.schemas.billing import (
    AssignPlanRequest,
    CheckoutRequest,
    PlanCreateRequest,
    PlanUpdateRequest,
    RefundPaymentRequest,
    VerifyPaymentRequest,
)

logger = logging.getLogger("lax360.billing_api")
router = APIRouter(prefix="/billing", tags=["Billing & Subscriptions"])

_PLAN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


@router.get("/plans")
async def list_public_plans():
    """List active public subscription plans."""
    db = get_database()
    await ensure_default_plans(db)
    rows = await db.subscription_plans.find({"is_active": True, "is_public": True}).to_list(length=50)
    return {"plans": [serialize_plan(r) for r in rows]}


# ---------------------------------------------------------------------------
# Tenant Billing Endpoints (tenant_admin / platform_admin; strictly tenant-scoped)
# ---------------------------------------------------------------------------

@router.get("/tenant/subscription")
async def get_tenant_subscription(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_tenant_admin(ctx)
    db = get_database()
    await ensure_default_plans(db)
    info = await get_tenant_subscription_and_plan(db, ctx.tenant_id)
    return {
        "tenant_id": ctx.tenant_id,
        "subscription": serialize_subscription(info["subscription"], info["effective_status"]),
        "plan": serialize_plan(info["plan"]),
        "effective_status": info["effective_status"],
        "expiration_policy": "Expired or canceled subscriptions never delete customer data; new creations exceeding Free limits are paused until renewal.",
    }


@router.get("/tenant/usage")
async def get_tenant_usage(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_tenant_admin(ctx)
    db = get_database()
    await ensure_default_plans(db)
    return await get_tenant_quota_snapshot(db, ctx.tenant_id)


@router.post("/tenant/checkout")
async def initiate_checkout(
    req: CheckoutRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Create a pending payment order on the server. Does NOT activate the subscription."""
    require_tenant_admin(ctx)
    db = get_database()
    await ensure_default_plans(db)
    plan_id = req.plan_id.strip().lower()
    plan = await db.subscription_plans.find_one({"plan_id": plan_id, "is_active": True})
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subscription plan not found or inactive.")
    if not plan.get("is_public", True) and not ctx.is_platform_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Contact sales to assign this enterprise plan.")

    provider = get_payment_provider(req.provider)
    amount_minor = int(plan.get("monthly_price_minor") or 0)
    if amount_minor <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Checkout is not required for zero-priced or free plans.",
        )
    currency = str(plan.get("currency") or "INR").upper()
    receipt = f"rcpt_{ctx.tenant_id[:10]}_{uuid.uuid4().hex[:8]}"
    order = provider.create_order(
        amount_minor=amount_minor,
        currency=currency,
        receipt=receipt,
        notes={"tenant_id": ctx.tenant_id, "plan_id": plan_id},
    )
    now = datetime.now(timezone.utc)
    payment_doc = {
        "payment_id": f"pay_{uuid.uuid4().hex}",
        "tenant_id": ctx.tenant_id,
        "plan_id": plan_id,
        "amount_minor": amount_minor,
        "currency": currency,
        "status": "pending",
        "mode": order["mode"],
        "provider": provider.name,
        "provider_order_id": order["order_id"],
        "provider_payment_id": None,
        "refund_status": None,
        "refunded_amount_minor": 0,
        "created_by": ctx.user_id,
        "created_at": now,
        "updated_at": now,
    }
    await db.payments.insert_one(payment_doc)
    await record_billing_audit(
        db,
        tenant_id=ctx.tenant_id,
        action="checkout_initiated",
        actor_user_id=ctx.user_id,
        metadata={"payment_id": payment_doc["payment_id"], "plan_id": plan_id, "mode": order["mode"]},
    )
    return {
        "payment_id": payment_doc["payment_id"],
        "order": order,
        "plan": serialize_plan(plan),
    }


async def _finalize_paid_payment(
    db,
    *,
    payment: dict,
    provider_payment_id: str,
    provider_name: str,
    actor_user_id: str,
    now: datetime,
) -> Optional[dict]:
    """Atomically mark a pending payment paid, activate subscription, and issue an immutable invoice."""
    tenant_id = payment["tenant_id"]
    period_end = now + timedelta(days=30)

    # Atomic conditional transition prevents replay/double-activation.
    updated_pay = await db.payments.find_one_and_update(
        {"payment_id": payment["payment_id"], "tenant_id": tenant_id, "status": "pending"},
        {
            "$set": {
                "status": "paid",
                "provider_payment_id": provider_payment_id,
                "verified_at": now,
                "updated_at": now,
            }
        },
    )
    if not updated_pay:
        return None

    sub_id = f"sub_{uuid.uuid4().hex}"
    existing_sub = await db.subscriptions.find_one({"tenant_id": tenant_id})
    if existing_sub:
        sub_id = existing_sub.get("subscription_id") or sub_id
        await db.subscriptions.update_one(
            {"tenant_id": tenant_id},
            {
                "$set": {
                    "plan_id": payment["plan_id"],
                    "status": "active",
                    "current_period_start": now,
                    "current_period_end": period_end,
                    "cancel_at_period_end": False,
                    "canceled_at": None,
                    "updated_at": now,
                }
            },
        )
    else:
        await db.subscriptions.insert_one({
            "subscription_id": sub_id,
            "tenant_id": tenant_id,
            "plan_id": payment["plan_id"],
            "status": "active",
            "current_period_start": now,
            "current_period_end": period_end,
            "trial_ends_at": None,
            "grace_ends_at": None,
            "cancel_at_period_end": False,
            "canceled_at": None,
            "created_at": now,
            "updated_at": now,
        })

    # Create immutable invoice record
    invoice_doc = {
        "invoice_id": f"inv_{uuid.uuid4().hex}",
        "invoice_number": generate_invoice_number(now),
        "tenant_id": tenant_id,
        "subscription_id": sub_id,
        "plan_id": payment["plan_id"],
        "billing_period_start": now,
        "billing_period_end": period_end,
        "amount_minor": int(payment.get("amount_minor") or 0),
        "currency": payment.get("currency") or "INR",
        "tax_amount_minor": 0,
        "tax_note": "Taxes calculated externally if applicable; not a legal tax invoice.",
        "status": "paid",
        "provider": provider_name,
        "provider_reference": provider_payment_id,
        "created_at": now,
    }
    await db.invoices.insert_one(invoice_doc)
    await record_billing_audit(
        db,
        tenant_id=tenant_id,
        action="payment_verified",
        actor_user_id=actor_user_id,
        metadata={"payment_id": payment["payment_id"], "invoice_id": invoice_doc["invoice_id"], "plan_id": payment["plan_id"]},
    )
    return invoice_doc


@router.post("/tenant/verify-payment")
async def verify_payment(
    req: VerifyPaymentRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    """Verify server-side HMAC signature before marking payment paid & activating subscription."""
    require_tenant_admin(ctx)
    db = get_database()
    payment = await db.payments.find_one({
        "tenant_id": ctx.tenant_id,
        "provider_order_id": req.order_id.strip(),
    })
    if not payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment order not found.")
    if payment.get("status") == "paid":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Payment order is already verified.")

    provider = get_payment_provider(payment.get("provider", "razorpay"))
    if not provider.verify_payment_signature(
        order_id=req.order_id.strip(),
        payment_id=req.payment_id.strip(),
        signature=req.signature.strip(),
    ):
        await record_billing_audit(
            db,
            tenant_id=ctx.tenant_id,
            action="payment_verification_failed",
            actor_user_id=ctx.user_id,
            metadata={"payment_id": payment["payment_id"]},
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid payment signature.")

    now = datetime.now(timezone.utc)
    invoice_doc = await _finalize_paid_payment(
        db,
        payment=payment,
        provider_payment_id=req.payment_id.strip(),
        provider_name=provider.name,
        actor_user_id=ctx.user_id,
        now=now,
    )
    if not invoice_doc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Payment order could not be verified.")

    return {
        "success": True,
        "plan_id": payment["plan_id"],
        "status": "active",
        "invoice": serialize_invoice(invoice_doc),
    }


@router.post("/tenant/cancel")
async def cancel_subscription(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    """Cancel subscription without deleting any tenant data."""
    require_tenant_admin(ctx)
    db = get_database()
    sub = await db.subscriptions.find_one({"tenant_id": ctx.tenant_id})
    if not sub:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active subscription found.")
    now = datetime.now(timezone.utc)
    grace_end = now + timedelta(days=7)
    await db.subscriptions.update_one(
        {"tenant_id": ctx.tenant_id},
        {
            "$set": {
                "status": "canceled",
                "cancel_at_period_end": True,
                "canceled_at": now,
                "grace_ends_at": grace_end,
                "updated_at": now,
            }
        },
    )
    await record_billing_audit(
        db,
        tenant_id=ctx.tenant_id,
        action="subscription_canceled",
        actor_user_id=ctx.user_id,
        metadata={"plan_id": sub.get("plan_id"), "grace_ends_at": grace_end.isoformat()},
    )
    return {
        "success": True,
        "status": "canceled",
        "grace_ends_at": grace_end.isoformat(),
        "data_retained": True,
    }


@router.get("/tenant/invoices")
async def list_tenant_invoices(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_tenant_admin(ctx)
    db = get_database()
    rows = await db.invoices.find({"tenant_id": ctx.tenant_id}).sort("created_at", -1).to_list(length=100)
    return {"invoices": [serialize_invoice(r) for r in rows]}


@router.get("/tenant/invoices/{invoice_id}")
async def get_tenant_invoice(
    invoice_id: str,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_tenant_admin(ctx)
    db = get_database()
    doc = await db.invoices.find_one({"invoice_id": invoice_id, "tenant_id": ctx.tenant_id})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found.")
    return serialize_invoice(doc)


@router.get("/tenant/payments")
async def list_tenant_payments(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_tenant_admin(ctx)
    db = get_database()
    rows = await db.payments.find({"tenant_id": ctx.tenant_id}).sort("created_at", -1).to_list(length=100)
    return {"payments": [serialize_payment(r) for r in rows]}


# ---------------------------------------------------------------------------
# Idempotent Razorpay Webhook Endpoint
# ---------------------------------------------------------------------------

@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request):
    """Verify HMAC-SHA256 webhook signature and deduplicate events idempotently."""
    body_bytes = await request.body()
    sig_header = request.headers.get("x-razorpay-signature", "")
    provider = get_payment_provider("razorpay")
    if not provider.verify_webhook_signature(body_bytes=body_bytes, signature_header=sig_header):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature.")

    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook JSON payload.")

    event_id = str(request.headers.get("x-razorpay-event-id") or payload.get("id") or "").strip()
    if not event_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing webhook event identifier.")

    db = get_database()
    now = datetime.now(timezone.utc)
    event_type = str(payload.get("event") or "unknown")
    try:
        # Insert-first deduplication relies on unique index on event_id (prevents TOCTOU race).
        existing_evt = await db.billing_webhook_events.find_one({"event_id": event_id})
        if existing_evt:
            return {"received": True, "duplicate": True, "event_id": event_id}
        await db.billing_webhook_events.insert_one({
            "event_id": event_id,
            "provider": "razorpay",
            "event_type": event_type,
            "received_at": now,
        })
    except DuplicateKeyError:
        return {"received": True, "duplicate": True, "event_id": event_id}

    entity = (((payload.get("payload") or {}).get("payment") or {}).get("entity") or {})
    order_id = str(entity.get("order_id") or "").strip()
    payment_ref = str(entity.get("id") or "").strip()

    if event_type == "payment.captured" and order_id and payment_ref:
        payment = await db.payments.find_one({"provider_order_id": order_id, "status": "pending"})
        if payment:
            await _finalize_paid_payment(
                db,
                payment=payment,
                provider_payment_id=payment_ref,
                provider_name="razorpay",
                actor_user_id="webhook:razorpay",
                now=now,
            )
    elif event_type == "payment.failed" and order_id:
        await db.payments.update_one(
            {"provider_order_id": order_id, "status": "pending"},
            {"$set": {"status": "failed", "updated_at": now}},
        )

    return {"received": True, "duplicate": False, "event_id": event_id, "event": event_type}


# ---------------------------------------------------------------------------
# Platform Admin Billing Endpoints (platform_admin ONLY)
# ---------------------------------------------------------------------------

@router.get("/admin/overview")
async def admin_billing_overview(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_platform_admin(ctx)
    db = get_database()
    await ensure_default_plans(db)
    subs = await db.subscriptions.find({}).to_list(length=5000)
    payments = await db.payments.find({}).to_list(length=5000)
    total_revenue_minor = sum(int(p.get("amount_minor") or 0) for p in payments if p.get("status") == "paid")
    failed_count = sum(1 for p in payments if p.get("status") == "failed")
    trial_count = sum(1 for s in subs if s.get("status") == "trialing")
    refund_count = sum(1 for p in payments if p.get("refund_status"))
    return {
        "total_subscriptions": len(subs),
        "trialing_subscriptions": trial_count,
        "total_payments": len(payments),
        "failed_payments": failed_count,
        "refund_records": refund_count,
        "total_revenue_minor": total_revenue_minor,
        "currency": "INR",
    }


@router.post("/admin/plans", status_code=status.HTTP_201_CREATED)
async def admin_create_plan(
    req: PlanCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    pid = req.plan_id.strip().lower()
    if not _PLAN_ID_RE.match(pid):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid plan_id.")
    db = get_database()
    if await db.subscription_plans.find_one({"plan_id": pid}):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Plan already exists.")
    now = datetime.now(timezone.utc)
    doc = {
        "plan_id": pid,
        "name": req.name.strip(),
        "description": (req.description or "").strip(),
        "monthly_price_minor": int(req.monthly_price_minor),
        "currency": req.currency.upper(),
        "is_active": bool(req.is_active),
        "is_public": bool(req.is_public),
        "limits": dict(req.limits or {}),
        "entitlements": dict(req.entitlements or {}),
        "created_at": now,
        "updated_at": now,
    }
    await db.subscription_plans.insert_one(doc)
    await record_billing_audit(db, tenant_id="platform", action="plan_created", actor_user_id=ctx.user_id, metadata={"plan_id": pid})
    return serialize_plan(doc)


@router.patch("/admin/plans/{plan_id}")
async def admin_update_plan(
    plan_id: str,
    req: PlanUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    pid = plan_id.strip().lower()
    db = get_database()
    existing = await db.subscription_plans.find_one({"plan_id": pid})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found.")
    updates = {"updated_at": datetime.now(timezone.utc)}
    for field in ("name", "description", "monthly_price_minor", "is_active", "is_public", "limits", "entitlements"):
        val = getattr(req, field, None)
        if val is not None:
            updates[field] = val
    await db.subscription_plans.update_one({"plan_id": pid}, {"$set": updates})
    await record_billing_audit(db, tenant_id="platform", action="plan_updated", actor_user_id=ctx.user_id, metadata={"plan_id": pid})
    updated = await db.subscription_plans.find_one({"plan_id": pid})
    return serialize_plan(updated)


@router.get("/admin/subscriptions")
async def admin_list_subscriptions(
    status_filter: Optional[str] = Query(None, alias="status"),
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    db = get_database()
    q = {"status": status_filter.strip().lower()} if status_filter else {}
    rows = await db.subscriptions.find(q).sort("updated_at", -1).to_list(length=500)
    return {"subscriptions": [serialize_subscription(r, r.get("status", "active")) for r in rows]}


@router.post("/admin/tenants/{tenant_id}/assign-plan")
async def admin_assign_tenant_plan(
    tenant_id: str,
    req: AssignPlanRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    tid = tenant_id.strip().lower()
    pid = req.plan_id.strip().lower()
    new_status = req.status.strip().lower()
    if new_status not in SUBSCRIPTION_STATUSES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid subscription status.")
    db = get_database()
    await ensure_default_plans(db)
    tenant_doc = await db.tenants.find_one({"tenant_id": tid})
    if not tenant_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
    plan_doc = await db.subscription_plans.find_one({"plan_id": pid})
    if not plan_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found.")

    now = datetime.now(timezone.utc)
    trial_ends = now + timedelta(days=req.trial_days) if req.trial_days else None
    grace_ends = now + timedelta(days=req.grace_days) if req.grace_days else None
    existing = await db.subscriptions.find_one({"tenant_id": tid})
    sub_id = existing.get("subscription_id") if existing else f"sub_{uuid.uuid4().hex}"
    sub_doc = {
        "subscription_id": sub_id,
        "tenant_id": tid,
        "plan_id": pid,
        "status": new_status,
        "current_period_start": now,
        "current_period_end": now + timedelta(days=30),
        "trial_ends_at": trial_ends,
        "grace_ends_at": grace_ends,
        "cancel_at_period_end": new_status == "canceled",
        "canceled_at": now if new_status == "canceled" else None,
        "updated_at": now,
    }
    if existing:
        await db.subscriptions.update_one({"tenant_id": tid}, {"$set": sub_doc})
    else:
        sub_doc["created_at"] = now
        await db.subscriptions.insert_one(sub_doc)
    await record_billing_audit(
        db,
        tenant_id=tid,
        action="plan_assigned",
        actor_user_id=ctx.user_id,
        metadata={"plan_id": pid, "status": new_status},
    )
    return serialize_subscription(sub_doc, new_status)


@router.get("/admin/payments")
async def admin_list_payments(
    status_filter: Optional[str] = Query(None, alias="status"),
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    db = get_database()
    q = {"status": status_filter.strip().lower()} if status_filter else {}
    rows = await db.payments.find(q).sort("created_at", -1).to_list(length=500)
    return {"payments": [serialize_payment(r) for r in rows]}


@router.post("/admin/payments/{payment_id}/refund")
async def admin_record_refund(
    payment_id: str,
    req: RefundPaymentRequest,
    ctx: TenantContext = Depends(get_current_tenant_context_dep),
):
    require_platform_admin(ctx)
    db = get_database()
    payment = await db.payments.find_one({"payment_id": payment_id})
    if not payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found.")
    if payment.get("status") != "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only paid payments can be refunded.")
    paid_amount = int(payment.get("amount_minor") or 0)
    existing_refunded = int(payment.get("refunded_amount_minor") or 0)
    amount = int(req.amount_minor) if req.amount_minor is not None else max(paid_amount - existing_refunded, 0)
    if amount <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Refund amount must be positive.")
    total_refunded = existing_refunded + amount
    if total_refunded > paid_amount:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cumulative refund exceeds paid amount.")
    refund_status = "full" if total_refunded == paid_amount else "partial"
    now = datetime.now(timezone.utc)
    await db.payments.update_one(
        {"payment_id": payment_id},
        {
            "$set": {
                "refund_status": refund_status,
                "refunded_amount_minor": total_refunded,
                "refund_reason": (req.reason or "").strip(),
                "refunded_at": now,
                "updated_at": now,
            }
        },
    )
    await record_billing_audit(
        db,
        tenant_id=payment["tenant_id"],
        action="refund_recorded",
        actor_user_id=ctx.user_id,
        metadata={
            "payment_id": payment_id,
            "refund_status": refund_status,
            "amount_minor": amount,
            "total_refunded_minor": total_refunded,
        },
    )
    updated = await db.payments.find_one({"payment_id": payment_id})
    return serialize_payment(updated)


@router.get("/admin/invoices")
async def admin_list_invoices(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_platform_admin(ctx)
    db = get_database()
    rows = await db.invoices.find({}).sort("created_at", -1).to_list(length=500)
    return {"invoices": [serialize_invoice(r) for r in rows]}


@router.get("/admin/audit")
async def admin_list_billing_audit(ctx: TenantContext = Depends(get_current_tenant_context_dep)):
    require_platform_admin(ctx)
    db = get_database()
    rows = await db.billing_audit.find({}).sort("timestamp", -1).to_list(length=200)
    return {
        "events": [
            {
                "tenant_id": r.get("tenant_id"),
                "action": r.get("action"),
                "actor_user_id": r.get("actor_user_id"),
                "metadata": r.get("metadata") or {},
                "timestamp": r.get("timestamp").isoformat() if isinstance(r.get("timestamp"), datetime) else r.get("timestamp"),
            }
            for r in rows
        ]
    }
