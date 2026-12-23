import copy
from datetime import datetime, timezone
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import conversations as conv_api
from app.api import groups as groups_api
from app.api import polls as polls_api
from app.api import tenants as tenants_api
from app.core import branding as branding_mod
from app.core.tenant import DEFAULT_TENANT_ID, TenantContext, build_default_tenant_doc
from app.schemas.conversation import ConversationCreateRequest
from app.schemas.group import GroupCreateRequest
from app.schemas.tenant import (
    TenantBrandingSchema,
    TenantChatConfigSchema,
    TenantCustomDomainRequest,
    TenantThemeConfigSchema,
    TenantUpdateRequest,
)


class _Col:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]

    def _match_clause(self, doc, key, val):
        if key == "$or":
            return any(self._matches(doc, s) for s in val)
        if key == "$and":
            return all(self._matches(doc, s) for s in val)
        if "." in key:
            cur = doc
            for part in key.split("."):
                if not isinstance(cur, dict):
                    return False
                cur = cur.get(part)
            if isinstance(val, dict) and "$ne" in val:
                return cur != val["$ne"]
            return cur == val
        if isinstance(val, dict):
            dval = doc.get(key)
            if "$exists" in val:
                return (key in doc) == bool(val["$exists"])
            if "$ne" in val:
                return dval != val["$ne"]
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

    async def update_one(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()


class _Phase3DB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.tenants = _Col([
            build_default_tenant_doc(now),
            {
                **build_default_tenant_doc(now),
                "tenant_id": "acme",
                "slug": "acme",
                "display_name": "Acme Corp",
                "is_default": False,
                "features": {
                    **branding_mod.DEFAULT_TENANT_FEATURES,
                    "group_messaging": False,
                    "groups": False,
                    "polls": False,
                },
            },
        ])
        self.users = _Col([
            {"_id": ObjectId(), "tenant_id": "acme", "username": "acme_adm", "full_name": "Acme Admin", "role": "tenant_admin"},
            {"_id": ObjectId(), "tenant_id": "acme", "username": "acme_mem", "full_name": "Acme Member", "role": "member"},
            {"_id": ObjectId(), "tenant_id": DEFAULT_TENANT_ID, "username": "lax_mem", "full_name": "Lax User", "role": "member"},
        ])
        self.tenant_audit = _Col()
        self.conversations = _Col()
        self.groups = _Col()
        self.polls = _Col()


class TestPhase3WhiteLabel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _Phase3DB()
        self.acme_admin_id = str(self.db.users.docs[0]["_id"])
        self.acme_member_id = str(self.db.users.docs[1]["_id"])
        self.acme_admin_ctx = TenantContext("acme", "acme", "Acme Corp", "active", self.acme_admin_id, role="tenant_admin")
        self.acme_member_ctx = TenantContext("acme", "acme", "Acme Corp", "active", self.acme_member_id, role="member")
        self.platform_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", str(self.db.users.docs[2]["_id"]), role="platform_admin", is_default=True)

    async def test_branding_theme_and_chat_config_isolation_and_audit(self):
        with patch.object(tenants_api, "get_database", return_value=self.db):
            updated = await tenants_api.update_tenant(
                "acme",
                TenantUpdateRequest(
                    branding=TenantBrandingSchema(
                        app_name="Acme Chat",
                        company_name="Acme Inc.",
                        primary_color="#123456",
                        font_family="Inter",
                        logo_url="https://cdn.acme.example/logo.png",
                    ),
                    theme_config=TenantThemeConfigSchema(
                        default_theme="custom",
                        allow_user_override=False,
                        custom_tokens={"accent": "#ff5500"},
                    ),
                    chat_config=TenantChatConfigSchema(
                        sidebar_layout="compact",
                        bubble_style="sharp",
                        show_online_indicators=False,
                    ),
                ),
                ctx=self.acme_admin_ctx,
            )
            self.assertEqual(updated["branding"]["app_name"], "Acme Chat")
            self.assertEqual(updated["branding"]["primary_color"], "#123456")
            self.assertEqual(updated["theme_config"]["default_theme"], "custom")
            self.assertEqual(updated["theme_config"]["custom_tokens"]["accent"], "#ff5500")
            self.assertEqual(updated["chat_config"]["sidebar_layout"], "compact")

            # Default LAX360 tenant branding must remain completely untouched
            lax = await tenants_api.get_tenant(DEFAULT_TENANT_ID, ctx=self.platform_ctx)
            self.assertEqual(lax["branding"]["app_name"], "LAX360 MEETINGS")
            self.assertEqual(lax["theme_config"]["default_theme"], "bw")

            # Cross-tenant branding modification rejected
            with self.assertRaises(HTTPException):
                await tenants_api.update_tenant(
                    DEFAULT_TENANT_ID,
                    TenantUpdateRequest(branding=TenantBrandingSchema(app_name="Hijack")),
                    ctx=self.acme_admin_ctx,
                )

            # Audit log captured change
            audit = await tenants_api.get_tenant_audit_log("acme", ctx=self.acme_admin_ctx)
            self.assertEqual(len(audit["events"]), 1)
            self.assertEqual(audit["events"][0]["action"], "config_updated")

    def test_branding_validators_reject_css_js_and_unsafe_urls(self):
        with self.assertRaises(HTTPException):
            branding_mod.validate_hex_color("red; background:url(javascript:alert(1))")
        with self.assertRaises(HTTPException):
            branding_mod.validate_safe_asset_url("javascript:alert(1)")
        with self.assertRaises(HTTPException):
            branding_mod.validate_font_family("Comic Sans MS; } body {")
        with self.assertRaises(HTTPException):
            branding_mod.validate_custom_domain("127.0.0.1")
        with self.assertRaises(HTTPException):
            branding_mod.validate_custom_domain("https://evil.example")
        self.assertEqual(branding_mod.validate_custom_domain("chat.acme.com"), "chat.acme.com")

    async def test_server_side_feature_enforcement(self):
        with patch.object(groups_api, "get_database", return_value=self.db), patch.object(
            conv_api, "get_database", return_value=self.db
        ):
            with self.assertRaises(HTTPException) as ctx_grp:
                await groups_api.create_group(
                    GroupCreateRequest(group_name="Blocked", member_ids=[self.acme_member_id]),
                    current_user_id=self.acme_admin_id,
                )
            self.assertEqual(ctx_grp.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_conv:
                await conv_api.create_or_get_conversation(
                    ConversationCreateRequest(type="group", group_id=str(ObjectId())),
                    current_user_id=self.acme_admin_id,
                )
            self.assertEqual(ctx_conv.exception.status_code, 403)

    async def test_custom_domain_requires_verification_and_prevents_takeover(self):
        with patch.object(tenants_api, "get_database", return_value=self.db):
            req_res = await tenants_api.request_custom_domain(
                "acme",
                TenantCustomDomainRequest(domain="chat.acme.com"),
                ctx=self.acme_admin_ctx,
            )
            self.assertFalse(req_res["verified"])
            self.assertEqual(req_res["status"], "pending_verification")

            # Unverified domain MUST NOT resolve publicly
            with self.assertRaises(HTTPException) as ctx_unv:
                await tenants_api.resolve_public_tenant_by_domain("chat.acme.com")
            self.assertEqual(ctx_unv.exception.status_code, 404)

            # Another tenant cannot claim the same domain
            with self.assertRaises(HTTPException) as ctx_dup:
                await tenants_api.request_custom_domain(
                    DEFAULT_TENANT_ID,
                    TenantCustomDomainRequest(domain="chat.acme.com"),
                    ctx=self.platform_ctx,
                )
            self.assertEqual(ctx_dup.exception.status_code, 409)

            # Once explicitly verified in DB, domain resolves safely
            self.db.tenants.docs[1]["custom_domain"]["verified"] = True
            resolved = await tenants_api.resolve_public_tenant_by_domain("chat.acme.com")
            self.assertEqual(resolved["tenant_id"], "acme")

    async def test_tenant_user_directory_isolation_and_permissions(self):
        with patch.object(tenants_api, "get_database", return_value=self.db):
            # Member denied
            with self.assertRaises(HTTPException):
                await tenants_api.list_tenant_users("acme", ctx=self.acme_member_ctx)
            # Tenant admin sees ONLY acme users
            res = await tenants_api.list_tenant_users("acme", ctx=self.acme_admin_ctx)
            self.assertEqual(res["count"], 2)
            # Cross-tenant user directory denied
            with self.assertRaises(HTTPException):
                await tenants_api.list_tenant_users(DEFAULT_TENANT_ID, ctx=self.acme_admin_ctx)


if __name__ == "__main__":
    unittest.main()
