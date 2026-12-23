"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.4B.

Verifies:
meeting_signal authorization:
1. Unauthenticated sender is rejected.
2. Missing/malformed sender mapping is rejected.
3. Sender not in requested meeting is rejected.
4. Sender in meeting A cannot signal target in meeting B.
5. Arbitrary connected SID outside meeting is rejected.
6. Removed sender is rejected.
7. Removed target is rejected.
8. Missing meeting is rejected.
9. Ended meeting is rejected.
10. Database unavailable / lookup failure fails closed.
11. Missing, blank, malformed, or self target SID is rejected.
12. Valid participant-to-participant signaling succeeds.
13. Valid host-to-participant signaling succeeds.
14. Unauthorized signaling never reaches the target.

Multi-tab remove_peer eviction:
15. Removing a user with one SID evicts that SID.
16. Removing a user with multiple SIDs evicts ALL their SIDs in that meeting.
17. Other participants remain connected.
18. Same user in another unrelated meeting is NOT evicted.
19. Database removal failure causes zero eviction.
20. Removed participant cannot signal after eviction.
21. One SID emit failure does not block evicting remaining matching SIDs.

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
    def __init__(self, docs=None, *, fail_find_one=False, fail_update_one=False, matched_count=1):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_find_one = fail_find_one
        self.fail_update_one = fail_update_one
        self.matched_count = matched_count
        self.updates = []

    def _matches(self, doc, query):
        return all(doc.get(k) == v for k, v in query.items())

    async def find_one(self, query, projection=None):
        if self.fail_find_one:
            raise RuntimeError("Simulated DB find_one failure")
        for doc in self.docs:
            if self._matches(doc, query):
                if projection:
                    out = {"_id": doc["_id"]} if "_id" in doc else {}
                    for k, v in projection.items():
                        if v and k in doc:
                            out[k] = copy.deepcopy(doc[k])
                    return out
                return copy.deepcopy(doc)
        return None

    async def update_one(self, query, update):
        if self.fail_update_one:
            raise RuntimeError("Simulated DB update_one failure")
        self.updates.append((copy.deepcopy(query), copy.deepcopy(update)))
        for doc in self.docs:
            if self._matches(doc, query):
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if v not in lst:
                            lst.append(v)
                if "$pull" in update:
                    for k, v in update["$pull"].items():
                        if isinstance(doc.get(k), list):
                            doc[k] = [i for i in doc[k] if i != v]
                return type("Res", (), {"matched_count": self.matched_count, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()


class FakeDB:
    def __init__(self, meetings=None, *, fail_find_one=False, fail_update_one=False, matched_count=1):
        self.meetings = FakeCollection(
            meetings,
            fail_find_one=fail_find_one,
            fail_update_one=fail_update_one,
            matched_count=matched_count,
        )


def _make_peer(sid, uid, *, is_host=False):
    return {
        "sid": sid,
        "user_id": str(uid),
        "name": "Peer",
        "avatar": "",
        "emoji": "🚀",
        "mic_on": True,
        "cam_on": True,
        "screen_sharing": False,
        "hand_raised": False,
        "is_host": is_host,
    }


def _make_meeting(code, host_id, **overrides):
    doc = {
        "_id": ObjectId(),
        "code": code,
        "host_id": str(host_id),
        "status": "live",
        "invited_user_ids": [],
        "removed_user_ids": [],
    }
    doc.update(overrides)
    return doc


class TestMeetingSignalAndEvictionF1_4C4B(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()
        self.host_id = str(ObjectId())
        self.p1_id = str(ObjectId())
        self.p2_id = str(ObjectId())
        self.outsider_id = str(ObjectId())

    def tearDown(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()

    async def _run_signal(self, db, sid, data):
        emitted = []

        async def fake_emit(event, payload, to=None, room=None, **kw):
            emitted.append((event, copy.deepcopy(payload), to, room))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit):
            await sm.meeting_signal(sid, data)
        return emitted

    def _seed_room(self, code="room-a"):
        sm.sid_to_user["sid-host"] = self.host_id
        sm.sid_to_user["sid-p1"] = self.p1_id
        sm.sid_to_user["sid-p2"] = self.p2_id
        sm.meeting_rooms[code] = {
            "sid-host": _make_peer("sid-host", self.host_id, is_host=True),
            "sid-p1": _make_peer("sid-p1", self.p1_id),
            "sid-p2": _make_peer("sid-p2", self.p2_id),
        }

    async def test_unauthenticated_and_malformed_sender_rejected(self):
        self._seed_room("room-a")
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)])
        sig = {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp", "sdp": {}}}
        self.assertEqual(await self._run_signal(db, "sid-unknown", sig), [])

        sm.sid_to_user["sid-bad"] = "not-an-oid"
        sm.meeting_rooms["room-a"]["sid-bad"] = _make_peer("sid-bad", "not-an-oid")
        self.assertEqual(await self._run_signal(db, "sid-bad", sig), [])

    async def test_sender_not_in_meeting_rejected(self):
        self._seed_room("room-a")
        sm.sid_to_user["sid-out"] = self.outsider_id
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)])
        emitted = await self._run_signal(db, "sid-out", {"code": "room-a", "target_sid": "sid-p1", "signal": {"type": "sdp"}})
        self.assertEqual(emitted, [])

    async def test_cross_meeting_and_arbitrary_sid_rejected(self):
        self._seed_room("room-a")
        sm.sid_to_user["sid-b"] = self.outsider_id
        sm.meeting_rooms["room-b"] = {"sid-b": _make_peer("sid-b", self.outsider_id)}
        sm.sid_to_user["sid-arb"] = str(ObjectId())
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id), _make_meeting("room-b", self.outsider_id)])

        # Cross-meeting target
        self.assertEqual(
            await self._run_signal(db, "sid-p1", {"code": "room-a", "target_sid": "sid-b", "signal": {"type": "sdp"}}),
            [],
        )
        # Arbitrary connected SID outside meeting
        self.assertEqual(
            await self._run_signal(db, "sid-p1", {"code": "room-a", "target_sid": "sid-arb", "signal": {"type": "sdp"}}),
            [],
        )

    async def test_removed_sender_and_removed_target_rejected(self):
        self._seed_room("room-a")
        db_sender = FakeDB(meetings=[_make_meeting("room-a", self.host_id, removed_user_ids=[self.p1_id])])
        self.assertEqual(
            await self._run_signal(db_sender, "sid-p1", {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp"}}),
            [],
        )
        db_target = FakeDB(meetings=[_make_meeting("room-a", self.host_id, removed_user_ids=[self.p2_id])])
        self.assertEqual(
            await self._run_signal(db_target, "sid-p1", {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp"}}),
            [],
        )

    async def test_missing_ended_meeting_and_db_failures_fail_closed(self):
        self._seed_room("room-a")
        sig = {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp"}}
        self.assertEqual(await self._run_signal(None, "sid-p1", sig), [])
        self.assertEqual(await self._run_signal(FakeDB(meetings=[]), "sid-p1", sig), [])
        self.assertEqual(await self._run_signal(FakeDB(meetings=[_make_meeting("room-a", self.host_id, status="ended")]), "sid-p1", sig), [])
        self.assertEqual(await self._run_signal(FakeDB(meetings=[_make_meeting("room-a", self.host_id)], fail_find_one=True), "sid-p1", sig), [])
        self.assertEqual(await self._run_signal(FakeDB(meetings=[_make_meeting("room-a", self.host_id, removed_user_ids="bad")]), "sid-p1", sig), [])

    async def test_missing_blank_malformed_or_self_target_rejected(self):
        self._seed_room("room-a")
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)])
        for bad_target in (None, "", "   ", 123, "sid-p1"):
            with self.subTest(bad_target=repr(bad_target)):
                emitted = await self._run_signal(db, "sid-p1", {"code": "room-a", "target_sid": bad_target, "signal": {"type": "sdp"}})
                self.assertEqual(emitted, [])

    async def test_valid_participant_and_host_signaling_succeed(self):
        self._seed_room("room-a")
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)])
        sig_payload = {"type": "sdp", "sdp": {"type": "offer", "sdp": "v=0"}}

        em1 = await self._run_signal(db, "sid-p1", {"code": "room-a", "target_sid": "sid-p2", "signal": sig_payload})
        self.assertEqual(em1, [("meeting_signal", {"code": "room-a", "from_sid": "sid-p1", "signal": sig_payload}, "sid-p2", None)])

        em2 = await self._run_signal(db, "sid-host", {"code": "room-a", "target_sid": "sid-p1", "signal": sig_payload})
        self.assertEqual(em2, [("meeting_signal", {"code": "room-a", "from_sid": "sid-host", "signal": sig_payload}, "sid-p1", None)])

    async def test_remove_peer_evicts_single_sid(self):
        self._seed_room("room-a")
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id, invited_user_ids=[self.p1_id])])
        emitted, left_rooms = [], []

        async def fake_emit(ev, payload, to=None, room=None, **kw):
            emitted.append((ev, copy.deepcopy(payload), to, room))

        async def fake_leave(s, r):
            left_rooms.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit), \
             patch.object(sm.sio, "leave_room", side_effect=fake_leave):
            await sm.meeting_host_action("sid-host", {"code": "room-a", "action": "remove_peer", "target_sid": "sid-p1"})

        self.assertNotIn("sid-p1", sm.meeting_rooms["room-a"])
        self.assertIn("sid-host", sm.meeting_rooms["room-a"])
        self.assertIn("sid-p2", sm.meeting_rooms["room-a"])
        self.assertEqual(left_rooms, [("sid-p1", "meeting:room-a")])
        self.assertIn(("meeting_removed", {"code": "room-a", "reason": "Removed by the host"}, "sid-p1", None), emitted)

    async def test_remove_peer_evicts_all_sids_in_same_meeting_only(self):
        self._seed_room("room-a")
        # Add second tab for p1 in room-a, AND a session for p1 in unrelated room-b
        sm.sid_to_user["sid-p1-tab2"] = self.p1_id
        sm.meeting_rooms["room-a"]["sid-p1-tab2"] = _make_peer("sid-p1-tab2", self.p1_id)
        sm.sid_to_user["sid-p1-roomb"] = self.p1_id
        sm.meeting_rooms["room-b"] = {"sid-p1-roomb": _make_peer("sid-p1-roomb", self.p1_id)}

        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id, invited_user_ids=[self.p1_id])])
        emitted, left_rooms = [], []

        async def fake_emit(ev, payload, to=None, room=None, **kw):
            emitted.append((ev, copy.deepcopy(payload), to, room))

        async def fake_leave(s, r):
            left_rooms.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit), \
             patch.object(sm.sio, "leave_room", side_effect=fake_leave):
            await sm.meeting_host_action("sid-host", {"code": "room-a", "action": "remove_peer", "target_sid": "sid-p1"})

        # Both tabs in room-a evicted; p2 & host intact; p1 in room-b untouched
        self.assertNotIn("sid-p1", sm.meeting_rooms["room-a"])
        self.assertNotIn("sid-p1-tab2", sm.meeting_rooms["room-a"])
        self.assertIn("sid-host", sm.meeting_rooms["room-a"])
        self.assertIn("sid-p2", sm.meeting_rooms["room-a"])
        self.assertIn("sid-p1-roomb", sm.meeting_rooms["room-b"])
        self.assertEqual(set(left_rooms), {("sid-p1", "meeting:room-a"), ("sid-p1-tab2", "meeting:room-a")})

        # Neither evicted tab can signal afterward
        self.assertEqual(await self._run_signal(db, "sid-p1", {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp"}}), [])
        self.assertEqual(await self._run_signal(db, "sid-p1-tab2", {"code": "room-a", "target_sid": "sid-p2", "signal": {"type": "sdp"}}), [])

    async def test_remove_peer_db_failure_causes_no_eviction(self):
        self._seed_room("room-a")
        sm.sid_to_user["sid-p1-tab2"] = self.p1_id
        sm.meeting_rooms["room-a"]["sid-p1-tab2"] = _make_peer("sid-p1-tab2", self.p1_id)
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)], fail_update_one=True)
        emitted, left_rooms = [], []

        async def fake_emit(ev, payload, **kw):
            emitted.append(ev)

        async def fake_leave(s, r):
            left_rooms.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit), \
             patch.object(sm.sio, "leave_room", side_effect=fake_leave):
            await sm.meeting_host_action("sid-host", {"code": "room-a", "action": "remove_peer", "target_sid": "sid-p1"})

        self.assertIn("sid-p1", sm.meeting_rooms["room-a"])
        self.assertIn("sid-p1-tab2", sm.meeting_rooms["room-a"])
        self.assertEqual(emitted, [])
        self.assertEqual(left_rooms, [])

    async def test_emit_failure_on_first_sid_still_evicts_second_sid(self):
        self._seed_room("room-a")
        sm.sid_to_user["sid-p1-tab2"] = self.p1_id
        sm.meeting_rooms["room-a"]["sid-p1-tab2"] = _make_peer("sid-p1-tab2", self.p1_id)
        db = FakeDB(meetings=[_make_meeting("room-a", self.host_id)])
        left_rooms = []

        async def flaky_emit(ev, payload, to=None, **kw):
            if ev == "meeting_removed" and to == "sid-p1":
                raise RuntimeError("Transient emit failure")

        async def fake_leave(s, r):
            left_rooms.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=flaky_emit), \
             patch.object(sm.sio, "leave_room", side_effect=fake_leave):
            await sm.meeting_host_action("sid-host", {"code": "room-a", "action": "remove_peer", "target_sid": "sid-p1"})

        self.assertNotIn("sid-p1", sm.meeting_rooms["room-a"])
        self.assertNotIn("sid-p1-tab2", sm.meeting_rooms["room-a"])
        self.assertEqual(set(left_rooms), {("sid-p1", "meeting:room-a"), ("sid-p1-tab2", "meeting:room-a")})


if __name__ == "__main__":
    unittest.main()
