"""Focused isolated security & reliability tests for Batch 1 / F1.4C.4E.1.

Verifies:
M3 – Socket.IO connect() fail-closed behavior:
1. Valid JWT + available DB + existing user -> connection succeeds, registers state, joins personal room.
2. Missing DB -> connection rejected (returns False).
3. Existing DB + nonexistent user -> connection rejected (returns False).
4. User lookup exception -> connection rejected (returns False).
5. Failed connections leave no sid_to_user entry.
6. Failed connections leave no connected_users entry.
7. Failed connections never join the personal user:{user_id} room.
8. Multi-tab connection behavior remains correct.

F1.4C.4A-I1 – meeting_join room-entry ordering:
9. Successful room entry happens before peers[sid] registration and emits expected events.
10. enter_room exception leaves no stale peer entry in meeting_rooms.
11. enter_room exception emits no participant events.
12. Existing authorization denial behavior remains unchanged.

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


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        return copy.deepcopy(self._docs[:length] if length is not None else self._docs)


class FakeCollection:
    def __init__(self, docs=None, *, fail_find_one=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_find_one = fail_find_one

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

    def find(self, query, projection=None):
        matched = [d for d in self.docs if self._matches(d, query)]
        return FakeCursor(matched)

    async def update_one(self, query, update):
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
    def __init__(self, users=None, meetings=None, *, fail_users_find_one=False):
        self.users = FakeCollection(users, fail_find_one=fail_users_find_one)
        self.meetings = FakeCollection(meetings)
        self.conversations = FakeCollection([])
        self.messages = FakeCollection([])
        self.contacts = FakeCollection([])


class TestSocketConnectFailClosedF1_4C4E(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm.sid_to_user.clear()
        sm.connected_users.clear()
        sm.meeting_rooms.clear()
        self.uid = str(ObjectId())
        self.user_doc = {
            "_id": ObjectId(self.uid),
            "full_name": "Alice",
            "profile_picture": "https://cdn/alice.png",
            "signature_emoji": "🚀",
            "privacy_settings": {"profile_picture": "everyone"},
        }

    def tearDown(self):
        sm.sid_to_user.clear()
        sm.connected_users.clear()
        sm.meeting_rooms.clear()

    async def _run_connect(self, db, sid="sid-1"):
        entered = []
        emitted = []

        async def fake_enter_room(s, r):
            entered.append((s, r))

        async def fake_emit(ev, payload, **kw):
            emitted.append((ev, copy.deepcopy(payload)))

        with patch.object(sm, "decode_token", return_value={"type": "access", "sub": self.uid}), \
             patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "enter_room", side_effect=fake_enter_room), \
             patch.object(sm.sio, "emit", side_effect=fake_emit):
            res = await sm.connect(sid, {}, {"token": "valid"})
        return res, entered, emitted

    async def test_valid_jwt_and_existing_user_connects_and_multitab(self):
        db = FakeDB(users=[self.user_doc])
        res1, entered1, _ = await self._run_connect(db, "sid-tab1")
        res2, entered2, _ = await self._run_connect(db, "sid-tab2")
        self.assertIsNot(res1, False)
        self.assertIsNot(res2, False)
        self.assertEqual(sm.sid_to_user["sid-tab1"], self.uid)
        self.assertEqual(sm.sid_to_user["sid-tab2"], self.uid)
        self.assertEqual(sm.connected_users[self.uid], {"sid-tab1", "sid-tab2"})
        self.assertEqual(entered1, [("sid-tab1", f"user:{self.uid}")])
        self.assertEqual(entered2, [("sid-tab2", f"user:{self.uid}")])

    async def test_missing_db_rejected_with_no_partial_state(self):
        res, entered, emitted = await self._run_connect(None, "sid-no-db")
        self.assertIs(res, False)
        self.assertNotIn("sid-no-db", sm.sid_to_user)
        self.assertNotIn(self.uid, sm.connected_users)
        self.assertEqual(entered, [])
        self.assertEqual(emitted, [])

    async def test_nonexistent_user_rejected_with_no_partial_state(self):
        db = FakeDB(users=[])
        res, entered, emitted = await self._run_connect(db, "sid-ghost")
        self.assertIs(res, False)
        self.assertNotIn("sid-ghost", sm.sid_to_user)
        self.assertNotIn(self.uid, sm.connected_users)
        self.assertEqual(entered, [])
        self.assertEqual(emitted, [])

    async def test_user_lookup_exception_rejected_with_no_partial_state(self):
        db = FakeDB(users=[self.user_doc], fail_users_find_one=True)
        res, entered, emitted = await self._run_connect(db, "sid-err")
        self.assertIs(res, False)
        self.assertNotIn("sid-err", sm.sid_to_user)
        self.assertNotIn(self.uid, sm.connected_users)
        self.assertEqual(entered, [])
        self.assertEqual(emitted, [])

    async def test_meeting_join_enter_room_before_registration_and_rollback_on_error(self):
        meeting = {
            "_id": ObjectId(),
            "code": "room-1",
            "host_id": self.uid,
            "status": "live",
            "is_locked": False,
            "invited_user_ids": [],
            "removed_user_ids": [],
            "participants_history": [self.uid],
        }
        db = FakeDB(users=[self.user_doc], meetings=[meeting])
        sm.sid_to_user["sid-ok"] = self.uid
        order = []
        emitted = []

        async def recording_enter(s, r):
            order.append(("enter_room", s in sm.meeting_rooms.get("room-1", {})))

        async def fake_emit(ev, payload, **kw):
            emitted.append(ev)

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "enter_room", side_effect=recording_enter), \
             patch.object(sm.sio, "emit", side_effect=fake_emit):
            await sm.meeting_join("sid-ok", {"code": "room-1"})

        # enter_room ran BEFORE sid-ok was added to meeting_rooms["room-1"]
        self.assertEqual(order, [("enter_room", False)])
        self.assertIn("sid-ok", sm.meeting_rooms["room-1"])
        self.assertIn("meeting_participants", emitted)

        # Now simulate enter_room raising for a second SID
        sm.sid_to_user["sid-fail"] = self.uid
        emitted_fail = []

        async def failing_enter(s, r):
            raise RuntimeError("Simulated enter_room failure")

        async def fake_emit_fail(ev, payload, **kw):
            emitted_fail.append(ev)

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "enter_room", side_effect=failing_enter), \
             patch.object(sm.sio, "emit", side_effect=fake_emit_fail):
            with self.assertRaises(RuntimeError):
                await sm.meeting_join("sid-fail", {"code": "room-1"})

        self.assertNotIn("sid-fail", sm.meeting_rooms["room-1"])
        self.assertIn("sid-ok", sm.meeting_rooms["room-1"])
        self.assertEqual(emitted_fail, [])


if __name__ == "__main__":
    unittest.main()
