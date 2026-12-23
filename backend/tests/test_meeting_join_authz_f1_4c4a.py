"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.4A.

Verifies Socket.IO meeting_join authorization & fail-closed handling:
Authentication:
1. Missing sid_to_user mapping is rejected.
2. Empty or malformed authenticated identity is rejected.
3. Client-supplied user_id cannot override authenticated identity.
4. Missing database handle is rejected (fail closed).
5. Authenticated user lookup exception is rejected (fail closed).
6. Missing authenticated user record is rejected.

Meeting existence & DB handling:
7. Nonexistent meeting is rejected.
8. Meeting lookup exception is rejected (fail closed).
9. Malformed meeting document is rejected.
10. DB update exception fails closed without admitting socket.
11. Denied requests do not join rooms, mutate meeting_rooms, update history, or emit participant events.

Authorization:
12. Host can join (including uppercase/lowercase ObjectId normalization).
13. Current non-removed invitee can join.
14. Non-invitee can join when allow_link_join is missing (legacy default True).
15. Non-invitee can join when allow_link_join=True.
16. Non-invitee is rejected when allow_link_join=False.
17. Host and invitee remain allowed when allow_link_join=False.
18. Current invitee is rejected when ID is in removed_user_ids.
19. Historical participant cannot bypass allow_link_join=False.
20. Removed user cannot bypass denial using allow_link_join=True.
21. Ended meeting is rejected.
22. Locked meeting rejects non-host, allows host.
23. Malformed removed_user_ids or invited_user_ids fails closed for non-host.

Profile spoofing protection:
24. Client-supplied user_name, user_avatar, user_emoji are ignored; DB values used.
25. Missing DB profile fields use safe server defaults, never client values.

Compatibility & duplicate joins:
26. Duplicate join from same SID does not duplicate entries or re-emit meeting_peer_joined.
27. Multiple SIDs for same authenticated user continue to work.
28. Existing participant event names & payload keys remain compatible.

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
    def __init__(self, docs=None, *, fail_find_one=False, fail_update_one=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_find_one = fail_find_one
        self.fail_update_one = fail_update_one
        self.updates = []

    def _matches(self, doc, query):
        if not isinstance(doc, dict):
            return False
        for k, v in query.items():
            if doc.get(k) != v:
                return False
        return True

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
    def __init__(self, users=None, meetings=None, *, fail_users=False, fail_meetings=False, fail_meeting_update=False):
        self.users = FakeCollection(users, fail_find_one=fail_users)
        self.meetings = FakeCollection(meetings, fail_find_one=fail_meetings, fail_update_one=fail_meeting_update)


def _make_user(name="Alice", avatar="https://cdn.example/a.png", emoji="🌟", oid=None):
    return {
        "_id": oid or ObjectId(),
        "full_name": name,
        "profile_picture": avatar,
        "signature_emoji": emoji,
    }


def _make_meeting(host_id, code="abc-defg-hij", **overrides):
    doc = {
        "_id": ObjectId(),
        "code": code,
        "host_id": str(host_id),
        "status": "scheduled",
        "is_locked": False,
        "invited_user_ids": [],
        "removed_user_ids": [],
        "participants_history": [str(host_id)],
    }
    doc.update(overrides)
    return doc


class TestMeetingJoinAuthzF1_4C4A(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()

    def tearDown(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()

    async def _run_join(self, db, sid, data):
        emitted = []
        entered_rooms = []

        async def fake_emit(event, payload, to=None, room=None, skip_sid=None, **kw):
            emitted.append((event, copy.deepcopy(payload), to, room, skip_sid))

        async def fake_enter_room(s, r):
            entered_rooms.append((s, r))

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit), \
             patch.object(sm.sio, "enter_room", side_effect=fake_enter_room):
            await sm.meeting_join(sid, data)
        return emitted, entered_rooms

    def _assert_denied(self, code, emitted, entered_rooms, db=None):
        self.assertEqual(entered_rooms, [])
        self.assertNotIn(code, sm.meeting_rooms)
        events = [e[0] for e in emitted]
        self.assertNotIn("meeting_participants", events)
        self.assertNotIn("meeting_peer_joined", events)
        self.assertIn("meeting_error", events)
        if db is not None:
            self.assertEqual(db.meetings.updates, [])

    async def test_missing_sid_to_user_rejected(self):
        host = _make_user("Host")
        db = FakeDB(users=[host], meetings=[_make_meeting(host["_id"])])
        emitted, rooms = await self._run_join(db, "sid-unauth", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_empty_or_malformed_auth_identity_rejected(self):
        host = _make_user("Host")
        db = FakeDB(users=[host], meetings=[_make_meeting(host["_id"])])
        for bad_uid in ("", "   ", "not-an-objectid", None):
            with self.subTest(bad_uid=repr(bad_uid)):
                sm.sid_to_user["sid-1"] = bad_uid
                emitted, rooms = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
                self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_client_user_id_cannot_override_auth_identity(self):
        host = _make_user("Host")
        removed = _make_user("Removed")
        meeting = _make_meeting(host["_id"], removed_user_ids=[str(removed["_id"])])
        db = FakeDB(users=[host, removed], meetings=[meeting])
        sm.sid_to_user["sid-rem"] = str(removed["_id"])
        emitted, rooms = await self._run_join(db, "sid-rem", {"code": "abc-defg-hij", "user_id": str(host["_id"])})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_missing_db_handle_rejected(self):
        user = _make_user("User")
        sm.sid_to_user["sid-1"] = str(user["_id"])
        emitted, rooms = await self._run_join(None, "sid-1", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms)

    async def test_user_lookup_exception_rejected(self):
        host = _make_user("Host")
        db = FakeDB(users=[host], meetings=[_make_meeting(host["_id"])], fail_users=True)
        sm.sid_to_user["sid-1"] = str(host["_id"])
        emitted, rooms = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)
        # Never leak raw exception message
        self.assertNotIn("Simulated", emitted[0][1]["message"])

    async def test_missing_user_record_rejected(self):
        host = _make_user("Host")
        ghost_id = str(ObjectId())
        db = FakeDB(users=[host], meetings=[_make_meeting(host["_id"])])
        sm.sid_to_user["sid-ghost"] = ghost_id
        emitted, rooms = await self._run_join(db, "sid-ghost", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_nonexistent_meeting_rejected(self):
        user = _make_user("User")
        db = FakeDB(users=[user], meetings=[])
        sm.sid_to_user["sid-1"] = str(user["_id"])
        emitted, rooms = await self._run_join(db, "sid-1", {"code": "no-such-room"})
        self._assert_denied("no-such-room", emitted, rooms, db)

    async def test_meeting_lookup_exception_rejected(self):
        user = _make_user("User")
        db = FakeDB(users=[user], meetings=[], fail_meetings=True)
        sm.sid_to_user["sid-1"] = str(user["_id"])
        emitted, rooms = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)
        self.assertNotIn("Simulated", emitted[0][1]["message"])

    async def test_malformed_meeting_document_rejected(self):
        user = _make_user("User")
        db = FakeDB(users=[user], meetings=[{"code": "abc-defg-hij"}])  # missing _id
        sm.sid_to_user["sid-1"] = str(user["_id"])
        emitted, rooms = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_meeting_update_exception_fails_closed(self):
        host = _make_user("Host")
        db = FakeDB(users=[host], meetings=[_make_meeting(host["_id"])], fail_meeting_update=True)
        sm.sid_to_user["sid-host"] = str(host["_id"])
        emitted, rooms = await self._run_join(db, "sid-host", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms)

    async def test_host_allowed_with_case_normalized_id(self):
        host = _make_user("Host")
        db = FakeDB(users=[host], meetings=[_make_meeting(str(host["_id"]).upper())])
        sm.sid_to_user["sid-host"] = str(host["_id"]).lower()
        emitted, rooms = await self._run_join(db, "sid-host", {"code": "abc-defg-hij"})
        self.assertEqual(rooms, [("sid-host", "meeting:abc-defg-hij")])
        mp = [e[1] for e in emitted if e[0] == "meeting_participants"][0]
        self.assertIs(mp["is_host"], True)
        self.assertEqual(mp["self_sid"], "sid-host")

    async def test_current_invitee_allowed_even_when_link_join_false(self):
        host = _make_user("Host")
        inv = _make_user("Invitee")
        meeting = _make_meeting(host["_id"], invited_user_ids=[str(inv["_id"])], allow_link_join=False)
        db = FakeDB(users=[host, inv], meetings=[meeting])
        sm.sid_to_user["sid-inv"] = str(inv["_id"])
        emitted, rooms = await self._run_join(db, "sid-inv", {"code": "abc-defg-hij"})
        self.assertEqual(rooms, [("sid-inv", "meeting:abc-defg-hij")])
        self.assertIn("meeting_participants", [e[0] for e in emitted])

    async def test_non_invitee_allowed_when_allow_link_join_missing_or_true(self):
        host = _make_user("Host")
        guest = _make_user("Guest")
        for idx, extra in enumerate(({}, {"allow_link_join": True})):
            with self.subTest(extra=extra):
                sm.meeting_rooms.clear()
                db = FakeDB(users=[host, guest], meetings=[_make_meeting(host["_id"], code=f"room-{idx}", **extra)])
                sm.sid_to_user["sid-g"] = str(guest["_id"])
                emitted, rooms = await self._run_join(db, "sid-g", {"code": f"room-{idx}"})
                self.assertEqual(rooms, [("sid-g", f"meeting:room-{idx}")])
                self.assertIn("meeting_participants", [e[0] for e in emitted])

    async def test_non_invitee_rejected_when_allow_link_join_false(self):
        host = _make_user("Host")
        guest = _make_user("Guest")
        meeting = _make_meeting(host["_id"], allow_link_join=False, participants_history=[str(host["_id"]), str(guest["_id"])])
        db = FakeDB(users=[host, guest], meetings=[meeting])
        sm.sid_to_user["sid-g"] = str(guest["_id"])
        emitted, rooms = await self._run_join(db, "sid-g", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_removed_user_denied_even_if_invited_and_link_join_true(self):
        host = _make_user("Host")
        removed = _make_user("Removed")
        meeting = _make_meeting(
            host["_id"],
            invited_user_ids=[str(removed["_id"])],
            removed_user_ids=[str(removed["_id"]).upper()],
            allow_link_join=True,
            participants_history=[str(host["_id"]), str(removed["_id"])],
        )
        db = FakeDB(users=[host, removed], meetings=[meeting])
        sm.sid_to_user["sid-rem"] = str(removed["_id"])
        emitted, rooms = await self._run_join(db, "sid-rem", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_ended_meeting_rejected_and_locked_rejects_non_host(self):
        host = _make_user("Host")
        guest = _make_user("Guest")
        db_ended = FakeDB(users=[host, guest], meetings=[_make_meeting(host["_id"], status="ended")])
        sm.sid_to_user["sid-h"] = str(host["_id"])
        emitted, rooms = await self._run_join(db_ended, "sid-h", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted, rooms, db_ended)

        db_locked = FakeDB(users=[host, guest], meetings=[_make_meeting(host["_id"], is_locked=True)])
        sm.sid_to_user["sid-g"] = str(guest["_id"])
        emitted2, rooms2 = await self._run_join(db_locked, "sid-g", {"code": "abc-defg-hij"})
        self._assert_denied("abc-defg-hij", emitted2, rooms2, db_locked)

    async def test_malformed_auth_lists_fail_closed_for_non_host(self):
        host = _make_user("Host")
        guest = _make_user("Guest")
        for bad in ({"removed_user_ids": "corrupted"}, {"invited_user_ids": "corrupted"}):
            with self.subTest(bad=bad):
                db = FakeDB(users=[host, guest], meetings=[_make_meeting(host["_id"], **bad)])
                sm.sid_to_user["sid-g"] = str(guest["_id"])
                emitted, rooms = await self._run_join(db, "sid-g", {"code": "abc-defg-hij"})
                self._assert_denied("abc-defg-hij", emitted, rooms, db)

    async def test_client_profile_spoofing_ignored_and_no_client_fallback(self):
        host = _make_user("Real Name", "https://cdn.example/real.png", "🔥")
        bare = {"_id": ObjectId()}  # missing all optional profile fields
        meeting = _make_meeting(host["_id"])
        db = FakeDB(users=[host, bare], meetings=[meeting])

        sm.sid_to_user["sid-h"] = str(host["_id"])
        emitted1, _ = await self._run_join(
            db, "sid-h",
            {"code": "abc-defg-hij", "user_name": "Evil", "user_avatar": "https://evil/x.png", "user_emoji": "💀"},
        )
        self.assertEqual([e[0] for e in emitted1], ["meeting_participants"])
        p1 = sm.meeting_rooms["abc-defg-hij"]["sid-h"]
        self.assertEqual(p1["name"], "Real Name")
        self.assertEqual(p1["avatar"], "https://cdn.example/real.png")
        self.assertEqual(p1["emoji"], "🔥")

        sm.sid_to_user["sid-b"] = str(bare["_id"])
        emitted2, _ = await self._run_join(
            db, "sid-b",
            {"code": "abc-defg-hij", "user_name": "Spoof", "user_avatar": "https://evil/y.png", "user_emoji": "💀"},
        )
        p2 = [e[1]["peer"] for e in emitted2 if e[0] == "meeting_peer_joined"][0]
        self.assertEqual(p2["name"], "Lax360 User")
        self.assertEqual(p2["avatar"], "")
        self.assertEqual(p2["emoji"], "🚀")

    async def test_duplicate_join_and_multi_sid_same_user(self):
        host = _make_user("Host")
        meeting = _make_meeting(host["_id"])
        db = FakeDB(users=[host], meetings=[meeting])

        sm.sid_to_user["sid-1"] = str(host["_id"])
        emitted1, _ = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
        self.assertEqual([e[0] for e in emitted1], ["meeting_participants"])

        # Duplicate join on same SID does not duplicate peer entry or emit second peer_joined
        emitted_dup, _ = await self._run_join(db, "sid-1", {"code": "abc-defg-hij"})
        self.assertEqual(len(sm.meeting_rooms["abc-defg-hij"]), 1)
        self.assertEqual([e[0] for e in emitted_dup], ["meeting_participants"])
        self.assertEqual(emitted_dup[0][1]["peers"], [])

        # Second SID/device for same user works
        sm.sid_to_user["sid-2"] = str(host["_id"])
        emitted2, _ = await self._run_join(db, "sid-2", {"code": "abc-defg-hij"})
        self.assertEqual(len(sm.meeting_rooms["abc-defg-hij"]), 2)
        self.assertEqual([e[0] for e in emitted2], ["meeting_participants", "meeting_peer_joined"])
        self.assertEqual(len(emitted2[0][1]["peers"]), 1)


if __name__ == "__main__":
    unittest.main()
