import copy
from datetime import datetime, timezone
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import auth as auth_api
from app.api import contacts as contacts_api
from app.api import conversations as conv_api
from app.api import groups as groups_api
from app.api import meetings as meetings_api
from app.api import messages as messages_api
from app.api import polls as polls_api
from app.api import tenants as tenants_api
from app.api import users as users_api
from app.core import security
from app.core.rate_limit import rate_limiter
from app.core.tenant import DEFAULT_TENANT_ID, TenantContext, build_default_tenant_doc
from app.schemas.auth import RegisterRequest
from app.schemas.conversation import ConversationCreateRequest
from app.schemas.group import GroupCreateRequest
from app.schemas.meeting import MeetingCreateRequest, MeetingMessageRequest
from app.schemas.message import MessageDeleteRequest, MessageEditRequest, MessageSendRequest
from app.schemas.poll import PollCreateRequest
from app.schemas.tenant import (
    TenantBootstrapAdminRequest,
    TenantFeaturesSchema,
    TenantSettingsSchema,
    TenantStatusUpdateRequest,
    TenantUpdateRequest,
)
from app.services.tenant_migration import migrate_legacy_to_default_tenant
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
                if isinstance(dval, list):
                    return any(x in val["$in"] for x in dval)
                return dval in val["$in"]
            if "$all" in val:
                if not isinstance(dval, list) or not all(x in dval for x in val["$all"]):
                    return False
                if "$size" in val and len(dval) != val["$size"]:
                    return False
                return True
            if "$gt" in val:
                return dval is not None and dval > val["$gt"]
            if "$lte" in val:
                return dval is not None and dval <= val["$lte"]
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

    async def count_documents(self, query):
        return sum(1 for d in self.docs if self._matches(d, query))

    async def insert_one(self, doc):
        entry = copy.deepcopy(doc)
        entry.setdefault("_id", ObjectId())
        self.docs.append(entry)
        return type("Res", (), {"inserted_id": entry["_id"]})()

    async def insert_many(self, docs):
        for d in docs:
            await self.insert_one(d)

    async def update_one(self, query, update, upsert=False):
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                for k, inc in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + inc
                for k, v in update.get("$addToSet", {}).items():
                    lst = d.setdefault(k, [])
                    if isinstance(v, dict) and "$each" in v:
                        for item in v["$each"]:
                            if item not in lst:
                                lst.append(item)
                    elif v not in lst:
                        lst.append(v)
                for k, v in update.get("$pull", {}).items():
                    if isinstance(d.get(k), list):
                        if isinstance(v, dict) and "$in" in v:
                            d[k] = [x for x in d[k] if x not in v["$in"]]
                        else:
                            d[k] = [x for x in d[k] if x != v]
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            new_doc = {}
            for k, v in (update.get("$set") or {}).items():
                new_doc[k] = copy.deepcopy(v)
            new_doc.setdefault("_id", ObjectId())
            self.docs.append(new_doc)
            return type("Res", (), {"matched_count": 0, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()

    async def update_many(self, query, update):
        count = 0
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                count += 1
        return type("Res", (), {"matched_count": count, "modified_count": count})()

    async def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if self._matches(d, query):
                self.docs.pop(i)
                return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not self._matches(d, query)]
        return type("Res", (), {"deleted_count": before - len(self.docs)})()


class _DB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.tenants = _Col([
            build_default_tenant_doc(now),
            {
                "tenant_id": "acme",
                "slug": "acme",
                "display_name": "Acme",
                "status": "active",
                "is_default": False,
                "branding": {"app_name": "Acme"},
                "features": {"messaging": True, "meetings": True},
                "settings": {"allow_public_registration": False, "storage_limit_mb": 1024, "max_upload_size_mb": 10, "default_theme": "bw"},
                "created_at": now,
                "updated_at": now,
            },
        ])
        self.users = _Col()
        self.contacts = _Col()
        self.conversations = _Col()
        self.messages = _Col()
        self.groups = _Col()
        self.polls = _Col()
        self.meetings = _Col()
        self.meeting_messages = _Col()
        self.notifications = _Col()
        self.categories = _Col()
        self.chat_settings = _Col()
        self.otps = _Col()
        self.refresh_tokens = _Col()
        self.uploads = _Col()


class TestMultiTenantRemediationPhase1(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rate_limiter.reset()
        self.db = _DB()
        self.lax_u1 = str(ObjectId())
        self.lax_u2 = str(ObjectId())
        self.acme_u1 = str(ObjectId())
        self.acme_admin = str(ObjectId())
        self.db.users.docs.extend([
            {"_id": ObjectId(self.lax_u1), "tenant_id": DEFAULT_TENANT_ID, "username": "lax1", "full_name": "Lax One", "phone_number": "+911111111111", "role": "member"},
            {"_id": ObjectId(self.lax_u2), "tenant_id": DEFAULT_TENANT_ID, "username": "lax2", "full_name": "Lax Two", "phone_number": "+912222222222", "role": "member"},
            {"_id": ObjectId(self.acme_u1), "tenant_id": "acme", "username": "acme1", "full_name": "Acme One", "phone_number": "+913333333333", "role": "member"},
            {"_id": ObjectId(self.acme_admin), "tenant_id": "acme", "username": "acme_adm", "full_name": "Acme Admin", "phone_number": "+914444444444", "role": "tenant_admin"},
        ])
        self.acme_admin_ctx = TenantContext("acme", "acme", "Acme", "active", self.acme_admin, role="tenant_admin")
        self.platform_ctx = TenantContext(DEFAULT_TENANT_ID, DEFAULT_TENANT_ID, "LAX360", "active", self.lax_u1, role="platform_admin", is_default=True)

    def tearDown(self):
        socket_manager.sid_to_user.clear()
        socket_manager.sid_to_tenant.clear()
        socket_manager.connected_users.clear()
        socket_manager.meeting_rooms.clear()
        rate_limiter.reset()

    async def test_cross_tenant_conversations_messages_groups_polls_meetings_users_blocked(self):
        with patch.object(conv_api, "get_database", return_value=self.db), patch.object(
            messages_api, "get_database", return_value=self.db
        ), patch.object(groups_api, "get_database", return_value=self.db), patch.object(
            polls_api, "get_database", return_value=self.db
        ), patch.object(meetings_api, "get_database", return_value=self.db), patch.object(
            users_api, "get_database", return_value=self.db
        ), patch.object(conv_api, "sio", create=True), patch.object(
            messages_api.sio, "emit", new_callable=AsyncMock
        ), patch.object(groups_api.sio, "emit", new_callable=AsyncMock), patch.object(
            polls_api.sio, "emit", new_callable=AsyncMock
        ), patch.object(meetings_api.sio, "emit", new_callable=AsyncMock):
            # 1. Cross-tenant private conversation creation blocked
            with self.assertRaises(HTTPException) as ctx:
                await conv_api.create_or_get_conversation(
                    ConversationCreateRequest(type="private", recipient_id=self.acme_u1),
                    current_user_id=self.lax_u1,
                )
            self.assertEqual(ctx.exception.status_code, 404)

            # 2. Same-tenant conversation stamps tenant_id
            conv = await conv_api.create_or_get_conversation(
                ConversationCreateRequest(type="private", recipient_id=self.lax_u2),
                current_user_id=self.lax_u1,
            )
            conv_id = conv["id"]
            self.assertEqual(self.db.conversations.docs[0]["tenant_id"], DEFAULT_TENANT_ID)

            # 3. Message stamped with tenant_id; cross-tenant read/edit/delete blocked
            msg = await messages_api.send_message(
                MessageSendRequest(conversation_id=conv_id, content="hello lax"),
                current_user_id=self.lax_u1,
            )
            self.assertEqual(self.db.messages.docs[0]["tenant_id"], DEFAULT_TENANT_ID)
            with self.assertRaises(HTTPException):
                await messages_api.get_messages(conv_id, current_user_id=self.acme_u1)
            with self.assertRaises(HTTPException):
                await messages_api.edit_message(msg["id"], MessageEditRequest(content="hack"), current_user_id=self.acme_u1)
            with self.assertRaises(HTTPException):
                await messages_api.delete_message(msg["id"], MessageDeleteRequest(delete_for="everyone"), current_user_id=self.acme_u1)

            # 4. Cross-tenant group creation blocked; same-tenant stamps tenant_id
            with self.assertRaises(HTTPException):
                await groups_api.create_group(
                    GroupCreateRequest(group_name="Bad", member_ids=[self.acme_u1]),
                    current_user_id=self.lax_u1,
                )
            grp = await groups_api.create_group(
                GroupCreateRequest(group_name="Lax Team", member_ids=[self.lax_u2]),
                current_user_id=self.lax_u1,
            )
            self.assertEqual(self.db.groups.docs[0]["tenant_id"], DEFAULT_TENANT_ID)
            with self.assertRaises(HTTPException):
                await groups_api.get_group(grp["id"], current_user_id=self.acme_u1)

            # 5. Poll stamped with tenant_id; cross-tenant get blocked
            poll = await polls_api.create_poll(
                PollCreateRequest(conversation_id=conv_id, question="Lunch?", options=["Pizza", "Tacos"]),
                current_user_id=self.lax_u1,
            )
            self.assertEqual(self.db.polls.docs[0]["tenant_id"], DEFAULT_TENANT_ID)
            with self.assertRaises(HTTPException):
                await polls_api.get_poll(poll["id"], current_user_id=self.acme_u1)

            # 6. Meeting stamped with tenant_id; cross-tenant invitee and read/message blocked
            with self.assertRaises(HTTPException):
                await meetings_api.create_meeting(
                    MeetingCreateRequest(title="Bad", invited_user_ids=[self.acme_u1], is_instant=True),
                    current_user_id=self.lax_u1,
                )
            mtg = await meetings_api.create_meeting(
                MeetingCreateRequest(title="Lax Sync", invited_user_ids=[self.lax_u2], is_instant=True),
                current_user_id=self.lax_u1,
            )
            self.assertEqual(self.db.meetings.docs[0]["tenant_id"], DEFAULT_TENANT_ID)
            with self.assertRaises(HTTPException):
                await meetings_api.get_meeting(mtg["code"], current_user_id=self.acme_u1)
            with self.assertRaises(HTTPException):
                await meetings_api.send_meeting_message(
                    mtg["code"],
                    MeetingMessageRequest(content="hi"),
                    current_user_id=self.acme_u1,
                )

            # 7. Cross-tenant get_user_by_id returns 404
            with self.assertRaises(HTTPException) as ctx_u:
                await users_api.get_user_by_id(self.acme_u1, current_user_id=self.lax_u1)
            self.assertEqual(ctx_u.exception.status_code, 404)

    async def test_tenant_admin_cannot_modify_features_or_quotas_and_public_reg_enforced(self):
        with patch.object(tenants_api, "get_database", return_value=self.db), patch.object(
            auth_api, "get_database", return_value=self.db
        ):
            with self.assertRaises(HTTPException) as ctx_f:
                await tenants_api.update_tenant(
                    "acme",
                    TenantUpdateRequest(features=TenantFeaturesSchema(meetings=False)),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_f.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_q:
                await tenants_api.update_tenant(
                    "acme",
                    TenantUpdateRequest(settings=TenantSettingsSchema(storage_limit_mb=99999)),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_q.exception.status_code, 403)

            # allow_public_registration=False blocks /auth/register for acme
            with self.assertRaises(HTTPException) as ctx_reg:
                await auth_api.register(
                    RegisterRequest(
                        full_name="New User",
                        username="newuser",
                        phone_number="+919999999999",
                        password="StrongPassword123!",
                        tenant_slug="acme",
                    )
                )
            self.assertEqual(ctx_reg.exception.status_code, 403)

    async def test_tenant_suspension_evicts_live_sockets_and_mark_delivered_isolated(self):
        socket_manager.sid_to_user["sid-acme-1"] = self.acme_u1
        socket_manager.sid_to_tenant["sid-acme-1"] = "acme"
        socket_manager.connected_users[self.acme_u1] = {"sid-acme-1"}

        socket_manager.sid_to_user["sid-lax-1"] = self.lax_u1
        socket_manager.sid_to_tenant["sid-lax-1"] = DEFAULT_TENANT_ID
        socket_manager.connected_users[self.lax_u1] = {"sid-lax-1"}

        # Cross-tenant mark_delivered blocked
        lax_conv_id = ObjectId()
        lax_msg_id = ObjectId()
        self.db.conversations.docs.append({"_id": lax_conv_id, "tenant_id": DEFAULT_TENANT_ID, "participants": [self.lax_u1, self.lax_u2]})
        self.db.messages.docs.append({"_id": lax_msg_id, "tenant_id": DEFAULT_TENANT_ID, "conversation_id": str(lax_conv_id), "sender_id": self.lax_u2, "delivered_to": [], "status": "sent"})

        with patch.object(socket_manager, "get_database", return_value=self.db), patch.object(
            socket_manager.sio, "emit", new_callable=AsyncMock
        ) as emit_mock, patch.object(
            socket_manager.sio, "disconnect", new_callable=AsyncMock
        ) as disc_mock:
            await socket_manager.mark_delivered("sid-acme-1", {"message_id": str(lax_msg_id)})
            emit_mock.assert_not_awaited()
            self.assertEqual(self.db.messages.docs[0]["delivered_to"], [])

            # Suspending acme disconnects sid-acme-1 while keeping sid-lax-1 alive
            with patch.object(tenants_api, "get_database", return_value=self.db):
                await tenants_api.update_tenant_status(
                    "acme",
                    TenantStatusUpdateRequest(status="suspended"),
                    ctx=self.platform_ctx,
                )
            disc_mock.assert_awaited_once_with("sid-acme-1")
            self.assertNotIn("sid-acme-1", socket_manager.sid_to_user)
            self.assertNotIn("sid-acme-1", socket_manager.sid_to_tenant)
            self.assertIn("sid-lax-1", socket_manager.sid_to_user)

    async def test_migration_truncation_and_expanded_ambiguity_detection(self):
        # Ambiguous legacy docs across conversations, meetings, categories, chat_settings, uploads
        self.db.conversations.docs.append({"_id": ObjectId(), "participants": [self.acme_u1]})
        self.db.meetings.docs.append({"_id": ObjectId(), "code": "ambig-m", "host_id": self.acme_u1})
        self.db.categories.docs.append({"_id": ObjectId(), "user_id": self.acme_u1, "category_name": "Work"})
        self.db.chat_settings.docs.append({"_id": ObjectId(), "user_id": self.acme_u1, "conversation_id": str(ObjectId())})
        self.db.uploads.docs.append({"_id": ObjectId(), "owner_id": self.acme_u1, "filename": "f.png"})

        report = await migrate_legacy_to_default_tenant(self.db, dry_run=True, max_scan_per_collection=10)
        self.assertEqual(report["total_skipped_ambiguous"], 5)
        self.assertFalse(report["truncated"])

        # Add extra legacy categories to verify truncation detection
        for i in range(5):
            self.db.categories.docs.append({"_id": ObjectId(), "user_id": self.lax_u1, "category_name": f"C{i}"})
        trunc_report = await migrate_legacy_to_default_tenant(self.db, dry_run=True, max_scan_per_collection=2)
        self.assertTrue(trunc_report["truncated"])
        self.assertTrue(trunc_report["collections"]["categories"]["truncated"])


if __name__ == "__main__":
    unittest.main()
