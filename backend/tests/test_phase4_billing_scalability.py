import copy
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import billing as billing_api
from app.core import billing as billing_core
from app.core import rate_limit_backend, webhook_dispatcher
from app.core.tenant import DEFAULT_TENANT_ID, TenantContext, build_default_tenant_doc
from app.schemas.billing import (
    AssignPlanRequest,
    CheckoutRequest,
    PlanCreateRequest,
    PlanUpdateRequest,
    RefundPaymentRequest,
    VerifyPaymentRequest,
)


class _Col:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]

    def _matches(self, doc, query):
        for k, v in (query or {}).items():
            if k == "$or":
                if not any(self._matches(doc, s) for s in v):
                    return False
                continue
            if k == "$and":
                if not all(self._matches(doc, s) for s in v):
                    return False
                continue
            dval = doc.get(k)
            if isinstance(v, dict):
                if "$exists" in v and ((k in doc) != bool(v["$exists"])):
                    return False
                if "$ne" in v and dval == v["$ne"]:
                    return False
            elif dval != v:
                return False
        return True

    async def find_one(self, query, projection=None):
        for d in self.docs:
            if self._matches(d, query):
                return copy.deepcopy(d)
        return None

    def find(self, query=None, projection=None):
        items = [copy.deepcopy(d) for d in self.docs if self._matches(d, query or {})]

        class _Cursor:
            def __init__(self, rows):
                self._rows = rows

            def sort(self, field, direction=1):
                return self

            def limit(self, n):
                self._rows = self._rows[:n]
                return self

            async def to_list(self, length=1000):
                return self._rows[:length]

        return _Cursor(items)

    async def insert_one(self, doc):
        entry = copy.deepcopy(doc)
        entry.setdefault("_id", ObjectId())
        self.docs.append(entry)
        return type("Res", (), {"inserted_id": entry["_id"]})()

    async def update_one(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()

    async def find_one_and_update(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                before = copy.deepcopy(d)
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                return before
        return None


class _Phase4DB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.tenants = _Col([
            build_default_tenant_doc(now),
            {**build_default_tenant_doc(now), "tenant_id": "acme", "slug": "acme", "display_name": "Acme", "is_default": False},
        ])
        self.users = _Col([
            {"_id": ObjectId(), "tenant_id": "acme", "username": "a1"},
            {"_id": ObjectId(), "tenant_id": "acme", "username": "a2"},
        ])
        self.uploads = _Col([
            {"_id": ObjectId(), "tenant_id": "acme", "file_size": 2 * 1024 * 1024},
        ])
        self.api_usage_logs = _Col([
            {"tenant_id": "acme", "timestamp": now},
            {"tenant_id": "acme", "timestamp": now},
        ])
        self.subscription_plans = _Col()
        self.subscriptions = _Col()
        self.payments = _Col()
        self.invoices = _Col()
        self.billing_webhook_events = _Col()
        self.billing_audit = _Col()
        self.webhook_jobs = _Col()
        self.webhook_deliveries = _Col()


class TestPhase4BillingScalability(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _Phase4DB()
        self.platform_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", "plat1", role="platform_admin", is_default=True)
        self.acme_admin_ctx = TenantContext("acme", "acme", "Acme", "active", "acme_adm", role="tenant_admin", is_default=False)
        self.lax_admin_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", "lax_adm", role="tenant_admin", is_default=True)

    async def test_plan_management_and_rbac(self):
        with patch.object(billing_api, "get_database", return_value=self.db):
            # Tenant admin cannot create/update plans or view platform overview
            with self.assertRaises(HTTPException) as ctx1:
                await billing_api.admin_billing_overview(ctx=self.acme_admin_ctx)
            self.assertEqual(ctx1.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx2:
                await billing_api.admin_create_plan(PlanCreateRequest(plan_id="custom", name="Custom"), ctx=self.acme_admin_ctx)
            self.assertEqual(ctx2.exception.status_code, 403)

            # Platform admin creates & updates plan
            created = await billing_api.admin_create_plan(
                PlanCreateRequest(plan_id="growth", name="Growth", monthly_price_minor=399900, limits={"max_users": 100}),
                ctx=self.platform_ctx,
            )
            self.assertEqual(created["plan_id"], "growth")
            updated = await billing_api.admin_update_plan(
                "growth",
                PlanUpdateRequest(name="Growth Plus"),
                ctx=self.platform_ctx,
            )
            self.assertEqual(updated["name"], "Growth Plus")

    async def test_checkout_signature_verification_invoice_isolation_refund_and_cancel(self):
        key_secret = "rzp_test_secret_123456"
        with patch.object(billing_api, "get_database", return_value=self.db), patch.dict(
            "os.environ", {"RAZORPAY_KEY_ID": "rzp_test_id", "RAZORPAY_KEY_SECRET": key_secret}
        ):
            checkout = await billing_api.initiate_checkout(
                CheckoutRequest(plan_id="starter", provider="razorpay"),
                ctx=self.acme_admin_ctx,
            )
            order_id = checkout["order"]["order_id"]

            # Invalid signature rejected (400), subscription NOT activated, and order stays pending for retry
            with self.assertRaises(HTTPException) as ctx_bad:
                await billing_api.verify_payment(
                    VerifyPaymentRequest(order_id=order_id, payment_id="pay_ext_1", signature="bad_sig_value"),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_bad.exception.status_code, 400)
            self.assertEqual(self.db.subscriptions.docs, [])
            self.assertEqual(self.db.payments.docs[0]["status"], "pending")

            # Valid signature succeeds on the pending order
            valid_sig = hmac.new(key_secret.encode(), f"{order_id}|pay_ext_1".encode(), hashlib.sha256).hexdigest()
            ver = await billing_api.verify_payment(
                VerifyPaymentRequest(order_id=order_id, payment_id="pay_ext_1", signature=valid_sig),
                ctx=self.acme_admin_ctx,
            )
            self.assertTrue(ver["success"])
            inv_id = ver["invoice"]["invoice_id"]

            # Replay rejected (409)
            with self.assertRaises(HTTPException) as ctx_rep:
                await billing_api.verify_payment(
                    VerifyPaymentRequest(order_id=order_id, payment_id="pay_ext_1", signature=valid_sig),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_rep.exception.status_code, 409)

            # Cross-tenant invoice access blocked (404)
            with self.assertRaises(HTTPException) as ctx_inv:
                await billing_api.get_tenant_invoice(inv_id, ctx=self.lax_admin_ctx)
            self.assertEqual(ctx_inv.exception.status_code, 404)

            # Refund recorded by platform admin
            pay_id = self.db.payments.docs[0]["payment_id"]
            refunded = await billing_api.admin_record_refund(
                pay_id,
                RefundPaymentRequest(reason="Customer request"),
                ctx=self.platform_ctx,
            )
            self.assertEqual(refunded["refund_status"], "full")

            # Cancellation preserves data
            canceled = await billing_api.cancel_subscription(ctx=self.acme_admin_ctx)
            self.assertTrue(canceled["data_retained"])
            self.assertEqual(canceled["status"], "canceled")

    async def test_razorpay_webhook_signature_and_idempotency(self):
        wh_secret = "wh_secret_abcdef"
        body = json.dumps({"event": "payment.failed", "id": "evt_1", "payload": {}}).encode("utf-8")
        good_sig = hmac.new(wh_secret.encode(), body, hashlib.sha256).hexdigest()

        async def _make_req(sig, event_id="evt_1"):
            class _Req:
                headers = {"x-razorpay-signature": sig, "x-razorpay-event-id": event_id}

                async def body(self_inner):
                    return body
            return _Req()

        with patch.object(billing_api, "get_database", return_value=self.db), patch.dict(
            "os.environ", {"RAZORPAY_WEBHOOK_SECRET": wh_secret}
        ):
            with self.assertRaises(HTTPException) as ctx_bad:
                await billing_api.razorpay_webhook(await _make_req("invalid"))
            self.assertEqual(ctx_bad.exception.status_code, 401)

            r1 = await billing_api.razorpay_webhook(await _make_req(good_sig))
            self.assertFalse(r1["duplicate"])
            r2 = await billing_api.razorpay_webhook(await _make_req(good_sig))
            self.assertTrue(r2["duplicate"])

            # Free/zero-priced plan checkout rejected (400)
            with self.assertRaises(HTTPException) as ctx_free:
                await billing_api.initiate_checkout(
                    CheckoutRequest(plan_id="free", provider="razorpay"),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_free.exception.status_code, 400)

            # Payment captured webhook activates subscription idempotently
            cap_body = json.dumps({
                "event": "payment.captured",
                "id": "evt_cap_1",
                "payload": {"payment": {"entity": {"order_id": "order_wh_cap", "id": "pay_wh_cap"}}},
            }).encode("utf-8")
            cap_sig = hmac.new(wh_secret.encode(), cap_body, hashlib.sha256).hexdigest()
            await self.db.payments.insert_one({
                "payment_id": "pay_local_cap",
                "tenant_id": "lax360",
                "plan_id": "starter",
                "amount_minor": 199900,
                "currency": "INR",
                "status": "pending",
                "provider": "razorpay",
                "provider_order_id": "order_wh_cap",
            })

            class _CapReq:
                headers = {"x-razorpay-signature": cap_sig, "x-razorpay-event-id": "evt_cap_1"}

                async def body(self_inner):
                    return cap_body

            r_cap = await billing_api.razorpay_webhook(_CapReq())
            self.assertFalse(r_cap["duplicate"])
            lax_sub = await self.db.subscriptions.find_one({"tenant_id": "lax360"})
            self.assertIsNotNone(lax_sub)
            self.assertEqual(lax_sub["plan_id"], "starter")

            # Check unknown metric raises ValueError (fail-closed)
            with self.assertRaises(ValueError):
                await billing_core.enforce_quota(self.db, "acme", "nonexistent_metric")

    async def test_trial_expiry_grace_period_and_quota_enforcement(self):
        with patch.object(billing_api, "get_database", return_value=self.db):
            # Assign expired trial with active grace period
            await billing_api.admin_assign_tenant_plan(
                "acme",
                AssignPlanRequest(plan_id="free", status="trialing", trial_days=1, grace_days=7),
                ctx=self.platform_ctx,
            )
            self.db.subscriptions.docs[0]["trial_ends_at"] = datetime.now(timezone.utc) - timedelta(hours=2)
            self.db.subscriptions.docs[0]["grace_ends_at"] = datetime.now(timezone.utc) + timedelta(days=2)
            info = await billing_core.get_tenant_subscription_and_plan(self.db, "acme")
            self.assertEqual(info["effective_status"], "grace_period")

            # Past grace period -> expired and falls back to Free plan limits
            self.db.subscriptions.docs[0]["grace_ends_at"] = datetime.now(timezone.utc) - timedelta(hours=1)
            info2 = await billing_core.get_tenant_subscription_and_plan(self.db, "acme")
            self.assertEqual(info2["effective_status"], "expired")
            self.assertEqual(info2["plan"]["plan_id"], "free")

            # Quota snapshot & enforcement
            snap = await billing_core.get_tenant_quota_snapshot(self.db, "acme")
            self.assertEqual(snap["metrics"]["users"]["used"], 2)
            self.assertEqual(snap["metrics"]["monthly_api_requests"]["used"], 2)
            self.assertEqual(snap["metrics"]["storage_mb"]["used"], 2.0)

            await self.db.subscription_plans.update_one({"plan_id": "free"}, {"$set": {"limits": {"max_users": 2, "monthly_api_requests": 5000, "storage_limit_mb": 250}}})
            with self.assertRaises(HTTPException) as ctx_q:
                await billing_core.enforce_quota(self.db, "acme", "users")
            self.assertEqual(ctx_q.exception.status_code, 429)

    async def test_webhook_dispatcher_retries_exponential_backoff_and_dead_letter(self):
        job = await webhook_dispatcher.enqueue_webhook_job(
            self.db,
            tenant_id="acme",
            webhook_id="wh_1",
            url="https://example.com/hook",
            event_type="message.created",
            payload={"id": "m1"},
            max_retries=2,
        )

        async def _fail_post(*args, **kwargs):
            return SimpleNamespace(status_code=500)

        r1 = await webhook_dispatcher.process_webhook_job(self.db, job, signing_secret="whsec_test", http_post=_fail_post)
        self.assertEqual(r1["status"], "retrying")
        job_after_1 = self.db.webhook_jobs.docs[0]
        r2 = await webhook_dispatcher.process_webhook_job(self.db, job_after_1, signing_secret="whsec_test", http_post=_fail_post)
        self.assertEqual(r2["status"], "dead_letter")

        # Succeeding delivery
        job2 = await webhook_dispatcher.enqueue_webhook_job(
            self.db,
            tenant_id="acme",
            webhook_id="wh_1",
            url="https://example.com/hook",
            event_type="message.created",
            payload={"id": "m2"},
            max_retries=2,
        )

        async def _ok_post(*args, **kwargs):
            return SimpleNamespace(status_code=200)

        r_ok = await webhook_dispatcher.process_webhook_job(self.db, job2, signing_secret="whsec_test", http_post=_ok_post)
        self.assertEqual(r_ok["status"], "delivered")

    def test_rate_limit_backend_abstraction(self):
        backend = rate_limit_backend.get_rate_limit_backend()
        self.assertEqual(backend.name, "in_memory")
        allowed, _ = backend.check("phase4:test:key", limit=2, window_seconds=60)
        self.assertTrue(allowed)


if __name__ == "__main__":
    unittest.main()
