"""Focused isolated security & compatibility tests for Batch 1 / F1.4B.4.

Verifies conversation authorization, recipient validation, and ID normalization:
- POST /conversations (type=group):
  - Existing conv: member allowed (200), non-member rejected (403, zero enrichment),
    malformed/missing participants fail closed (403).
  - New conv from group: member creates with canonical string group_id/participants,
    non-member rejected (403, zero inserts), missing group returns 404,
    malformed/missing members fail closed (403), ObjectId/string compatibility.
- POST /conversations (type=private):
  - Valid recipient succeeds (200), nonexistent/malformed recipient returns 404
    with zero inserts, self-chat returns 400, existing deleted conversation unhidden.
- PUT /conversations/{id}/settings:
  - Member and ordinary non-admin group member update own wallpaper/muted/archived/pinned.
  - Non-member rejected (403), missing conversation rejected (404), zero upserts.
  - ObjectId/string membership compatibility and canonical string conversation_id stored.
- GET /conversations/{id} & DELETE /conversations/{id}:
  - Member allowed (ObjectId/string normalized), non-member rejected (403),
    missing conv returns 404, malformed participants fail closed (403).
  - Personal deletion and scoped conversation_deleted event preserved.
- enrich_conversation normalizes participants, creator_id, and admins to strings
  and preserves F1.4A public profile privacy.

Uses in-memory fake DB objects and captured sio.emit calls; never touches Atlas.
"""
import asyncio
import copy
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import conversations as conversations_api
from app.schemas.conversation import ConversationCreateRequest, ConversationSettingsRequest
from app.sockets import socket_manager


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.inserts = []
        self.updates = []
        self.deletes = []

    def _match_clause(self, doc, key, value):
        if key == "$or":
            return any(self._matches(doc, sub) for sub in value)
        if key == "$and":
            return all(self._matches(doc, sub) for sub in value)
        doc_val = doc.get(key)
        if isinstance(value, dict):
            if "$exists" in value and ((key in doc) != bool(value["$exists"])):
                return False
            if "$in" in value:
                return doc_val in value["$in"]
            if "$all" in value:
                if not isinstance(doc_val, list):
                    return False
                if not all(item in doc_val for item in value["$all"]):
                    return False
            if "$size" in value:
                if not isinstance(doc_val, list) or len(doc_val) != value["$size"]:
                    return False
            if "$ne" in value and doc_val == value["$ne"]:
                return False
            return True
        if value is None:
            return doc_val is None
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
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        matched = [self._project(doc, projection) for doc in self.docs if self._matches(doc, query)]
        return FakeCursor(matched)

    async def count_documents(self, query):
        return sum(1 for doc in self.docs if self._matches(doc, query))

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        self.inserts.append(copy.deepcopy(new_doc))
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update, upsert=False):
        self.updates.append({"query": copy.deepcopy(query), "update": copy.deepcopy(update), "upsert": upsert})
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if v not in lst:
                            lst.append(copy.deepcopy(v))
                if "$pull" in update:
                    for k, v in update["$pull"].items():
                        if isinstance(doc.get(k), list):
                            doc[k] = [item for item in doc[k] if item != v]
                return
        if upsert:
            new_doc = copy.deepcopy(query)
            if "$set" in update:
                new_doc.update(copy.deepcopy(update["$set"]))
            new_doc.setdefault("_id", ObjectId())
            self.docs.append(new_doc)

    async def update_many(self, query, update):
        self.updates.append({"query": copy.deepcopy(query), "update": copy.deepcopy(update), "many": True})
        for doc in self.docs:
            if self._matches(doc, query):
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if v not in lst:
                            lst.append(copy.deepcopy(v))

    async def delete_one(self, query):
        self.deletes.append(copy.deepcopy(query))
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                self.docs.pop(idx)
                return


class FakeDB:
    def __init__(self, users=None, contacts=None, conversations=None, groups=None, messages=None, chat_settings=None):
        self.users = FakeCollection(users)
        self.contacts = FakeCollection(contacts)
        self.conversations = FakeCollection(conversations)
        self.groups = FakeCollection(groups)
        self.messages = FakeCollection(messages)
        self.chat_settings = FakeCollection(chat_settings)


class TestConversationsAuthzF1_4B4(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        self.alice_id = str(ObjectId())
        self.bob_id = str(ObjectId())
        self.eve_id = str(ObjectId())

        self.existing_group_id = str(ObjectId())
        self.existing_group_conv_id = str(ObjectId())
        self.new_group_id = str(ObjectId())
        self.malformed_group_id = str(ObjectId())
        self.malformed_conv_group_id = str(ObjectId())
        self.malformed_conv_id = str(ObjectId())
        self.private_conv_id = str(ObjectId())

        self.users = [
            {
                "_id": ObjectId(self.alice_id),
                "full_name": "Alice",
                "username": "alice",
                "profile_picture": "/uploads/avatars/alice.png",
                "signature_emoji": "🚀",
                "privacy_settings": {"profile_picture": "nobody", "online_status": "nobody", "last_seen": "nobody"},
                "online_status": True,
                "last_seen": self.now,
            },
            {
                "_id": ObjectId(self.bob_id),
                "full_name": "Bob",
                "username": "bob",
                "profile_picture": "/uploads/avatars/bob.png",
                "signature_emoji": "✨",
                "privacy_settings": {"profile_picture": "everyone"},
                "online_status": True,
            },
            {
                "_id": ObjectId(self.eve_id),
                "full_name": "Eve",
                "username": "eve",
                "profile_picture": "",
                "signature_emoji": "🔥",
            },
        ]

        self.groups = [
            {
                "_id": ObjectId(self.existing_group_id),
                "group_name": "Core Team",
                "group_picture": "",
                "description": "Private team",
                "creator_id": ObjectId(self.alice_id),   # ObjectId for L-CONV-2 normalization test
                "admins": [ObjectId(self.alice_id)],      # Alice is admin; Bob is ordinary member
                "members": [ObjectId(self.alice_id), ObjectId(self.bob_id)],
            },
            {
                "_id": ObjectId(self.new_group_id),
                "group_name": "New Project",
                "group_picture": "",
                "description": "Fresh group",
                "creator_id": ObjectId(self.alice_id),
                "admins": [ObjectId(self.alice_id)],
                "members": [ObjectId(self.alice_id), self.bob_id],
            },
            {
                "_id": ObjectId(self.malformed_group_id),
                "group_name": "Broken Group",
                "creator_id": self.alice_id,
                "admins": [self.alice_id],
                "members": "not-a-list",
            },
        ]

        self.conversations = [
            {
                "_id": ObjectId(self.existing_group_conv_id),
                "type": "group",
                "group_id": self.existing_group_id,
                "participants": [ObjectId(self.alice_id), ObjectId(self.bob_id)],
                "last_message": {"id": "m1", "content": "Confidential update"},
                "created_at": self.now,
                "updated_at": self.now,
            },
            {
                "_id": ObjectId(self.malformed_conv_id),
                "type": "group",
                "group_id": self.malformed_conv_group_id,
                "participants": "corrupted",
                "last_message": {"id": "m2", "content": "Should stay hidden"},
                "created_at": self.now,
                "updated_at": self.now,
            },
            {
                "_id": ObjectId(self.private_conv_id),
                "type": "private",
                "group_id": None,
                "participants": [self.alice_id, self.bob_id],
                "deleted_for": [self.alice_id],
                "last_message": None,
                "created_at": self.now,
                "updated_at": self.now,
            },
        ]

        self.messages = [
            {
                "_id": ObjectId(),
                "conversation_id": self.existing_group_conv_id,
                "sender_id": self.alice_id,
                "read_by": [self.alice_id],
                "deleted_for": [],
                "deleted_for_everyone": False,
            }
        ]

    def _make_db(self, *, users=None, contacts=None, conversations=None, groups=None, messages=None):
        return FakeDB(
            users=self.users if users is None else users,
            contacts=contacts,
            conversations=self.conversations if conversations is None else conversations,
            groups=self.groups if groups is None else groups,
            messages=self.messages if messages is None else messages,
        )

    def _run(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(conversations_api, "get_database", return_value=db), \
                 patch.object(socket_manager.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_existing_group_conversation_member_allowed_and_non_member_blocked(self):
        db = self._make_db()
        res, _ = self._run(
            db,
            lambda: conversations_api.create_or_get_conversation(
                ConversationCreateRequest(type="group", group_id=self.existing_group_id),
                self.bob_id,
            ),
        )
        self.assertEqual(res["id"], self.existing_group_conv_id)
        # L-CONV-1 & L-CONV-2 normalization
        self.assertEqual(res["participants"], [self.alice_id, self.bob_id])
        self.assertEqual(res["group_details"]["creator_id"], self.alice_id)
        self.assertEqual(res["group_details"]["admins"], [self.alice_id])
        # F1.4A privacy intact: Alice hides profile_picture/online_status/last_seen from Bob
        alice_detail = next(p for p in res["participant_details"] if p["id"] == self.alice_id)
        self.assertEqual(alice_detail["profile_picture"], "")
        self.assertFalse(alice_detail["online_status"])
        self.assertIsNone(alice_detail["last_seen"])

        # Non-member Eve blocked with 403 and no enrichment called
        with patch.object(conversations_api, "enrich_conversation", side_effect=AssertionError("Must not enrich")) as _:
            with self.assertRaises(HTTPException) as ctx:
                self._run(
                    db,
                    lambda: conversations_api.create_or_get_conversation(
                        ConversationCreateRequest(type="group", group_id=self.existing_group_id),
                        self.eve_id,
                    ),
                )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_existing_group_conversation_malformed_participants_fails_closed(self):
        db = self._make_db()
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="group", group_id=self.malformed_conv_group_id),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_new_group_conversation_creation_authz_and_normalization(self):
        db = self._make_db()
        # Non-member blocked 403 with zero inserts
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="group", group_id=self.new_group_id),
                    self.eve_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.conversations.inserts, [])

        # Missing group returns 404
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="group", group_id=str(ObjectId())),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(db.conversations.inserts, [])

        # Malformed members fails closed 403
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="group", group_id=self.malformed_group_id),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.conversations.inserts, [])

        # Legitimate member (with uppercase hex group_id) creates canonical string group_id & participants
        res, _ = self._run(
            db,
            lambda: conversations_api.create_or_get_conversation(
                ConversationCreateRequest(type="group", group_id=self.new_group_id.upper()),
                self.alice_id,
            ),
        )
        self.assertEqual(len(db.conversations.inserts), 1)
        inserted = db.conversations.inserts[0]
        self.assertEqual(inserted["group_id"], self.new_group_id)
        self.assertEqual(inserted["participants"], [self.alice_id, self.bob_id])
        self.assertEqual(res["group_id"], self.new_group_id)
        self.assertEqual(res["participants"], [self.alice_id, self.bob_id])

    def test_private_conversation_recipient_validation_and_unhide(self):
        db = self._make_db()
        # Nonexistent recipient returns 404, zero inserts
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="private", recipient_id=str(ObjectId())),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(db.conversations.inserts, [])

        # Malformed recipient returns 404, zero inserts
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="private", recipient_id="not-a-valid-user"),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(db.conversations.inserts, [])

        # Self-chat returns 400 (including uppercase hex self ID)
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.create_or_get_conversation(
                    ConversationCreateRequest(type="private", recipient_id=self.alice_id.upper()),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # Valid new recipient creates canonical private conversation
        res_new, _ = self._run(
            db,
            lambda: conversations_api.create_or_get_conversation(
                ConversationCreateRequest(type="private", recipient_id=self.eve_id),
                self.alice_id,
            ),
        )
        self.assertEqual(len(db.conversations.inserts), 1)
        self.assertEqual(res_new["participants"], [self.alice_id, self.eve_id])

        # Existing conversation deleted_for Alice is reopened/unhidden even if Bob were deleted
        db_deleted_peer = self._make_db(users=[self.users[0]])
        reopened, _ = self._run(
            db_deleted_peer,
            lambda: conversations_api.create_or_get_conversation(
                ConversationCreateRequest(type="private", recipient_id=self.bob_id),
                self.alice_id,
            ),
        )
        self.assertEqual(reopened["id"], self.private_conv_id)
        self.assertEqual(len(db_deleted_peer.conversations.updates), 1)

    def test_personal_settings_authz_and_non_admin_member_allowed(self):
        db = self._make_db()
        req = ConversationSettingsRequest(wallpaper="#111827", muted=True, archived=False, pinned=True)

        # Ordinary non-admin group member (Bob) can update his own settings (ObjectId participants)
        res, _ = self._run(
            db,
            lambda: conversations_api.update_conversation_settings(
                self.existing_group_conv_id.upper(),
                req,
                self.bob_id,
            ),
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(db.chat_settings.updates), 1)
        saved_query = db.chat_settings.updates[0]["query"]
        self.assertEqual(saved_query["$and"][1], {"user_id": self.bob_id, "conversation_id": self.existing_group_conv_id})

        # Non-member Eve rejected 403, zero new upserts
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.update_conversation_settings(self.existing_group_conv_id, req, self.eve_id),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(len(db.chat_settings.updates), 1)

        # Missing conversation returns 404, zero new upserts
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: conversations_api.update_conversation_settings(str(ObjectId()), req, self.alice_id),
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(len(db.chat_settings.updates), 1)

    def test_get_and_delete_conversation_authz_and_normalization(self):
        db = self._make_db()
        # Member Bob succeeds on ObjectId-participant conversation
        got, _ = self._run(db, lambda: conversations_api.get_conversation(self.existing_group_conv_id, self.bob_id))
        self.assertEqual(got["id"], self.existing_group_conv_id)
        self.assertEqual(got["participants"], [self.alice_id, self.bob_id])

        # Non-member Eve rejected 403 on get and delete
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.get_conversation(self.existing_group_conv_id, self.eve_id))
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.delete_conversation(self.existing_group_conv_id, self.eve_id))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.conversations.updates, [])

        # Missing conversation returns 404
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.get_conversation(str(ObjectId()), self.alice_id))
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.delete_conversation(str(ObjectId()), self.alice_id))
        self.assertEqual(ctx.exception.status_code, 404)

        # Malformed participants fail closed 403
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.get_conversation(self.malformed_conv_id, self.alice_id))
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: conversations_api.delete_conversation(self.malformed_conv_id, self.alice_id))
        self.assertEqual(ctx.exception.status_code, 403)

        # Legitimate personal deletion uses canonical conv_id_str and emits to personal room
        deleted, emitted = self._run(
            db,
            lambda: conversations_api.delete_conversation(self.existing_group_conv_id.upper(), self.bob_id),
        )
        self.assertTrue(deleted["success"])
        self.assertEqual(db.messages.updates[0]["query"]["$and"][1], {"conversation_id": self.existing_group_conv_id})
        self.assertEqual(
            db.chat_settings.deletes[0]["$and"][1],
            {"user_id": self.bob_id, "conversation_id": self.existing_group_conv_id},
        )
        self.assertEqual(emitted, [{
            "event": "conversation_deleted",
            "data": {"conversation_id": self.existing_group_conv_id},
            "room": f"user:{self.bob_id}",
        }])


if __name__ == "__main__":
    unittest.main()
