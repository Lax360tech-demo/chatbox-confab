"""Focused isolated security & compatibility tests for Batch 1 / F1.4B.2.

Verifies cross-conversation reply_to message authorization inside send_message:
- Valid reply within the same conversation succeeds with exact reply preview format.
- Reply to another conversation returns 403 (zero inserts, zero emits, content not fetched).
- Reply to a nonexistent message returns 404 (zero inserts, zero emits).
- Reply to a globally deleted message returns 400 (zero inserts, zero emits).
- Missing/null reply_to preserves normal message sending.
- Non-member cannot send a reply into a conversation (403).
- ObjectId/string conversation_id comparison works safely.
- Cross-conversation check runs before deleted_for_everyone check (no deletion leak).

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

from app.api import messages as messages_api
from app.schemas.message import MessageSendRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCollection:
    def __init__(self, docs=None, *, record_projections=False):
        self.docs = list(docs or [])
        self.record_projections = record_projections
        self.find_calls = []
        self.inserts = []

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
            return True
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
            self.find_calls.append({"query": copy.deepcopy(query), "projection": copy.deepcopy(projection)})
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        self.inserts.append(copy.deepcopy(new_doc))
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return


class FakeDB:
    def __init__(self, users=None, conversations=None, messages=None):
        self.users = FakeCollection(users)
        self.conversations = FakeCollection(conversations)
        self.messages = FakeCollection(messages, record_projections=True)


class TestReplyToAuthzF1_4B2(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 8, 30, 0, tzinfo=timezone.utc)
        self.alice_id = str(ObjectId())
        self.bob_id = str(ObjectId())
        self.eve_id = str(ObjectId())

        self.conv_ab_id = str(ObjectId())
        self.conv_ae_id = str(ObjectId())

        self.msg_in_ab_id = str(ObjectId())
        self.msg_in_ae_id = str(ObjectId())
        self.msg_deleted_ab_id = str(ObjectId())
        self.msg_deleted_ae_id = str(ObjectId())
        self.msg_oid_conv_ab_id = str(ObjectId())

        self.users = [
            {"_id": ObjectId(self.alice_id), "full_name": "Alice", "profile_picture": "", "signature_emoji": "🚀"},
            {"_id": ObjectId(self.bob_id), "full_name": "Bob", "profile_picture": "", "signature_emoji": "✨"},
            {"_id": ObjectId(self.eve_id), "full_name": "Eve", "profile_picture": "", "signature_emoji": "🔥"},
        ]
        self.conversations = [
            {"_id": ObjectId(self.conv_ab_id), "type": "private", "participants": [self.alice_id, self.bob_id]},
            {"_id": ObjectId(self.conv_ae_id), "type": "private", "participants": [self.alice_id, self.eve_id]},
        ]
        self.messages = [
            {
                "_id": ObjectId(self.msg_in_ab_id),
                "conversation_id": self.conv_ab_id,
                "sender_id": self.bob_id,
                "sender_name": "Bob",
                "content": "Hello Alice in AB",
                "message_type": "text",
                "deleted_for_everyone": False,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.msg_in_ae_id),
                "conversation_id": self.conv_ae_id,
                "sender_id": self.eve_id,
                "sender_name": "Eve",
                "content": "TOP SECRET FROM AE",
                "message_type": "text",
                "deleted_for_everyone": False,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.msg_deleted_ab_id),
                "conversation_id": self.conv_ab_id,
                "sender_id": self.bob_id,
                "sender_name": "Bob",
                "content": "This message was deleted.",
                "message_type": "text",
                "deleted_for_everyone": True,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.msg_deleted_ae_id),
                "conversation_id": self.conv_ae_id,
                "sender_id": self.eve_id,
                "sender_name": "Eve",
                "content": "This message was deleted.",
                "message_type": "text",
                "deleted_for_everyone": True,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.msg_oid_conv_ab_id),
                "conversation_id": ObjectId(self.conv_ab_id),  # stored as ObjectId
                "sender_id": self.bob_id,
                "sender_name": "Bob",
                "content": "ObjectId conv message",
                "message_type": "text",
                "deleted_for_everyone": False,
                "created_at": self.now,
            },
        ]

    def _make_db(self):
        return FakeDB(users=self.users, conversations=self.conversations, messages=self.messages)

    def _send(self, db, req, sender_id):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api, "get_user_sids", return_value=set()), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await messages_api.send_message(req, current_user_id=sender_id)

        return asyncio.run(run()), emitted

    def test_valid_reply_same_conversation(self):
        db = self._make_db()
        res, emitted = self._send(
            db,
            MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Replying!", reply_to=self.msg_in_ab_id),
            self.alice_id,
        )
        self.assertEqual(res["reply_to"], {
            "id": self.msg_in_ab_id,
            "sender_id": self.bob_id,
            "sender_name": "Bob",
            "content": "Hello Alice in AB",
            "message_type": "text",
        })
        self.assertEqual(len(db.messages.inserts), 1)
        self.assertTrue(any(e["event"] == "receive_message" for e in emitted))

    def test_cross_conversation_reply_rejected_403_no_content_fetched(self):
        db = self._make_db()
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api, "get_user_sids", return_value=set()), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await messages_api.send_message(
                    MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Steal", reply_to=self.msg_in_ae_id),
                    current_user_id=self.alice_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertNotIn("TOP SECRET", str(ctx.exception.detail))
        self.assertEqual(len(db.messages.inserts), 0)
        self.assertEqual(emitted, [])
        # Content projection must NEVER be requested on the cross-conversation message
        self.assertEqual(len(db.messages.find_calls), 1)
        self.assertNotIn("content", db.messages.find_calls[0]["projection"])
        self.assertNotIn("sender_name", db.messages.find_calls[0]["projection"])

    def test_cross_conversation_deleted_reply_returns_403_not_400(self):
        db = self._make_db()
        with self.assertRaises(HTTPException) as ctx:
            self._send(
                db,
                MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Probe", reply_to=self.msg_deleted_ae_id),
                self.alice_id,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(len(db.messages.inserts), 0)

    def test_nonexistent_reply_rejected_404(self):
        db = self._make_db()
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api, "get_user_sids", return_value=set()), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await messages_api.send_message(
                    MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Hi", reply_to=str(ObjectId())),
                    current_user_id=self.alice_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(len(db.messages.inserts), 0)
        self.assertEqual(emitted, [])

    def test_globally_deleted_reply_rejected_400(self):
        db = self._make_db()
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api, "get_user_sids", return_value=set()), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await messages_api.send_message(
                    MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Hi", reply_to=self.msg_deleted_ab_id),
                    current_user_id=self.alice_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(len(db.messages.inserts), 0)
        self.assertEqual(emitted, [])

    def test_missing_or_null_reply_to_sends_normally(self):
        db = self._make_db()
        res, emitted = self._send(
            db,
            MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Plain msg", reply_to=None),
            self.alice_id,
        )
        self.assertIsNone(res["reply_to"])
        self.assertEqual(len(db.messages.inserts), 1)
        self.assertEqual(db.messages.find_calls, [])
        self.assertTrue(any(e["event"] == "receive_message" for e in emitted))

    def test_non_member_cannot_send_reply_into_conversation(self):
        db = self._make_db()
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api, "get_user_sids", return_value=set()), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await messages_api.send_message(
                    MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="Inject", reply_to=self.msg_in_ab_id),
                    current_user_id=self.eve_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(len(db.messages.inserts), 0)
        self.assertEqual(emitted, [])
        self.assertEqual(db.messages.find_calls, [])

    def test_objectid_vs_string_conversation_id_comparison(self):
        db = self._make_db()
        res, _ = self._send(
            db,
            MessageSendRequest(conversation_id=self.conv_ab_id, message_type="text", content="OID reply", reply_to=self.msg_oid_conv_ab_id),
            self.alice_id,
        )
        self.assertEqual(res["reply_to"]["id"], self.msg_oid_conv_ab_id)
        self.assertEqual(res["reply_to"]["content"], "ObjectId conv message")
        self.assertEqual(len(db.messages.inserts), 1)


if __name__ == "__main__":
    unittest.main()
