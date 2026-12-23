"""Focused isolated security & compatibility tests for Batch 1 / F1.4B.1.

Verifies message mutation authorization (react, pin, delete_for='me'),
delivery/read receipt authorization, sender read/delivery non-triggering,
24-hour expiry lifecycle preservation, multi-device idempotency,
deleted_for_everyone safeguards (edit, react, pin, delivered, read),
scoped MongoDB mutation filters, and zero Socket.IO emission on rejection.

Uses in-memory fake DB objects and captured sio.emit calls; never touches Atlas.
"""
import asyncio
import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import messages as messages_api
from app.core.authz import require_conversation_member
from app.schemas.message import (
    MessageDeleteRequest,
    MessageEditRequest,
    MessageReactionRequest,
)


class FakeUpdateResult:
    def __init__(self, matched_count, modified_count=None):
        self.matched_count = matched_count
        self.modified_count = matched_count if modified_count is None else modified_count


class FakeCollection:
    def __init__(self, docs=None, *, force_zero_match=False):
        self.docs = list(docs or [])
        self.force_zero_match = force_zero_match
        self.update_filters_seen = []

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

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return copy.deepcopy(doc)
        return None

    async def update_one(self, query, update):
        self.update_filters_seen.append(copy.deepcopy(query))
        if self.force_zero_match:
            return FakeUpdateResult(0, 0)
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        arr = doc.setdefault(k, [])
                        if v not in arr:
                            arr.append(v)
                return FakeUpdateResult(1, 1)
        return FakeUpdateResult(0, 0)


class FakeDB:
    def __init__(self, conversations=None, messages=None, *, force_zero_match=False):
        self.conversations = FakeCollection(conversations)
        self.messages = FakeCollection(messages, force_zero_match=force_zero_match)


class TestMessagesAuthzF1_4B1(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        self.sender_id = str(ObjectId())
        self.recipient_id = str(ObjectId())
        self.attacker_id = str(ObjectId())
        self.conv_id = str(ObjectId())
        self.msg_id = str(ObjectId())

    def _make_world(self, *, deleted=False, read_by=None, delivered_to=None,
                    participants="DEFAULT", include_conv=True, status_val="sent",
                    viewed_at=None, expires_at=None, force_zero_match=False):
        if participants == "DEFAULT":
            participants = [self.sender_id, self.recipient_id]
        convs = []
        if include_conv:
            convs.append({
                "_id": ObjectId(self.conv_id),
                "type": "private",
                "participants": participants,
                "last_message": {"id": self.msg_id, "sender_id": self.sender_id, "sender_name": "Alice", "content": "Secret"},
            })
        msg = {
            "_id": ObjectId(self.msg_id),
            "conversation_id": self.conv_id,
            "sender_id": self.sender_id,
            "sender_name": "Alice",
            "message_type": "text",
            "content": "Secret",
            "reactions": {},
            "is_pinned": False,
            "delivered_to": list(delivered_to if delivered_to is not None else [self.sender_id]),
            "read_by": list(read_by if read_by is not None else [self.sender_id]),
            "deleted_for": [],
            "deleted_for_everyone": deleted,
            "status": status_val,
            "viewed_at": viewed_at,
            "expires_at": expires_at,
            "created_at": self.now,
        }
        return FakeDB(conversations=convs, messages=[msg], force_zero_match=force_zero_match)

    def _run(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(messages_api, "get_database", return_value=db), \
                 patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    # ---- Helper tests ----
    def test_require_conversation_member_edge_cases(self):
        # ObjectId participant normalized to string
        db = self._make_world(participants=[ObjectId(self.sender_id), ObjectId(self.recipient_id)])
        conv = asyncio.run(require_conversation_member(db, self.conv_id, self.recipient_id))
        self.assertEqual(str(conv["_id"]), self.conv_id)

        # Malformed participants field fails closed (403)
        db_bad = self._make_world(participants="not-a-list")
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(require_conversation_member(db_bad, self.conv_id, self.recipient_id))
        self.assertEqual(ctx.exception.status_code, 403)

        # Missing conversation returns 404
        db_missing = self._make_world(include_conv=False)
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(require_conversation_member(db_missing, self.conv_id, self.recipient_id))
        self.assertEqual(ctx2.exception.status_code, 404)

    # ---- 403 non-member matrix (zero DB write, zero socket emit) ----
    def test_non_member_rejected_on_all_five_endpoints(self):
        ops = [
            ("react", lambda: messages_api.react_to_message(self.msg_id, MessageReactionRequest(emoji="👍"), current_user_id=self.attacker_id)),
            ("pin", lambda: messages_api.toggle_pin_message(self.msg_id, current_user_id=self.attacker_id)),
            ("delete_me", lambda: messages_api.delete_message(self.msg_id, MessageDeleteRequest(delete_for="me"), current_user_id=self.attacker_id)),
            ("delivered", lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.attacker_id)),
            ("read", lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.attacker_id)),
        ]
        for name, op in ops:
            with self.subTest(op=name):
                db = self._make_world()
                before = copy.deepcopy(db.messages.docs[0])
                emitted = []

                async def fake_emit(event, data, room=None, **kwargs):
                    emitted.append({"event": event, "data": data, "room": room})

                async def invoke():
                    with patch.object(messages_api, "get_database", return_value=db), \
                         patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                        return await op()

                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(invoke())
                self.assertEqual(ctx.exception.status_code, 403)
                self.assertEqual(db.messages.docs[0], before)
                self.assertEqual(db.messages.update_filters_seen, [])
                self.assertEqual(emitted, [])

    # ---- 404 missing message & missing parent conversation ----
    def test_missing_message_and_missing_parent_conversation(self):
        db_empty = FakeDB(conversations=[], messages=[])
        missing_id = str(ObjectId())
        for op in (
            lambda: messages_api.react_to_message(missing_id, MessageReactionRequest(emoji="👍"), current_user_id=self.recipient_id),
            lambda: messages_api.toggle_pin_message(missing_id, current_user_id=self.recipient_id),
            lambda: messages_api.delete_message(missing_id, MessageDeleteRequest(delete_for="me"), current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_delivered(missing_id, current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_read(missing_id, current_user_id=self.recipient_id),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._run(db_empty, op)
            self.assertEqual(ctx.exception.status_code, 404)

        # Message exists but parent conversation is missing -> 404, zero writes/emits
        db_orphan = self._make_world(include_conv=False)
        for op in (
            lambda: messages_api.react_to_message(self.msg_id, MessageReactionRequest(emoji="👍"), current_user_id=self.recipient_id),
            lambda: messages_api.toggle_pin_message(self.msg_id, current_user_id=self.recipient_id),
            lambda: messages_api.delete_message(self.msg_id, MessageDeleteRequest(delete_for="me"), current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.recipient_id),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._run(db_orphan, op)
            self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(db_orphan.messages.update_filters_seen, [])

    # ---- deleted_for_everyone safeguards ----
    def test_deleted_for_everyone_blocks_edit_react_pin_delivered_read(self):
        db = self._make_world(deleted=True)
        ops = [
            ("edit", lambda: messages_api.edit_message(self.msg_id, MessageEditRequest(content="new"), current_user_id=self.sender_id)),
            ("react", lambda: messages_api.react_to_message(self.msg_id, MessageReactionRequest(emoji="❤️"), current_user_id=self.recipient_id)),
            ("pin", lambda: messages_api.toggle_pin_message(self.msg_id, current_user_id=self.recipient_id)),
            ("delivered", lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.recipient_id)),
            ("read", lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.recipient_id)),
        ]
        for name, op in ops:
            with self.subTest(op=name):
                with self.assertRaises(HTTPException) as ctx:
                    self._run(db, op)
                self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(db.messages.update_filters_seen, [])

    # ---- Authorized mutation & scoped update filter tests ----
    def test_authorized_react_pin_delete_me_and_everyone(self):
        db = self._make_world()

        # React
        res, emitted = self._run(
            db, lambda: messages_api.react_to_message(self.msg_id, MessageReactionRequest(emoji="🔥"), current_user_id=self.recipient_id)
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["reactions"], {"🔥": [self.recipient_id]})
        self.assertEqual(db.messages.update_filters_seen[-1]["conversation_id"], self.conv_id)
        self.assertEqual(emitted[0]["event"], "message_reaction")
        self.assertEqual({e["room"] for e in emitted}, {f"user:{self.sender_id}", f"user:{self.recipient_id}"})

        # Pin / unpin
        res_p, emitted_p = self._run(
            db, lambda: messages_api.toggle_pin_message(self.msg_id, current_user_id=self.recipient_id)
        )
        self.assertTrue(res_p["is_pinned"])
        self.assertEqual(db.messages.update_filters_seen[-1]["conversation_id"], self.conv_id)
        self.assertEqual(emitted_p[0]["event"], "message_pinned")

        # Delete for me (participant allowed)
        res_dm, emitted_dm = self._run(
            db, lambda: messages_api.delete_message(self.msg_id, MessageDeleteRequest(delete_for="me"), current_user_id=self.recipient_id)
        )
        self.assertTrue(res_dm["success"])
        self.assertIn(self.recipient_id, db.messages.docs[0]["deleted_for"])
        self.assertEqual(db.messages.update_filters_seen[-1]["conversation_id"], self.conv_id)
        self.assertEqual([e["room"] for e in emitted_dm], [f"user:{self.recipient_id}"])

        # Delete for everyone: recipient forbidden (sender-only preserved)
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db, lambda: messages_api.delete_message(self.msg_id, MessageDeleteRequest(delete_for="everyone"), current_user_id=self.recipient_id)
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Delete for everyone: sender succeeds
        res_de, emitted_de = self._run(
            db, lambda: messages_api.delete_message(self.msg_id, MessageDeleteRequest(delete_for="everyone"), current_user_id=self.sender_id)
        )
        self.assertTrue(res_de["success"])
        self.assertTrue(db.messages.docs[0]["deleted_for_everyone"])
        self.assertEqual(db.messages.update_filters_seen[-1]["conversation_id"], self.conv_id)
        self.assertTrue(any(e["event"] == "message_deleted" for e in emitted_de))

    # ---- Read receipt, sender guard, 24h expiry & multi-device idempotency ----
    def test_read_receipt_sender_blocked_and_recipient_24h_expiry_preserved(self):
        db = self._make_world()

        # Sender reading own message: no read receipt, no expires_at, no emit
        res_self, emitted_self = self._run(
            db, lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.sender_id)
        )
        self.assertTrue(res_self["success"])
        self.assertIsNone(db.messages.docs[0]["expires_at"])
        self.assertIsNone(db.messages.docs[0]["viewed_at"])
        self.assertEqual(db.messages.docs[0]["status"], "sent")
        self.assertEqual(emitted_self, [])
        self.assertEqual(db.messages.update_filters_seen, [])

        # First legitimate recipient read: sets viewed_at, expires_at ≈ +24h, status="read"
        before_read = datetime.now(timezone.utc)
        res_r, emitted_r = self._run(
            db, lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.recipient_id)
        )
        after_read = datetime.now(timezone.utc)
        self.assertTrue(res_r["success"])
        msg_after = db.messages.docs[0]
        self.assertIn(self.recipient_id, msg_after["read_by"])
        self.assertIn(self.recipient_id, msg_after["delivered_to"])
        self.assertEqual(msg_after["status"], "read")
        self.assertGreaterEqual(msg_after["expires_at"], before_read + timedelta(hours=24))
        self.assertLessEqual(msg_after["expires_at"], after_read + timedelta(hours=24))
        self.assertEqual(db.messages.update_filters_seen[-1]["conversation_id"], self.conv_id)
        self.assertTrue(any(e["event"] == "message_read" for e in emitted_r))

        # Second device of same recipient: idempotent (no expiry shift, no duplicate emit)
        original_expires = msg_after["expires_at"]
        res_r2, emitted_r2 = self._run(
            db, lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.recipient_id)
        )
        self.assertTrue(res_r2["success"])
        self.assertEqual(db.messages.docs[0]["expires_at"], original_expires)
        self.assertEqual(emitted_r2, [])

    # ---- Delivered receipt: sender no-op, recipient idempotent ----
    def test_delivered_receipt_sender_noop_and_recipient_idempotent(self):
        db = self._make_world()

        res_s, emitted_s = self._run(
            db, lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.sender_id)
        )
        self.assertTrue(res_s["success"])
        self.assertEqual(emitted_s, [])
        self.assertEqual(db.messages.update_filters_seen, [])

        res_1, emitted_1 = self._run(
            db, lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.recipient_id)
        )
        self.assertTrue(res_1["success"])
        self.assertIn(self.recipient_id, db.messages.docs[0]["delivered_to"])
        self.assertEqual(db.messages.docs[0]["status"], "delivered")
        self.assertTrue(any(e["event"] == "message_delivered" for e in emitted_1))

        # Repeated delivery call by same recipient is idempotent
        res_2, emitted_2 = self._run(
            db, lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.recipient_id)
        )
        self.assertTrue(res_2["success"])
        self.assertEqual(emitted_2, [])

    # ---- Zero matched_count (concurrent delete/race) prevents emitting success events ----
    def test_zero_matched_count_blocks_socket_emit(self):
        db = self._make_world(force_zero_match=True)
        for op in (
            lambda: messages_api.react_to_message(self.msg_id, MessageReactionRequest(emoji="👍"), current_user_id=self.recipient_id),
            lambda: messages_api.toggle_pin_message(self.msg_id, current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_delivered(self.msg_id, current_user_id=self.recipient_id),
            lambda: messages_api.mark_message_read(self.msg_id, current_user_id=self.recipient_id),
        ):
            emitted = []

            async def fake_emit(event, data, room=None, **kwargs):
                emitted.append({"event": event})

            async def run():
                with patch.object(messages_api, "get_database", return_value=db), \
                     patch.object(messages_api.sio, "emit", side_effect=fake_emit):
                    return await op()

            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(run())
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(emitted, [])


if __name__ == "__main__":
    unittest.main()
