import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import billing as billing_api
from app.api import developer as dev_api
from app.api import tenants as tenants_api
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    VALID_ROLES,
    TenantContext,
    get_user_role,
    require_api_key_manager,
    require_platform_admin,
    require_tenant_admin,
)
from app.schemas.developer import ApiKeyCreateRequest, WebhookCreateRequest
from app.schemas.tenant import TenantCustomDomainRequest, TenantUpdateRequest


class _Col:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]

    def _match_clause(self, doc, key, val):
        if key == "$or":
            return any(self._matches(doc, sub) for sub in val)
        if key == "$and":
            return all(self._matches(doc, sub) for sub in val)
        if isinstance(val, dict):
            dval = doc.get(key)
            if "$exists" in val:
                return (key in doc) == bool(val["$exists"])
            if "$ne" in val:
                return dval != val["$ne"]
            if "$gt" in val:
                return dval is not None and dval > val["$gt"]
            return True
        if key == "_id":
            return str(doc.get("_id")) == str(val)
        return doc.get(key) == val

    def _matches(self, doc, query):
        return all(self._match_clause(doc, k, v) for k, v in (query or {}).items())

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

    async def find_one_and_update(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                before = copy.deepcopy(d)
                for k, v in (update.get("$set") or {}).items():
                    d[k] = copy.deepcopy(v)
                return before
        return None

    async def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if self._matches(d, query):
                self.docs.pop(i)
                return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()


class _FakeDB:
    def __init__(self):
        self.api_keys = _Col()
        self.api_key_audit = _Col()
        self.api_usage = _Col()
        self.webhooks = _Col()
        self.webhook_deliveries = _Col()
        self.tenants = _Col(
            [
                {"tenant_id": DEFAULT_TENANT_ID, "slug": DEFAULT_TENANT_ID, "display_name": "LAX360", "status": "active"},
                {"tenant_id": "acme", "slug": "acme", "display_name": "Acme", "status": "active"},
            ]
        )
        self.users = _Col()


def _ctx(role: str, tenant_id: str = DEFAULT_TENANT_ID, user_id: str = "u1") -> TenantContext:
    return TenantContext(
        tenant_id=tenant_id,
        slug=tenant_id,
        display_name=tenant_id.upper(),
        status="active",
        user_id=user_id,
        role=role,
        is_default=(tenant_id == DEFAULT_TENANT_ID),
    )


class TestApiKeyManagerRole(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _FakeDB()
        self.member_ctx = _ctx("member", user_id="u_member")
        self.mgr_ctx = _ctx("api_key_manager", user_id="u_mgr")
        self.other_tenant_mgr_ctx = _ctx("api_key_manager", tenant_id="acme", user_id="u_acme_mgr")
        self.tenant_admin_ctx = _ctx("tenant_admin", user_id="u_tadmin")
        self.platform_admin_ctx = _ctx("platform_admin", user_id="u_padmin")

    def test_valid_roles_and_context_properties(self):
        self.assertIn("api_key_manager", VALID_ROLES)
        self.assertEqual(get_user_role({"role": "api_key_manager"}), "api_key_manager")
        self.assertEqual(get_user_role({}), "member")

        self.assertFalse(self.member_ctx.can_manage_api_keys)
        self.assertFalse(self.member_ctx.is_tenant_admin)
        self.assertFalse(self.member_ctx.is_platform_admin)

        self.assertTrue(self.mgr_ctx.can_manage_api_keys)
        self.assertFalse(self.mgr_ctx.is_tenant_admin)
        self.assertFalse(self.mgr_ctx.is_platform_admin)

        self.assertTrue(self.tenant_admin_ctx.can_manage_api_keys)
        self.assertTrue(self.tenant_admin_ctx.is_tenant_admin)
        self.assertFalse(self.tenant_admin_ctx.is_platform_admin)

        self.assertTrue(self.platform_admin_ctx.can_manage_api_keys)
        self.assertTrue(self.platform_admin_ctx.is_tenant_admin)
        self.assertTrue(self.platform_admin_ctx.is_platform_admin)

        # Direct guard checks
        self.assertIs(require_api_key_manager(self.mgr_ctx), self.mgr_ctx)
        self.assertIs(require_api_key_manager(self.tenant_admin_ctx), self.tenant_admin_ctx)
        self.assertIs(require_api_key_manager(self.platform_admin_ctx), self.platform_admin_ctx)

        with self.assertRaises(HTTPException) as cm:
            require_api_key_manager(self.member_ctx)
        self.assertEqual(cm.exception.status_code, 403)

        with self.assertRaises(HTTPException) as cm:
            require_tenant_admin(self.mgr_ctx)
        self.assertEqual(cm.exception.status_code, 403)

        with self.assertRaises(HTTPException) as cm:
            require_platform_admin(self.mgr_ctx)
        self.assertEqual(cm.exception.status_code, 403)

    async def test_api_key_manager_allowed_on_six_lifecycle_endpoints(self):
        with patch.object(dev_api, "get_database", return_value=self.db):
            # 1. GET /api/developer/scopes
            scopes_res = await dev_api.list_supported_scopes(ctx=self.mgr_ctx)
            self.assertIn("scopes", scopes_res)
            self.assertGreater(len(scopes_res["scopes"]), 0)

            # 2. POST /api/developer/keys
            created = await dev_api.create_api_key(
                ApiKeyCreateRequest(name="Integration Key", environment="development", scopes=["users:read"]),
                ctx=self.mgr_ctx,
            )
            key_id = created["key_id"]
            self.assertTrue(created["secret"].startswith("cfb_test_"))
            self.assertEqual(created["tenant_id"], DEFAULT_TENANT_ID)

            # 3. GET /api/developer/keys
            listed = await dev_api.list_api_keys(ctx=self.mgr_ctx)
            self.assertEqual([k["key_id"] for k in listed["keys"]], [key_id])

            # 4. GET /api/developer/keys/{key_id}
            fetched = await dev_api.get_api_key(key_id, ctx=self.mgr_ctx)
            self.assertEqual(fetched["key_id"], key_id)

            # 5. POST /api/developer/keys/{key_id}/rotate
            rotated = await dev_api.rotate_api_key(key_id, ctx=self.mgr_ctx)
            new_key_id = rotated["key_id"]
            self.assertNotEqual(new_key_id, key_id)
            self.assertEqual(rotated["rotated_from_key_id"], key_id)

            # 6. DELETE /api/developer/keys/{key_id}
            revoked = await dev_api.revoke_api_key(new_key_id, ctx=self.mgr_ctx)
            self.assertTrue(revoked["success"])
            self.assertEqual(revoked["status"], "revoked")

    async def test_member_denied_on_six_lifecycle_endpoints(self):
        with patch.object(dev_api, "get_database", return_value=self.db):
            calls = [
                dev_api.list_supported_scopes(ctx=self.member_ctx),
                dev_api.create_api_key(
                    ApiKeyCreateRequest(name="Denied", environment="development", scopes=["users:read"]),
                    ctx=self.member_ctx,
                ),
                dev_api.list_api_keys(ctx=self.member_ctx),
                dev_api.get_api_key("key_any", ctx=self.member_ctx),
                dev_api.rotate_api_key("key_any", ctx=self.member_ctx),
                dev_api.revoke_api_key("key_any", ctx=self.member_ctx),
            ]
            for coro in calls:
                with self.assertRaises(HTTPException) as cm:
                    await coro
                self.assertEqual(cm.exception.status_code, 403)

    async def test_tenant_isolation_for_api_key_manager(self):
        with patch.object(dev_api, "get_database", return_value=self.db):
            created = await dev_api.create_api_key(
                ApiKeyCreateRequest(name="LAX360 Only", environment="development", scopes=["users:read"]),
                ctx=self.mgr_ctx,
            )
            lax_key_id = created["key_id"]

            listed_acme = await dev_api.list_api_keys(ctx=self.other_tenant_mgr_ctx)
            self.assertEqual(listed_acme["keys"], [])

            for coro in (
                dev_api.get_api_key(lax_key_id, ctx=self.other_tenant_mgr_ctx),
                dev_api.rotate_api_key(lax_key_id, ctx=self.other_tenant_mgr_ctx),
                dev_api.revoke_api_key(lax_key_id, ctx=self.other_tenant_mgr_ctx),
            ):
                with self.assertRaises(HTTPException) as cm:
                    await coro
                self.assertEqual(cm.exception.status_code, 404)

    async def test_api_key_manager_denied_on_audit_usage_webhooks_billing_and_tenant_admin(self):
        with (
            patch.object(dev_api, "get_database", return_value=self.db),
            patch.object(billing_api, "get_database", return_value=self.db),
            patch.object(tenants_api, "get_database", return_value=self.db),
        ):
            denied_calls = [
                # Developer non-key endpoints
                dev_api.get_api_key_audit("key_any", ctx=self.mgr_ctx),
                dev_api.get_developer_usage(ctx=self.mgr_ctx),
                dev_api.create_webhook(
                    WebhookCreateRequest(url="https://example.com/hook", events=["message.created"]),
                    ctx=self.mgr_ctx,
                ),
                dev_api.list_webhooks(ctx=self.mgr_ctx),
                dev_api.delete_webhook("wh_any", ctx=self.mgr_ctx),
                dev_api.list_webhook_deliveries("wh_any", ctx=self.mgr_ctx),
                # Billing endpoints
                billing_api.get_tenant_subscription(ctx=self.mgr_ctx),
                billing_api.get_tenant_usage(ctx=self.mgr_ctx),
                billing_api.list_tenant_invoices(ctx=self.mgr_ctx),
                billing_api.list_tenant_payments(ctx=self.mgr_ctx),
                billing_api.admin_billing_overview(ctx=self.mgr_ctx),
                # Tenant admin & platform admin endpoints
                tenants_api.get_tenant(DEFAULT_TENANT_ID, ctx=self.mgr_ctx),
                tenants_api.update_tenant(
                    DEFAULT_TENANT_ID,
                    TenantUpdateRequest(display_name="Hacked"),
                    ctx=self.mgr_ctx,
                ),
                tenants_api.list_tenant_users(DEFAULT_TENANT_ID, ctx=self.mgr_ctx),
                tenants_api.get_tenant_audit_log(DEFAULT_TENANT_ID, ctx=self.mgr_ctx),
                tenants_api.request_custom_domain(
                    DEFAULT_TENANT_ID,
                    TenantCustomDomainRequest(domain="chat.example.com"),
                    ctx=self.mgr_ctx,
                ),
                tenants_api.list_tenants(ctx=self.mgr_ctx),
            ]
            for coro in denied_calls:
                with self.assertRaises(HTTPException) as cm:
                    await coro
                self.assertEqual(cm.exception.status_code, 403)

    async def test_tenant_admin_and_platform_admin_preserved(self):
        with (
            patch.object(dev_api, "get_database", return_value=self.db),
            patch.object(tenants_api, "get_database", return_value=self.db),
        ):
            for ctx in (self.tenant_admin_ctx, self.platform_admin_ctx):
                scopes_res = await dev_api.list_supported_scopes(ctx=ctx)
                self.assertIn("scopes", scopes_res)
                created = await dev_api.create_api_key(
                    ApiKeyCreateRequest(name=f"Key-{ctx.role}", environment="development", scopes=["users:read"]),
                    ctx=ctx,
                )
                key_id = created["key_id"]
                await dev_api.list_api_keys(ctx=ctx)
                await dev_api.get_api_key(key_id, ctx=ctx)
                rotated = await dev_api.rotate_api_key(key_id, ctx=ctx)
                await dev_api.revoke_api_key(rotated["key_id"], ctx=ctx)
                # Still allowed on non-key developer endpoints
                await dev_api.get_api_key_audit(key_id, ctx=ctx)
                await dev_api.list_webhooks(ctx=ctx)
                # Still allowed on tenant admin endpoints
                tenant_doc = await tenants_api.get_tenant(DEFAULT_TENANT_ID, ctx=ctx)
                self.assertEqual(tenant_doc["tenant_id"], DEFAULT_TENANT_ID)

            # tenant_admin still denied on platform_admin-only endpoint
            with self.assertRaises(HTTPException) as cm:
                await tenants_api.list_tenants(ctx=self.tenant_admin_ctx)
            self.assertEqual(cm.exception.status_code, 403)

            # platform_admin still allowed on platform_admin-only endpoint
            all_tenants = await tenants_api.list_tenants(ctx=self.platform_admin_ctx)
            self.assertIn("tenants", all_tenants)


if __name__ == "__main__":
    unittest.main()
