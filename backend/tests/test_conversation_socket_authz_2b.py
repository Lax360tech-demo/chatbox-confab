"""Focused isolated security & compatibility tests for F1.4E Batch 2B (P0-H2).

Verifies conversation Socket.IO authorization:
- join_conversation: member allowed (ObjectId/string compat), non-member/missing/invalid SID/DB error denied.
- typing_start / typing_stop: unauthorized/malformed ignored, client user_name spoofing prevented (uses DB full_name).
- mark_delivered: unauthorized, cross-conversation mismatch, sender self-mark, globally deleted message denied;
  duplicate delivery idempotent; authorized recipient updates with scoped filter and emits canonical conversation_id.

Uses in-memory fake DB and captured sio calls; never touches Atlas.
"""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.sockets import socket_manager as sm


class FakeCollection:
    def __init__(self, docs=None, *, fail_find_one=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_find_one = fail_find_one
        self.updates = []

    def _matches(self, doc, query):
        return all(doc.get(k) == v for k, v in query.items())

    async def find_one(self, query, projection=None):
        if self.fail_find_one:
            raise RuntimeError("Simulated DB find_one failure")
        for doc in self.docs:
            if self._matches(doc, query):
                if projection:
                    out = {"_id": doc["_id"]} if projection.get("_id", 1) and "_id" in doc else {}
                    for k, v in projection.items():
                        if v and k in doc:
                            out[k] = copy.deepcopy(doc[k])
                    return out
                return copy.deepcopy(doc)
        return None

    async def update_one(self, query, update):
        self.updates.append((copy.deepcopy(query), copy.deepcopy(update)))
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if v not in lst:
                            lst.append(v)
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()


class FakeDB:
    def __init__(self, users=None, conversations=None, messages=None, *, fail_convs=False):
        self.users = FakeCollection(users)
        self.conversations = FakeCollection(conversations, fail_find_one=fail_convs)
        self.messages = FakeCollection(messages)


class TestConversationSocketAuthz2B(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm.sid_to_user.clear()
        self.u1 = str(ObjectId())
        self.u2 = str(ObjectId())
        self.outsider = str(ObjectId())
        self.conv_oid = ObjectId()
        self.conv_id = str(self.conv_oid)
        self.msg_oid = ObjectId()
        self.msg_id = str(self.msg_oid)
        self.users = [
            {"_id": ObjectId(self.u1), "full_name": "Alice Real"},
            {"_id": ObjectId(self.u2), "full_name": "Bob Real"},
            {"_id": ObjectId(self.outsider), "full_name": "Eve"},
        ]
        self.conv = {"_id": self.conv_oid, "participants": [self.u1, self.u2]}
        self.msg = {
            "_id": self.msg_oid,
            "conversation_id": self.conv_id,
            "sender_id": self.u1,
            "delivered_to": [],
            "status": "sent",
            "deleted_for_everyone": False,
        }

    def tearDown(self):
        sm.sid_to_user.clear()

    async def test_join_conversation_authz_and_oid_compat(self):
        db = FakeDB(users=self.users, conversations=[self.conv])
        entered = []

        async def fake_enter(s, r):
            entered.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "enter_room", side_effect=fake_enter), \
             patch.object(sm.sio, "rooms", return_value=[]):
            # Missing SID
            await sm.join_conversation("sid-missing", {"conversation_id": self.conv_id})
            # Non-member
            sm.sid_to_user["sid-eve"] = self.outsider
            await sm.join_conversation("sid-eve", {"conversation_id": self.conv_id})
            # Missing conversation
            sm.sid_to_user["sid-u1"] = self.u1
            await sm.join_conversation("sid-u1", {"conversation_id": str(ObjectId())})
            # Valid member (uppercase ObjectId hex normalized to canonical lowercase room)
            await sm.join_conversation("sid-u1", {"conversation_id": self.conv_id.upper()})
        self.assertEqual(entered, [("sid-u1", f"conv:{self.conv_id}")])

        # DB failure fails closed
        db_fail = FakeDB(users=self.users, conversations=[self.conv], fail_convs=True)
        entered_fail = []
        with patch.object(sm, "get_database", return_value=db_fail), \
             patch.object(sm.sio, "enter_room", side_effect=lambda s, r: entered_fail.append((s, r))), \
             patch.object(sm.sio, "rooms", return_value=[]):
            await sm.join_conversation("sid-u1", {"conversation_id": self.conv_id})
        self.assertEqual(entered_fail, [])

    async def test_typing_authz_malformed_and_spoof_prevention(self):
        db = FakeDB(users=self.users, conversations=[self.conv])
        emitted = []

        async def fake_emit(ev, payload, room=None, skip_sid=None, **kw):
            emitted.append((ev, copy.deepcopy(payload), room, skip_sid))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit):
            sm.sid_to_user["sid-eve"] = self.outsider
            sm.sid_to_user["sid-u1"] = self.u1
            # Malformed payloads
            await sm.typing_start("sid-u1", "not-a-dict")
            await sm.typing_stop("sid-u1", None)
            # Unauthorized non-member
            await sm.typing_start("sid-eve", {"conversation_id": self.conv_id, "user_name": "Spoof"})
            await sm.typing_stop("sid-eve", {"conversation_id": self.conv_id})
            self.assertEqual(emitted, [])

            # Authorized member with spoofed user_name -> DB full_name used
            await sm.typing_start("sid-u1", {"conversation_id": self.conv_id.upper(), "user_name": "Evil Spoof"})
            await sm.typing_stop("sid-u1", {"conversation_id": self.conv_id.upper()})

        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0][1]["user_name"], "Alice Real")
        self.assertEqual(emitted[0][1]["conversation_id"], self.conv_id)
        self.assertEqual(emitted[0][1]["is_typing"], True)
        self.assertEqual(emitted[0][2], f"conv:{self.conv_id}")
        self.assertEqual(emitted[1][1]["conversation_id"], self.conv_id)
        self.assertEqual(emitted[1][1]["is_typing"], False)

    async def test_mark_delivered_authz_cross_conv_deleted_and_idempotent(self):
        deleted_msg = dict(self.msg, _id=ObjectId(), deleted_for_everyone=True)
        db = FakeDB(users=self.users, conversations=[self.conv], messages=[self.msg, deleted_msg])
        emitted = []

        async def fake_emit(ev, payload, room=None, **kw):
            emitted.append((ev, copy.deepcopy(payload), room))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit):
            sm.sid_to_user["sid-u1"] = self.u1
            sm.sid_to_user["sid-u2"] = self.u2
            sm.sid_to_user["sid-eve"] = self.outsider

            # Non-member rejected
            await sm.mark_delivered("sid-eve", {"message_id": self.msg_id, "conversation_id": self.conv_id})
            # Cross-conversation mismatch rejected
            await sm.mark_delivered("sid-u2", {"message_id": self.msg_id, "conversation_id": str(ObjectId())})
            # Sender self-mark rejected
            await sm.mark_delivered("sid-u1", {"message_id": self.msg_id, "conversation_id": self.conv_id})
            # Globally deleted message rejected
            await sm.mark_delivered("sid-u2", {"message_id": str(deleted_msg["_id"]), "conversation_id": self.conv_id})
            self.assertEqual(db.messages.updates, [])
            self.assertEqual(emitted, [])

            # Authorized recipient succeeds with scoped update filter
            await sm.mark_delivered("sid-u2", {"message_id": self.msg_id})
            self.assertEqual(len(db.messages.updates), 1)
            self.assertEqual(db.messages.updates[0][0], {"_id": self.msg_oid, "conversation_id": self.conv_id})
            self.assertEqual(emitted[0], (
                "message_delivered",
                {"conversation_id": self.conv_id, "delivered_to_user_id": self.u2, "message_ids": [self.msg_id]},
                f"user:{self.u1}",
            ))

            # Duplicate delivery is idempotent (no second DB write)
            await sm.mark_delivered("sid-u2", {"message_id": self.msg_id})
            self.assertEqual(len(db.messages.updates), 1)


if __name__ == "__main__":
    unittest.main()
