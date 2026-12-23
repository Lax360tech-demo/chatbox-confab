import copy
from datetime import datetime, timedelta, timezone
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import developer as dev_api
from app.api import v1 as v1_api
from app.core import api_keys, security, webhooks
from app.core.rate_limit import rate_limiter
from app.core.tenant import DEFAULT_TENANT_ID, TenantContext, build_default_tenant_doc
from app.schemas.developer import (
    ApiKeyCreateRequest,
    V1ContactCreateRequest,
    V1ConversationCreateRequest,
    V1MessageCreateRequest,
    V1RealtimeTokenRequest,
    V1UserCreateRequest,
    V1UserUpdateRequest,
    WebhookCreateRequest,
)
from app.sockets import socket_manager


class _Col:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]

    def _match_clause(self, doc, key, val):
        if key == "$or":
            return any(self._matches(doc, s) for s in val)
        if key == "$and":
            return all(self._matches(doc, s) for s in val)
        if isinstance(val, dict):
            dval = doc.get(key)
            if "$exists" in val:
                return (key in doc) == bool(val["$exists"])
            if "$ne" in val:
                return dval != val["$ne"]
            if "$in" in val:
                return dval in val["$in"]
            if "$all" in val:
                if not isinstance(dval, list) or not all(x in dval for x in val["$all"]):
                    return False
                if "$size" in val and len(dval) != val["$size"]:
                    return False
                return True
            if "$lt" in val:
                return dval is not None and dval < val["$lt"]
            return True
        if hasattr(val, "search"):
            return doc.get(key) is not None and bool(val.search(str(doc.get(key))))
        if key == "_id":
            return str(doc.get("_id")) == str(val)
        dval = doc.get(key)
        if isinstance(dval, list) and not isinstance(val, list):
            return val in dval
        return dval == val

    def _matches(self, doc, query):
        return all(self._match_clause(doc, k, v) for k, v in (query or {}).items())

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        has_inc = any(v for k, v in projection.items() if k != "_id")
        if has_inc:
            out = {}
            if projection.get("_id", 1):
                out["_id"] = copy.deepcopy(doc.get("_id"))
            for k, v in projection.items():
                if v and k in doc:
                    out[k] = copy.deepcopy(doc[k])
            return out
        out = copy.deepcopy(doc)
        for k, v in projection.items():
            if not v:
                out.pop(k, None)
        return out

    async def find_one(self, query, projection=None):
        for d in self.docs:
            if self._matches(d, query):
                return self._project(d, projection)
        return None

    def find(self, query=None, projection=None):
        items = [self._project(d, projection) for d in self.docs if self._matches(d, query or {})]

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

    async def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if self._matches(d, query):
                self.docs.pop(i)
                return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()


class _Phase2DB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.tenants = _Col([
            build_default_tenant_doc(now),
            {
                "tenant_id": "acme",
                "slug": "acme",
                "display_name": "Acme Corp",
                "status": "active",
                "is_default": False,
                "created_at": now,
                "updated_at": now,
            },
        ])
        self.users = _Col()
        self.contacts = _Col()
        self.conversations = _Col()
        self.messages = _Col()
        self.api_keys = _Col()
        self.api_key_audit = _Col()
        self.api_usage_logs = _Col()
        self.webhooks = _Col()
        self.webhook_deliveries = _Col()


class TestPhase2DeveloperPlatform(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rate_limiter.reset()
        self.db = _Phase2DB()
        self.lax_admin_id = str(ObjectId())
        self.acme_admin_id = str(ObjectId())
        self.lax_member_id = str(ObjectId())
        self.db.users.docs.extend([
            {"_id": ObjectId(self.lax_admin_id), "tenant_id": DEFAULT_TENANT_ID, "role": "tenant_admin", "username": "laxadm", "full_name": "Lax Admin", "phone_number": "+919000000001"},
            {"_id": ObjectId(self.lax_member_id), "tenant_id": DEFAULT_TENANT_ID, "role": "member", "username": "laxmem", "full_name": "Lax Member", "phone_number": "+919000000002"},
            {"_id": ObjectId(self.acme_admin_id), "tenant_id": "acme", "role": "tenant_admin", "username": "acmeadm", "full_name": "Acme Admin", "phone_number": "+919000000003"},
        ])
        self.lax_admin_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", self.lax_admin_id, role="tenant_admin", is_default=True)
        self.lax_member_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", self.lax_member_id, role="member", is_default=True)
        self.acme_admin_ctx = TenantContext("acme", "acme", "Acme Corp", "active", self.acme_admin_id, role="tenant_admin", is_default=False)

    def tearDown(self):
        rate_limiter.reset()
        socket_manager.sid_to_user.clear()
        socket_manager.sid_to_tenant.clear()

    async def test_api_key_lifecycle_hashing_rotation_revocation_and_cross_tenant_isolation(self):
        with patch.object(dev_api, "get_database", return_value=self.db), patch.object(
            api_keys, "get_database", return_value=self.db
        ):
            # Member cannot manage API keys
            with self.assertRaises(HTTPException) as ctx_role:
                await dev_api.create_api_key(
                    ApiKeyCreateRequest(name="No", environment="development", scopes=["users:read"]),
                    ctx=self.lax_member_ctx,
                )
            self.assertEqual(ctx_role.exception.status_code, 403)

            # Tenant admin creates production key
            created = await dev_api.create_api_key(
                ApiKeyCreateRequest(
                    name="Prod Backend",
                    environment="production",
                    scopes=["users:read", "messages:write"],
                ),
                ctx=self.lax_admin_ctx,
            )
            secret = created["secret"]
            key_id = created["key_id"]
            self.assertTrue(secret.startswith("cfb_live_"))

            # Plaintext secret is NEVER stored in DB; hash only
            stored = self.db.api_keys.docs[0]
            self.assertNotIn("secret", stored)
            self.assertEqual(stored["key_hash"], api_keys.hash_api_key(secret))

            # GET/LIST never return secret or key_hash
            listed = await dev_api.list_api_keys(ctx=self.lax_admin_ctx)
            self.assertNotIn("secret", listed["keys"][0])
            self.assertNotIn("key_hash", listed["keys"][0])

            # Cross-tenant key access/rotation/revocation denied with 404
            with self.assertRaises(HTTPException) as ctx_x:
                await dev_api.get_api_key(key_id, ctx=self.acme_admin_ctx)
            self.assertEqual(ctx_x.exception.status_code, 404)
            with self.assertRaises(HTTPException):
                await dev_api.rotate_api_key(key_id, ctx=self.acme_admin_ctx)
            with self.assertRaises(HTTPException):
                await dev_api.revoke_api_key(key_id, ctx=self.acme_admin_ctx)

            # Valid authentication succeeds
            api_ctx = await api_keys.authenticate_api_key(api_key=secret)
            self.assertEqual(api_ctx.tenant_id, DEFAULT_TENANT_ID)
            self.assertTrue(api_ctx.has_scope("users:read"))
            self.assertFalse(api_ctx.has_scope("contacts:write"))

            # Rotate revokes old key and returns new key
            rotated = await dev_api.rotate_api_key(key_id, ctx=self.lax_admin_ctx)
            new_secret = rotated["secret"]
            self.assertNotEqual(new_secret, secret)
            with self.assertRaises(HTTPException) as ctx_old:
                await api_keys.authenticate_api_key(api_key=secret)
            self.assertEqual(ctx_old.exception.status_code, 401)
            new_ctx = await api_keys.authenticate_api_key(api_key=new_secret)
            self.assertEqual(new_ctx.key_id, rotated["key_id"])

            # Revoke stops new key immediately
            await dev_api.revoke_api_key(rotated["key_id"], ctx=self.lax_admin_ctx)
            with self.assertRaises(HTTPException) as ctx_rev:
                await api_keys.authenticate_api_key(api_key=new_secret)
            self.assertEqual(ctx_rev.exception.status_code, 401)

            # Audit trail recorded
            audit = await dev_api.get_api_key_audit(key_id, ctx=self.lax_admin_ctx)
            actions = {e["action"] for e in audit["events"]}
            self.assertIn("created", actions)
            self.assertIn("rotated", actions)

    async def test_expired_key_invalid_key_and_suspended_tenant_rejected(self):
        with patch.object(dev_api, "get_database", return_value=self.db), patch.object(
            api_keys, "get_database", return_value=self.db
        ):
            # Invalid format rejected
            with self.assertRaises(HTTPException):
                await api_keys.authenticate_api_key(api_key="invalid")

            # Expired key rejected
            created = await dev_api.create_api_key(
                ApiKeyCreateRequest(name="Exp", environment="development", scopes=["users:read"]),
                ctx=self.acme_admin_ctx,
            )
            self.db.api_keys.docs[0]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=10)
            with self.assertRaises(HTTPException) as ctx_exp:
                await api_keys.authenticate_api_key(api_key=created["secret"])
            self.assertEqual(ctx_exp.exception.status_code, 401)

            # Restore expiry and suspend tenant -> 403
            self.db.api_keys.docs[0]["expires_at"] = datetime.now(timezone.utc) + timedelta(days=1)
            await self.db.tenants.update_one({"tenant_id": "acme"}, {"$set": {"status": "suspended"}})
            with self.assertRaises(HTTPException) as ctx_susp:
                await api_keys.authenticate_api_key(api_key=created["secret"])
            self.assertEqual(ctx_susp.exception.status_code, 403)

    async def test_api_key_cannot_substitute_for_end_user_jwt(self):
        raw_secret, _, _ = api_keys.generate_api_key("production")
        with self.assertRaises(HTTPException) as ctx:
            await security.get_current_user_id(token=raw_secret)
        self.assertEqual(ctx.exception.status_code, 401)

    async def test_v1_users_conversations_messages_contacts_realtime_and_usage(self):
        lax_ctx = api_keys.ApiKeyContext(
            key_id="key_lax",
            tenant_id=DEFAULT_TENANT_ID,
            environment="production",
            scopes=frozenset(api_keys.VALID_API_SCOPES),
            rate_limit_per_minute=100,
            key_prefix="cfb_live_lax",
            name="Lax Full",
        )
        acme_ctx = api_keys.ApiKeyContext(
            key_id="key_acme",
            tenant_id="acme",
            environment="production",
            scopes=frozenset(api_keys.VALID_API_SCOPES),
            rate_limit_per_minute=100,
            key_prefix="cfb_live_acme",
            name="Acme Full",
        )

        with patch.object(v1_api, "get_database", return_value=self.db), patch.object(
            v1_api.sio, "emit", new_callable=AsyncMock
        ), patch.object(socket_manager, "get_database", return_value=self.db), patch.object(
            socket_manager.sio, "enter_room", new_callable=AsyncMock
        ):
            # Provision users in both tenants
            u1 = await v1_api.v1_create_user(
                V1UserCreateRequest(full_name="Dev One", username="devone", phone_number="+919876500001"),
                ctx=lax_ctx,
            )
            u2 = await v1_api.v1_create_user(
                V1UserCreateRequest(full_name="Dev Two", username="devtwo", phone_number="+919876500002"),
                ctx=lax_ctx,
            )
            self.assertNotIn("password_hash", u1)

            # Update user profile
            updated_u1 = await v1_api.v1_update_user(u1["id"], V1UserUpdateRequest(about="Builder"), ctx=lax_ctx)
            self.assertEqual(updated_u1["about"], "Builder")

            # Cross-tenant user access denied (404)
            with self.assertRaises(HTTPException) as ctx_u:
                await v1_api.v1_get_user(u1["id"], ctx=acme_ctx)
            self.assertEqual(ctx_u.exception.status_code, 404)

            # Cross-tenant conversation rejected
            with self.assertRaises(HTTPException):
                await v1_api.v1_create_conversation(
                    V1ConversationCreateRequest(participant_ids=[u1["id"], self.acme_admin_id]),
                    ctx=lax_ctx,
                )

            # Create conversation & send/list messages
            conv = await v1_api.v1_create_conversation(
                V1ConversationCreateRequest(participant_ids=[u1["id"], u2["id"]]),
                ctx=lax_ctx,
            )
            msg = await v1_api.v1_send_message(
                conv["id"],
                V1MessageCreateRequest(sender_id=u1["id"], content="Hello API v1!"),
                ctx=lax_ctx,
            )
            history = await v1_api.v1_list_messages(conv["id"], limit=50, before=None, ctx=lax_ctx)
            self.assertEqual(history["count"], 1)
            self.assertEqual(history["messages"][0]["id"], msg["id"])

            # Cross-tenant message history blocked (404)
            with self.assertRaises(HTTPException):
                await v1_api.v1_list_messages(conv["id"], limit=50, before=None, ctx=acme_ctx)

            # Contacts add/list/delete
            contact = await v1_api.v1_add_contact(
                u1["id"],
                V1ContactCreateRequest(contact_name="Dev Two", country_code="+91", mobile_number="9876500002"),
                ctx=lax_ctx,
            )
            clist = await v1_api.v1_list_contacts(u1["id"], ctx=lax_ctx)
            self.assertEqual(clist["count"], 1)
            await v1_api.v1_delete_contact(u1["id"], contact["id"], ctx=lax_ctx)
            self.assertEqual((await v1_api.v1_list_contacts(u1["id"], ctx=lax_ctx))["count"], 0)

            # Issue short-lived Socket.IO-only token: MUST be rejected on REST, accepted on Socket.IO
            tok_res = await v1_api.v1_issue_realtime_token(
                V1RealtimeTokenRequest(user_id=u1["id"], ttl_seconds=300),
                ctx=lax_ctx,
            )
            self.assertEqual(tok_res["expires_in_seconds"], 300)
            decoded_sock = security.decode_token(tok_res["socket_token"])
            self.assertEqual(decoded_sock["type"], "socket")
            self.assertNotIn("role", decoded_sock)
            with self.assertRaises(HTTPException) as ctx_rest:
                await security.get_current_user_id(token=tok_res["socket_token"])
            self.assertEqual(ctx_rest.exception.status_code, 401)
            connected = await socket_manager.connect("sid-dev-1", {}, {"token": tok_res["socket_token"]})
            self.assertIsNot(connected, False)
            self.assertEqual(socket_manager.sid_to_tenant["sid-dev-1"], DEFAULT_TENANT_ID)

            # Cross-tenant realtime token rejected
            with self.assertRaises(HTTPException):
                await v1_api.v1_issue_realtime_token(
                    V1RealtimeTokenRequest(user_id=u1["id"]),
                    ctx=acme_ctx,
                )

            # Usage tracking recorded requests strictly per tenant
            usage = await v1_api.v1_get_usage(hours=24, ctx=lax_ctx)
            self.assertGreaterEqual(usage["total_requests"], 6)
            acme_usage = await v1_api.v1_get_usage(hours=24, ctx=acme_ctx)
            self.assertEqual(acme_usage["total_requests"], 3)  # only the 3 rejected 404 probes

    async def test_webhook_hmac_signing_verification_and_crud(self):
        secret, _ = webhooks.generate_webhook_secret()
        body = b'{"event":"message.created"}'
        sig = webhooks.sign_webhook_payload(secret, 1700000000, body)
        self.assertTrue(webhooks.verify_webhook_signature(secret, sig, body, now_ts=1700000010))
        self.assertFalse(webhooks.verify_webhook_signature(secret, sig, body + b"x", now_ts=1700000010))
        self.assertFalse(webhooks.verify_webhook_signature(secret, sig, body, now_ts=1700001000))  # expired

        with patch.object(dev_api, "get_database", return_value=self.db):
            wh = await dev_api.create_webhook(
                WebhookCreateRequest(url="https://example.com/hook", events=["message.created"]),
                ctx=self.lax_admin_ctx,
            )
            self.assertTrue(wh["signing_secret"].startswith("whsec_"))
            listed = await dev_api.list_webhooks(ctx=self.lax_admin_ctx)
            self.assertNotIn("signing_secret", listed["webhooks"][0])
            # Cross-tenant delete fails 404
            with self.assertRaises(HTTPException):
                await dev_api.delete_webhook(wh["webhook_id"], ctx=self.acme_admin_ctx)


if __name__ == "__main__":
    unittest.main()
