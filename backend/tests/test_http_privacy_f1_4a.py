"""Focused isolated security & compatibility tests for Batch 1 / F1.4A.

Covers HTTP user profile privacy consistency & information disclosure hardening:
- users.py (/me projection, /search exact phone & privacy, /{user_id} privacy)
- conversations.py (enrich_conversation privacy & batch contact lookup)
- groups.py (create_group & get_group member_details privacy + peer socket safety)
- meetings.py (_get_user_brief & _format_meeting host/invited avatar privacy)
- auth.py (uniform 401 login error & narrow projections)
- main.py (/api/health exception sanitization)
- messages.py & polls.py (public-only sender_avatar snapshots & narrow projections)

Uses in-memory fake DB objects and captured sio.emit calls; never touches Atlas.
"""
import asyncio
import copy
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import main as main_module
from app.api import auth as auth_api
from app.api import conversations as conv_api
from app.api import groups as groups_api
from app.api import meetings as meetings_api
from app.api import messages as messages_api
from app.api import polls as polls_api
from app.api import users as users_api
from app.core.authz import PUBLIC_USER_PROJECTION
from app.core.security import hash_password
from app.schemas.auth import LoginRequest
from app.schemas.group import GroupCreateRequest
from app.schemas.message import MessageSendRequest
from app.schemas.poll import PollCreateRequest

FORBIDDEN_PUBLIC_FIELDS = {
    "password_hash",
    "phone_number",
    "privacy_settings",
    "notification_settings",
    "theme",
    "token_version",
    "otp_code",
}


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, record_projections=False):
        self.docs = list(docs or [])
        self.record_projections = record_projections
        self.projections_seen = []

    def _match_clause(self, doc, key, value):
        if key == "$or":
            return any(self._matches(doc, sub) for sub in value)
        if key == "$and":
            return all(self._matches(doc, sub) for sub in value)
        doc_val = doc.get(key)
        if isinstance(value, dict):
            if "$exists" in value and ((key in doc) != bool(value["$exists"])):
                return False
            if "$ne" in value and doc_val == value["$ne"]:
                return False
            if "$in" in value:
                if isinstance(doc_val, list):
                    return any(v in value["$in"] for v in doc_val)
                return doc_val in value["$in"]
            if "$all" in value:
                if not isinstance(doc_val, list):
                    return False
                if not all(v in doc_val for v in value["$all"]):
                    return False
                if "$size" in value and len(doc_val) != value["$size"]:
                    return False
            return True
        if isinstance(value, re.Pattern):
            return doc_val is not None and bool(value.search(str(doc_val)))
        if isinstance(doc_val, list):
            return value in doc_val
        return doc_val == value

    def _matches(self, doc, query):
        return all(self._match_clause(doc, k, v) for k, v in query.items())

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        has_include = any(v for k, v in projection.items() if k != "_id")
        if has_include:
            out = {}
            if projection.get("_id", 1):
                out["_id"] = doc.get("_id")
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
        if self.record_projections:
            self.projections_seen.append(projection)
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.record_projections:
            self.projections_seen.append(projection)
        matched = [
            self._project(doc, projection)
            for doc in self.docs
            if self._matches(doc, query)
        ]
        return FakeCursor(matched)

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return

    async def count_documents(self, query):
        return sum(1 for doc in self.docs if self._matches(doc, query))


class FakeDB:
    def __init__(self, users=None, contacts=None, conversations=None, groups=None, messages=None, polls=None, meetings=None):
        self.users = FakeCollection(users, record_projections=True)
        self.contacts = FakeCollection(contacts)
        self.conversations = FakeCollection(conversations)
        self.groups = FakeCollection(groups)
        self.messages = FakeCollection(messages)
        self.polls = FakeCollection(polls)
        self.meetings = FakeCollection(meetings)
        self.chat_settings = FakeCollection([])
        self.notifications = FakeCollection([])
        self.refresh_tokens = FakeCollection([])


class TestHTTPPrivacyF1_4A(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        self.viewer_id = str(ObjectId())
        self.u_everyone_id = str(ObjectId())
        self.u_contacts_saved_id = str(ObjectId())     # Saved viewer in own contacts
        self.u_contacts_unsaved_id = str(ObjectId())   # Did NOT save viewer (viewer saved them!)
        self.u_nobody_id = str(ObjectId())
        self.u_invalid_id = str(ObjectId())
        self.u_legacy_id = str(ObjectId())

        def make_user(uid, name, username, phone, privacy="OMIT"):
            doc = {
                "_id": ObjectId(uid),
                "full_name": name,
                "username": username,
                "phone_number": phone,
                "password_hash": "$2b$12$neverexposed",
                "profile_picture": f"/uploads/avatars/{username}.png",
                "about": f"Bio of {name}",
                "signature_emoji": "🚀",
                "theme": "ocean",
                "notification_settings": {"sound": True},
                "online_status": True,
                "last_seen": self.now,
            }
            if privacy != "OMIT":
                doc["privacy_settings"] = privacy
            return doc

        self.viewer = make_user(self.viewer_id, "Viewer", "viewer", "+919000000000")
        self.u_everyone = make_user(self.u_everyone_id, "Alpha Everyone", "alpha_ev", "+919876543210", {
            "profile_picture": "everyone", "about": "everyone", "online_status": "everyone", "last_seen": "everyone",
        })
        self.u_contacts_saved = make_user(self.u_contacts_saved_id, "Alpha SavedMe", "alpha_cs", "+919876543211", {
            "profile_picture": "contacts", "about": "contacts", "online_status": "contacts", "last_seen": "contacts",
        })
        self.u_contacts_unsaved = make_user(self.u_contacts_unsaved_id, "Alpha NoSave", "alpha_cu", "+919876543212", {
            "profile_picture": "contacts", "about": "contacts", "online_status": "contacts", "last_seen": "contacts",
        })
        self.u_nobody = make_user(self.u_nobody_id, "Alpha Nobody", "alpha_no", "+919876543213", {
            "profile_picture": "nobody", "about": "nobody", "online_status": "nobody", "last_seen": "nobody",
        })
        self.u_invalid = make_user(self.u_invalid_id, "Alpha Invalid", "alpha_in", "+919876543214", {
            "profile_picture": "public_all", "about": "friends", "online_status": "bad", "last_seen": "bad",
        })
        self.u_legacy = make_user(self.u_legacy_id, "Alpha Legacy", "alpha_lg", "+919876543215", "OMIT")

        self.all_users = [
            self.viewer,
            self.u_everyone,
            self.u_contacts_saved,
            self.u_contacts_unsaved,
            self.u_nobody,
            self.u_invalid,
            self.u_legacy,
        ]
        self.base_contacts = [
            # u_contacts_saved saved viewer -> SHOULD see contacts-level fields
            {"_id": ObjectId(), "owner_id": self.u_contacts_saved_id, "registered_user_id": self.viewer_id},
            # viewer saved u_contacts_unsaved (one-way!) -> MUST NOT bypass contacts privacy
            {"_id": ObjectId(), "owner_id": self.viewer_id, "registered_user_id": self.u_contacts_unsaved_id},
        ]

    def _run(self, module, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(module, "get_database", return_value=db), \
                 patch.object(module.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_users_search_privacy_and_no_partial_phone_enum(self):
        db = FakeDB(users=self.all_users, contacts=self.base_contacts)

        # Partial phone search must return empty (no phone regex matching)
        partial_res, _ = self._run(
            users_api, db, lambda: users_api.search_users(q="98765", current_user_id=self.viewer_id)
        )
        self.assertEqual(partial_res, [])

        # Exact normalized E.164 phone search succeeds
        exact_res, _ = self._run(
            users_api, db, lambda: users_api.search_users(q="+919876543210", current_user_id=self.viewer_id)
        )
        self.assertEqual([u["id"] for u in exact_res], [self.u_everyone_id])

        # Name search returns all 6 with consistent privacy
        res, _ = self._run(
            users_api, db, lambda: users_api.search_users(q="Alpha", current_user_id=self.viewer_id)
        )
        by_id = {u["id"]: u for u in res}
        self.assertEqual(len(by_id), 6)

        for u in res:
            self.assertTrue(u["is_registered"])
            for f in FORBIDDEN_PUBLIC_FIELDS:
                self.assertNotIn(f, u)

        # everyone & legacy visible
        for uid in (self.u_everyone_id, self.u_legacy_id):
            self.assertNotEqual(by_id[uid]["profile_picture"], "")
            self.assertNotEqual(by_id[uid]["about"], "")
            self.assertTrue(by_id[uid]["online_status"])
            self.assertIsNotNone(by_id[uid]["last_seen"])

        # contacts where target saved viewer -> visible
        cs = by_id[self.u_contacts_saved_id]
        self.assertNotEqual(cs["profile_picture"], "")
        self.assertNotEqual(cs["about"], "")
        self.assertTrue(cs["online_status"])
        self.assertIsNotNone(cs["last_seen"])

        # contacts where only viewer saved target, nobody, invalid -> hidden
        for uid in (self.u_contacts_unsaved_id, self.u_nobody_id, self.u_invalid_id):
            self.assertEqual(by_id[uid]["profile_picture"], "")
            self.assertEqual(by_id[uid]["about"], "")
            self.assertFalse(by_id[uid]["online_status"])
            self.assertIsNone(by_id[uid]["last_seen"])

        # Every users query uses PUBLIC_USER_PROJECTION
        self.assertTrue(all(p == PUBLIC_USER_PROJECTION for p in db.users.projections_seen))

    def test_get_user_by_id_privacy_and_self_view(self):
        db = FakeDB(users=self.all_users, contacts=self.base_contacts)

        # Owner-saved contact sees contacts-only profile
        cs, _ = self._run(
            users_api, db, lambda: users_api.get_user_by_id(self.u_contacts_saved_id, current_user_id=self.viewer_id)
        )
        self.assertEqual(cs["profile_picture"], "/uploads/avatars/alpha_cs.png")
        self.assertTrue(cs["online_status"])
        self.assertIsNotNone(cs["last_seen"])

        # Non-contact (even though viewer saved target) cannot see contacts-only profile
        cu, _ = self._run(
            users_api, db, lambda: users_api.get_user_by_id(self.u_contacts_unsaved_id, current_user_id=self.viewer_id)
        )
        self.assertEqual(cu["profile_picture"], "")
        self.assertEqual(cu["about"], "")
        self.assertFalse(cu["online_status"])
        self.assertIsNone(cu["last_seen"])

        # Self view sees own fields (still strictly allowlisted)
        self_res, _ = self._run(
            users_api, db, lambda: users_api.get_user_by_id(self.u_nobody_id, current_user_id=self.u_nobody_id)
        )
        self.assertEqual(self_res["profile_picture"], "/uploads/avatars/alpha_no.png")
        for f in FORBIDDEN_PUBLIC_FIELDS:
            self.assertNotIn(f, self_res)

        self.assertTrue(all(p == PUBLIC_USER_PROJECTION for p in db.users.projections_seen))

    def test_enrich_conversation_privacy_consistency(self):
        conv_doc = {
            "_id": ObjectId(),
            "type": "group",
            "participants": [
                self.viewer_id,
                self.u_everyone_id,
                self.u_contacts_saved_id,
                self.u_contacts_unsaved_id,
                self.u_nobody_id,
                self.u_invalid_id,
                self.u_legacy_id,
            ],
            "group_id": None,
            "created_at": self.now,
            "updated_at": self.now,
        }
        db = FakeDB(users=self.all_users, contacts=self.base_contacts, conversations=[conv_doc])
        enriched = asyncio.run(conv_api.enrich_conversation(conv_doc, self.viewer_id, db))
        by_id = {p["id"]: p for p in enriched["participant_details"]}

        self.assertNotEqual(by_id[self.u_contacts_saved_id]["profile_picture"], "")
        self.assertTrue(by_id[self.u_contacts_saved_id]["online_status"])
        self.assertIsNotNone(by_id[self.u_contacts_saved_id]["last_seen"])

        for hidden_id in (self.u_contacts_unsaved_id, self.u_nobody_id, self.u_invalid_id):
            self.assertEqual(by_id[hidden_id]["profile_picture"], "")
            self.assertFalse(by_id[hidden_id]["online_status"])
            self.assertIsNone(by_id[hidden_id]["last_seen"])

        self.assertTrue(all(p == PUBLIC_USER_PROJECTION for p in db.users.projections_seen))

    def test_groups_member_details_privacy_and_peer_socket_payload(self):
        db = FakeDB(users=self.all_users, contacts=self.base_contacts)
        req = GroupCreateRequest(
            group_name="Privacy Team",
            member_ids=[self.u_contacts_saved_id, self.u_contacts_unsaved_id, self.u_nobody_id],
        )
        created, emitted = self._run(
            groups_api, db, lambda: groups_api.create_group(req, current_user_id=self.viewer_id)
        )
        by_id = {m["id"]: m for m in created["member_details"]}
        # Creator sees u_contacts_saved avatar, NOT u_contacts_unsaved or u_nobody
        self.assertEqual(by_id[self.u_contacts_saved_id]["profile_picture"], "/uploads/avatars/alpha_cs.png")
        self.assertEqual(by_id[self.u_contacts_unsaved_id]["profile_picture"], "")
        self.assertEqual(by_id[self.u_nobody_id]["profile_picture"], "")

        # Socket event sent to OTHER members must NOT leak creator's contacts-only view
        peer_events = [e for e in emitted if e["room"] == f"user:{self.u_nobody_id}"]
        self.assertEqual(len(peer_events), 1)
        peer_members = {m["id"]: m for m in peer_events[0]["data"]["member_details"]}
        self.assertEqual(peer_members[self.u_contacts_saved_id]["profile_picture"], "")

        # get_group enforces viewer-specific privacy
        fetched, _ = self._run(
            groups_api, db, lambda: groups_api.get_group(created["id"], current_user_id=self.viewer_id)
        )
        f_by_id = {m["id"]: m for m in fetched["member_details"]}
        self.assertEqual(f_by_id[self.u_contacts_saved_id]["profile_picture"], "/uploads/avatars/alpha_cs.png")
        self.assertEqual(f_by_id[self.u_nobody_id]["profile_picture"], "")

        self.assertTrue(all(p == PUBLIC_USER_PROJECTION for p in db.users.projections_seen))

    def test_meetings_host_and_invited_avatar_privacy(self):
        # Host has contacts-only avatar and saved viewer; meeting doc carries stale host_avatar
        meeting_doc = {
            "_id": ObjectId(),
            "code": "abc-defg-hij",
            "title": "Sync",
            "host_id": self.u_contacts_saved_id,
            "host_name": "Alpha SavedMe",
            "host_avatar": "/uploads/avatars/stale_host.png",
            "invited_user_ids": [self.viewer_id, self.u_contacts_unsaved_id, self.u_nobody_id, self.u_everyone_id],
            "created_at": self.now,
        }
        db = FakeDB(users=self.all_users, contacts=self.base_contacts, meetings=[meeting_doc])

        # Viewer saved by host -> sees host avatar, NOT unsaved/nobody invited avatars
        fmt_viewer = asyncio.run(meetings_api._format_meeting(db, meeting_doc, viewer_user_id=self.viewer_id))
        self.assertEqual(fmt_viewer["host_avatar"], "/uploads/avatars/alpha_cs.png")
        inv_map = {u["id"]: u for u in fmt_viewer["invited_users"]}
        self.assertEqual(inv_map[self.u_everyone_id]["profile_picture"], "/uploads/avatars/alpha_ev.png")
        self.assertEqual(inv_map[self.u_contacts_unsaved_id]["profile_picture"], "")
        self.assertEqual(inv_map[self.u_nobody_id]["profile_picture"], "")

        # Shared format (viewer_user_id=None) -> hides contacts-only host avatar too
        fmt_shared = asyncio.run(meetings_api._format_meeting(db, meeting_doc, viewer_user_id=None))
        self.assertEqual(fmt_shared["host_avatar"], "")

        # _get_user_brief hides contacts/nobody avatars for shared snapshots
        brief_shared = asyncio.run(meetings_api._get_user_brief(db, self.u_contacts_saved_id, viewer_user_id=None))
        self.assertEqual(brief_shared["profile_picture"], "")
        brief_contact = asyncio.run(meetings_api._get_user_brief(db, self.u_contacts_saved_id, viewer_user_id=self.viewer_id))
        self.assertEqual(brief_contact["profile_picture"], "/uploads/avatars/alpha_cs.png")

        # Never loads password_hash
        for proj in db.users.projections_seen:
            self.assertNotIn("password_hash", (proj or {}))

    def test_login_returns_uniform_generic_401(self):
        user_doc = dict(self.viewer)
        user_doc["password_hash"] = hash_password("CorrectPass123!")
        db = FakeDB(users=[user_doc])

        async def call_login(identifier, password):
            with patch.object(auth_api, "get_database", return_value=db):
                return await auth_api.login(LoginRequest(identifier=identifier, password=password))

        with self.assertRaises(HTTPException) as unknown_ctx:
            asyncio.run(call_login("nonexistent_user", "whatever"))
        with self.assertRaises(HTTPException) as wrong_pw_ctx:
            asyncio.run(call_login("viewer", "WrongPass!"))

        self.assertEqual(unknown_ctx.exception.status_code, 401)
        self.assertEqual(wrong_pw_ctx.exception.status_code, 401)
        self.assertEqual(unknown_ctx.exception.detail, wrong_pw_ctx.exception.detail)
        self.assertEqual(unknown_ctx.exception.detail, "Invalid credentials.")

        # Successful login still works and excludes password_hash
        ok_res = asyncio.run(call_login("viewer", "CorrectPass123!"))
        self.assertIn("access_token", ok_res)
        self.assertIn("refresh_token", ok_res)
        self.assertNotIn("password_hash", ok_res["user"])

    def test_health_endpoint_sanitizes_db_exceptions(self):
        class BrokenAdmin:
            async def command(self, name):
                raise RuntimeError("cluster0-secret.mongodb.net auth failed for admin_user")

        class BrokenClient:
            admin = BrokenAdmin()

        async def run_health(client, connected):
            with patch.object(main_module.db_instance, "client", client), \
                 patch.object(main_module.db_instance, "is_connected", connected):
                return await main_module.health_check()

        unhealthy = asyncio.run(run_health(BrokenClient(), True))
        self.assertEqual(unhealthy["status"], "degraded")
        self.assertEqual(unhealthy["database"], "unhealthy")
        self.assertNotIn("cluster0-secret", unhealthy["database"])
        self.assertNotIn("admin_user", unhealthy["database"])

        class HealthyAdmin:
            async def command(self, name):
                return {"ok": 1}

        class HealthyClient:
            admin = HealthyAdmin()

        healthy = asyncio.run(run_health(HealthyClient(), True))
        self.assertEqual(healthy["status"], "ok")
        self.assertEqual(healthy["database"], "connected")

    def test_message_and_poll_sender_avatar_snapshots_respect_privacy(self):
        conv_id = str(ObjectId())
        conv_doc = {
            "_id": ObjectId(conv_id),
            "type": "group",
            "participants": [self.u_contacts_saved_id, self.u_everyone_id, self.u_nobody_id],
            "created_at": self.now,
            "updated_at": self.now,
        }
        db = FakeDB(users=self.all_users, contacts=self.base_contacts, conversations=[conv_doc])

        # Contacts-only sender -> snapshot sender_avatar must be ""
        msg_c, _ = self._run(
            messages_api, db, lambda: messages_api.send_message(
                MessageSendRequest(conversation_id=conv_id, message_type="text", content="hi"),
                current_user_id=self.u_contacts_saved_id,
            )
        )
        self.assertEqual(msg_c["sender_avatar"], "")

        # Everyone sender -> snapshot sender_avatar retained
        msg_e, _ = self._run(
            messages_api, db, lambda: messages_api.send_message(
                MessageSendRequest(conversation_id=conv_id, message_type="text", content="hey"),
                current_user_id=self.u_everyone_id,
            )
        )
        self.assertEqual(msg_e["sender_avatar"], "/uploads/avatars/alpha_ev.png")

        # Poll with nobody sender -> stored msg sender_avatar must be ""
        _, poll_emits = self._run(
            polls_api, db, lambda: polls_api.create_poll(
                PollCreateRequest(conversation_id=conv_id, question="Lunch?", options=["A", "B"]),
                current_user_id=self.u_nobody_id,
            )
        )
        recv = [e for e in poll_emits if e["event"] == "receive_message"]
        self.assertTrue(len(recv) > 0)
        self.assertEqual(recv[0]["data"]["sender_avatar"], "")

        # Narrow projections used (never password_hash)
        for proj in db.users.projections_seen:
            self.assertNotIn("password_hash", (proj or {}))


if __name__ == "__main__":
    unittest.main()
