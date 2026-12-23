"""HTTP/ASGI integration tests for Confab API client-readiness remediation.

Uses FastAPI `TestClient` with an isolated in-memory MongoDB fake (never touches production DB).
"""
from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from app.core import api_keys, webhook_dispatcher, webhooks
from app.core.rate_limit import rate_limiter
from app.core.tenant import TenantContext
from app.main import fastapi_app


def _get_nested(doc: dict, key: str):
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _matches(doc: dict, query: dict) -> bool:
    for k, v in (query or {}).items():
        if k == "$and":
            if not all(_matches(doc, sub) for sub in v):
                return False
            continue
        if k == "$or":
            if not any(_matches(doc, sub) for sub in v):
                return False
            continue
        actual = _get_nested(doc, k)
        if isinstance(v, dict):
            for op, target in v.items():
                if op == "$ne" and actual == target:
                    return False
                elif op == "$in" and actual not in target:
                    return False
                elif op == "$exists":
                    exists = k in doc if "." not in k else actual is not None
                    if bool(target) != exists:
                        return False
                elif op == "$gt":
                    if not isinstance(actual, datetime):
                        return False
                    a = actual if actual.tzinfo else actual.replace(tzinfo=timezone.utc)
                    t = target if target.tzinfo else target.replace(tzinfo=timezone.utc)
                    if not (a > t):
                        return False
                elif op == "$lte":
                    if not isinstance(actual, datetime):
                        return False
                    a = actual if actual.tzinfo else actual.replace(tzinfo=timezone.utc)
                    t = target if target.tzinfo else target.replace(tzinfo=timezone.utc)
                    if not (a <= t):
                        return False
                elif op == "$lt":
                    if not isinstance(actual, datetime):
                        return False
                    a = actual if actual.tzinfo else actual.replace(tzinfo=timezone.utc)
                    t = target if target.tzinfo else target.replace(tzinfo=timezone.utc)
                    if not (a < t):
                        return False
                elif op == "$all":
                    if not isinstance(actual, list) or not all(x in actual for x in target):
                        return False
                elif op == "$size":
                    if not isinstance(actual, list) or len(actual) != target:
                        return False
                elif op == "$regex":
                    flags = re.IGNORECASE if "i" in str(v.get("$options", "")) else 0
                    if not isinstance(actual, str) or not re.search(target, actual, flags):
                        return False
                elif op == "$options":
                    continue
        else:
            if hasattr(v, "pattern"):
                if not isinstance(actual, str) or not v.search(actual):
                    return False
            elif isinstance(actual, list) and not isinstance(v, list):
                if v not in actual:
                    return False
            elif actual != v:
                return False
    return True


def _apply_update(doc: dict, update: dict) -> bool:
    changed = False
    for k, v in (update.get("$set") or {}).items():
        doc[k] = v
        changed = True
    for k, v in (update.get("$addToSet") or {}).items():
        cur = doc.setdefault(k, [])
        if v not in cur:
            cur.append(v)
            changed = True
    for k, v in (update.get("$pull") or {}).items():
        cur = doc.get(k)
        if isinstance(cur, list):
            if isinstance(v, dict) and "$in" in v:
                drop = set(v["$in"])
                new_list = [x for x in cur if x not in drop]
            else:
                new_list = [x for x in cur if x != v]
            if len(new_list) != len(cur):
                doc[k] = new_list
                changed = True
    return changed


class _Cursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction=1):
        self._docs.sort(
            key=lambda d: d.get(field) if d.get(field) is not None else datetime.min.replace(tzinfo=timezone.utc),
            reverse=(direction < 0),
        )
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        return self._docs[:length] if length is not None else list(self._docs)


class _Col:
    def __init__(self, unique_fields=()):
        self.docs = []
        self.unique_fields = tuple(unique_fields)

    async def find_one(self, query=None, projection=None):
        for d in self.docs:
            if _matches(d, query or {}):
                return dict(d)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([dict(d) for d in self.docs if _matches(d, query or {})])

    async def insert_one(self, doc):
        for uf in self.unique_fields:
            if isinstance(uf, tuple):
                key = tuple(doc.get(f) for f in uf)
                if all(x is not None for x in key):
                    for ex in self.docs:
                        if tuple(ex.get(f) for f in uf) == key:
                            raise DuplicateKeyError(f"Duplicate key on {uf}")
            else:
                val = doc.get(uf)
                if val is not None:
                    for ex in self.docs:
                        if ex.get(uf) == val:
                            raise DuplicateKeyError(f"Duplicate key on {uf}")
        copy = dict(doc)
        copy.setdefault("_id", ObjectId())
        self.docs.append(copy)
        return SimpleNamespace(inserted_id=copy["_id"])

    async def update_one(self, query, update):
        for d in self.docs:
            if _matches(d, query):
                changed = _apply_update(d, update)
                return SimpleNamespace(matched_count=1, modified_count=1 if changed else 0)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def update_many(self, query, update):
        matched = modified = 0
        for d in self.docs:
            if _matches(d, query):
                matched += 1
                if _apply_update(d, update):
                    modified += 1
        return SimpleNamespace(matched_count=matched, modified_count=modified)

    async def find_one_and_update(self, query, update):
        for d in self.docs:
            if _matches(d, query):
                before = dict(d)
                _apply_update(d, update)
                return before
        return None

    async def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if _matches(d, query):
                self.docs.pop(i)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class _FakeDB:
    def __init__(self):
        self.tenants = _Col(unique_fields=("tenant_id",))
        self.users = _Col(unique_fields=(("tenant_id", "phone_number"), ("tenant_id", "username")))
        self.conversations = _Col()
        self.messages = _Col()
        self.contacts = _Col(unique_fields=(("tenant_id", "owner_id", "phone_number"),))
        self.groups = _Col()
        self.meetings = _Col(unique_fields=(("tenant_id", "code"),))
        self.uploads = _Col()
        self.api_keys = _Col(unique_fields=("key_id", "key_hash"))
        self.api_key_audit = _Col()
        self.api_usage_logs = _Col()
        self.webhooks = _Col(unique_fields=(("tenant_id", "webhook_id"),))
        self.webhook_jobs = _Col(unique_fields=("job_id", "idempotency_key"))
        self.webhook_deliveries = _Col()


class TestClientReadinessIntegration(unittest.TestCase):
    def setUp(self):
        rate_limiter.reset()
        self.db = _FakeDB()
        now = datetime.now(timezone.utc)
        self.db.tenants.docs.extend([
            {"tenant_id": "acme", "slug": "acme", "name": "Acme", "status": "active", "features": {"private_messaging": True, "group_messaging": True, "meetings": True}},
            {"tenant_id": "beta", "slug": "beta", "name": "Beta", "status": "active", "features": {"private_messaging": True, "group_messaging": True, "meetings": True}},
        ])

        self.acme_secret, acme_hash, acme_prefix = api_keys.generate_api_key("development")
        self.expired_secret, exp_hash, exp_prefix = api_keys.generate_api_key("development")
        self.beta_secret, beta_hash, beta_prefix = api_keys.generate_api_key("development")

        all_scopes = sorted(api_keys.VALID_API_SCOPES)
        self.db.api_keys.docs.extend([
            {
                "key_id": "key_acme",
                "tenant_id": "acme",
                "name": "Acme Main",
                "environment": "development",
                "key_prefix": acme_prefix,
                "key_hash": acme_hash,
                "scopes": all_scopes,
                "status": "active",
                "rate_limit_per_minute": 120,
                "expires_at": now + timedelta(days=30),
                "created_at": now,
            },
            {
                "key_id": "key_exp",
                "tenant_id": "acme",
                "name": "Acme Expired",
                "environment": "development",
                "key_prefix": exp_prefix,
                "key_hash": exp_hash,
                "scopes": all_scopes,
                "status": "active",
                "rate_limit_per_minute": 120,
                "expires_at": now - timedelta(hours=1),
                "created_at": now - timedelta(days=2),
            },
            {
                "key_id": "key_beta",
                "tenant_id": "beta",
                "name": "Beta Main",
                "environment": "development",
                "key_prefix": beta_prefix,
                "key_hash": beta_hash,
                "scopes": all_scopes,
                "status": "active",
                "rate_limit_per_minute": 120,
                "expires_at": now + timedelta(days=30),
                "created_at": now,
            },
        ])

        self.acme_admin_ctx = TenantContext(
            tenant_id="acme",
            slug="acme",
            display_name="Acme",
            status="active",
            user_id=str(ObjectId()),
            role="tenant_admin",
        )

    def test_http_api_key_auth_and_tenant_isolation(self):
        client = TestClient(fastapi_app)
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db):
            # Missing / invalid / expired keys
            self.assertEqual(client.get("/api/v1/users").status_code, 401)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": "cfb_test_invalid"}).status_code, 401)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.expired_secret}).status_code, 401)

            # Create users in acme
            r_u1 = client.post(
                "/api/v1/users",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={
                    "full_name": "Alice Acme",
                    "username": "alice_acme",
                    "phone_number": "+919876543210",
                    "profile_picture": "https://cdn.example.com/alice.png",
                },
            )
            self.assertEqual(r_u1.status_code, 201)
            u1_id = r_u1.json()["id"]

            r_u2 = client.post(
                "/api/v1/users",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Bob Acme", "username": "bob_acme", "phone_number": "+919876543211"},
            )
            self.assertEqual(r_u2.status_code, 201)
            u2_id = r_u2.json()["id"]

            # Bad profile_picture scheme rejected
            r_bad_pic = client.patch(
                f"/api/v1/users/{u1_id}",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"profile_picture": "javascript:alert(1)"},
            )
            self.assertEqual(r_bad_pic.status_code, 400)

            # Cross-tenant isolation: beta cannot fetch acme user
            r_cross = client.get(f"/api/v1/users/{u1_id}", headers={"X-Confab-API-Key": self.beta_secret})
            self.assertEqual(r_cross.status_code, 404)

    def test_http_conversation_message_privacy_realtime_receipts_groups_meetings_contacts(self):
        client = TestClient(fastapi_app)
        emitted = []

        async def _fake_emit(event, data, room=None):
            emitted.append((event, data, room))

        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db), \
             patch("app.api.v1.sio.emit", side_effect=_fake_emit), \
             patch("app.api.v1.get_user_sids", side_effect=lambda uid: ["sid-bob"] if uid == self._bob_id_ref else []):
            self._bob_id_ref = ""
            u1 = client.post(
                "/api/v1/users",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={
                    "full_name": "Alice",
                    "username": "alice_priv",
                    "phone_number": "+919000000001",
                    "profile_picture": "https://cdn.example.com/secret.png",
                },
            ).json()["id"]
            u2 = client.post(
                "/api/v1/users",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Bob", "username": "bob_priv", "phone_number": "+919000000002"},
            ).json()["id"]
            self._bob_id_ref = u2

            # Restrict Alice's profile_picture privacy to 'nobody'
            for d in self.db.users.docs:
                if str(d["_id"]) == u1:
                    d["privacy_settings"]["profile_picture"] = "nobody"

            # Create conversation (201), repeat call returns 200
            c1 = client.post(
                "/api/v1/conversations",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"participant_ids": [u1, u2]},
            )
            self.assertEqual(c1.status_code, 201)
            conv_id = c1.json()["id"]

            c2 = client.post(
                "/api/v1/conversations",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"participant_ids": [u1, u2]},
            )
            self.assertEqual(c2.status_code, 200)
            self.assertEqual(c2.json()["id"], conv_id)

            # Mark deleted_for on conversation to verify $pull on send
            for d in self.db.conversations.docs:
                if str(d["_id"]) == conv_id:
                    d["deleted_for"] = [u2]

            # Send message -> verify privacy filtering, delivered_to, conversation_update, message_delivered
            m_res = client.post(
                f"/api/v1/conversations/{conv_id}/messages",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"sender_id": u1, "content": "Hello Bob!", "message_type": "text"},
            )
            self.assertEqual(m_res.status_code, 201)
            msg_id = m_res.json()["id"]
            stored_msg = next(d for d in self.db.messages.docs if str(d["_id"]) == msg_id)
            self.assertEqual(stored_msg["sender_avatar"], "")
            self.assertIn(u2, stored_msg["delivered_to"])
            self.assertEqual(stored_msg["status"], "delivered")
            conv_doc = next(d for d in self.db.conversations.docs if str(d["_id"]) == conv_id)
            self.assertEqual(conv_doc["deleted_for"], [])
            event_names = [e[0] for e in emitted]
            self.assertIn("receive_message", event_names)
            self.assertIn("conversation_update", event_names)
            self.assertIn("message_delivered", event_names)

            # Inject expired disappearing message and verify it is hidden in list
            self.db.messages.docs.append({
                "_id": ObjectId(),
                "tenant_id": "acme",
                "conversation_id": conv_id,
                "sender_id": u1,
                "content": "Expired secret",
                "message_type": "text",
                "deleted_for_everyone": False,
                "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
                "created_at": datetime.now(timezone.utc) - timedelta(seconds=1),
            })
            hist = client.get(f"/api/v1/conversations/{conv_id}/messages", headers={"X-Confab-API-Key": self.acme_secret})
            self.assertEqual(hist.status_code, 200)
            self.assertEqual(hist.json()["count"], 1)
            self.assertEqual(hist.json()["messages"][0]["content"], "Hello Bob!")

            # Edit message, read receipt, delete message
            ed = client.patch(
                f"/api/v1/conversations/{conv_id}/messages/{msg_id}",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"sender_id": u1, "content": "Hello Bob (edited)"},
            )
            self.assertEqual(ed.status_code, 200)
            self.assertEqual(ed.json()["content"], "Hello Bob (edited)")

            rr = client.post(
                f"/api/v1/conversations/{conv_id}/read",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"user_id": u2},
            )
            self.assertEqual(rr.status_code, 200)

            dl = client.request(
                "DELETE",
                f"/api/v1/conversations/{conv_id}/messages/{msg_id}",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"sender_id": u1},
            )
            self.assertEqual(dl.status_code, 200)

            # Contacts: self-add blocked (400), duplicate blocked (409), uppercase ObjectId delete works (200)
            self_add = client.post(
                f"/api/v1/users/{u1}/contacts",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"contact_name": "Self", "country_code": "+91", "mobile_number": "9000000001"},
            )
            self.assertEqual(self_add.status_code, 400)

            ct1 = client.post(
                f"/api/v1/users/{u1}/contacts",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"contact_name": "Bob", "country_code": "+91", "mobile_number": "9000000002"},
            )
            self.assertEqual(ct1.status_code, 201)
            cid = ct1.json()["id"]

            ct_dup = client.post(
                f"/api/v1/users/{u1}/contacts",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"contact_name": "Bob Again", "country_code": "+91", "mobile_number": "9000000002"},
            )
            self.assertEqual(ct_dup.status_code, 409)

            ct_del = client.delete(
                f"/api/v1/users/{u1.upper()}/contacts/{cid}",
                headers={"X-Confab-API-Key": self.acme_secret},
            )
            self.assertEqual(ct_del.status_code, 200)

            # Groups & Meetings
            grp = client.post(
                "/api/v1/groups",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"group_name": "Team A", "creator_id": u1, "member_ids": [u2]},
            )
            self.assertEqual(grp.status_code, 201)
            self.assertEqual(client.get("/api/v1/groups", headers={"X-Confab-API-Key": self.acme_secret}).json()["count"], 1)

            mtg = client.post(
                "/api/v1/meetings",
                headers={"X-Confab-API-Key": self.acme_secret},
                json={"host_id": u1, "title": "Kickoff"},
            )
            self.assertEqual(mtg.status_code, 201)
            code = mtg.json()["code"]
            self.assertEqual(client.get(f"/api/v1/meetings/{code}", headers={"X-Confab-API-Key": self.acme_secret}).status_code, 200)
            self.assertEqual(client.get(f"/api/v1/meetings/{code}", headers={"X-Confab-API-Key": self.beta_secret}).status_code, 404)

    def test_expired_key_rotation_does_not_revoke_and_webhook_delivery_end_to_end(self):
        # 1. Rotate expired key returns 409 WITHOUT revoking it
        from app.api import developer as dev_api
        import asyncio

        with patch.object(dev_api, "get_database", return_value=self.db):
            with self.assertRaises(Exception) as exc_info:
                asyncio.run(dev_api.rotate_api_key("key_exp", ctx=self.acme_admin_ctx))
            self.assertEqual(getattr(exc_info.exception, "status_code", None), 409)
            exp_doc = next(d for d in self.db.api_keys.docs if d["key_id"] == "key_exp")
            self.assertEqual(exp_doc["status"], "active")
            self.assertIsNone(exp_doc.get("replaced_by_key_id"))

        # 2. Webhook secret encryption & tamper detection
        ct = webhooks.encrypt_webhook_secret("whsec_supersecret_123")
        self.assertNotIn("whsec_supersecret_123", ct)
        self.assertEqual(webhooks.decrypt_webhook_secret(ct), "whsec_supersecret_123")
        self.assertIsNone(webhooks.decrypt_webhook_secret(ct[:-2] + "AA"))

        # 3. End-to-end dispatch, idempotency, delivery, cross-tenant isolation
        async def _run_wh():
            self.db.webhooks.docs.append({
                "webhook_id": "wh_acme",
                "tenant_id": "acme",
                "url": "https://example.com/hook",
                "events": ["message.created"],
                "secret_ciphertext": ct,
                "status": "active",
            })
            c1 = await webhook_dispatcher.dispatch_webhook_event(
                self.db,
                tenant_id="acme",
                event_type="message.created",
                payload={"id": "m1"},
                event_id="evt_1",
            )
            c2 = await webhook_dispatcher.dispatch_webhook_event(
                self.db,
                tenant_id="acme",
                event_type="message.created",
                payload={"id": "m1"},
                event_id="evt_1",
            )
            # Beta event must NOT enqueue for acme webhook
            c_beta = await webhook_dispatcher.dispatch_webhook_event(
                self.db,
                tenant_id="beta",
                event_type="message.created",
                payload={"id": "m2"},
                event_id="evt_2",
            )
            self.assertEqual(c1, 1)
            self.assertEqual(c2, 0)
            self.assertEqual(c_beta, 0)

            seen_sig = {}

            async def _ok_post(url, content=None, headers=None):
                seen_sig["header"] = headers.get("X-Confab-Signature")
                seen_sig["body"] = content
                return SimpleNamespace(status_code=200)

            done = await webhook_dispatcher.process_due_webhook_jobs(self.db, http_post=_ok_post)
            self.assertEqual(done, 1)
            self.assertTrue(
                webhooks.verify_webhook_signature("whsec_supersecret_123", seen_sig["header"], seen_sig["body"])
            )
            self.assertEqual(self.db.webhook_jobs.docs[0]["status"], "delivered")

        asyncio.run(_run_wh())
