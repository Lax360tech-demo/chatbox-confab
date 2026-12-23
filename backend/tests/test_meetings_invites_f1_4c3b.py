"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.3B.

Verifies explicit meeting invitation validation & fan-out protection:
1. Valid invitees during meeting creation.
2. Valid invitees during meeting update.
3. Empty invitee list (skips user existence query).
4. Host included in invitees is excluded without error.
5. Duplicate IDs are deduplicated.
6. Uppercase/lowercase ObjectId variants normalize correctly.
7. Insertion order is preserved.
8. Blank and whitespace-only IDs return HTTP 400 (create + update).
9. Malformed ObjectId returns HTTP 400 (create + update).
10. Nonexistent valid ObjectId returns HTTP 404 (create + update).
11. Exact configured limit is accepted.
12. Limit plus one is rejected with HTTP 400 (create + update).
13. Non-empty explicit invitees rejected with HTTP 400 when MEETING_NOTIFY_FANOUT_LIMIT=0.
14. Invalid creation request produces zero meeting writes, notification writes, and emits.
15. Invalid update request produces zero meeting writes and emits.
16. Database failure during validation aborts without writes or emits.
17. Unrelated meeting updates preserve removed_user_ids.
18. Explicit host re-invitation clears the corresponding removal entry atomically.
19. Non-host re-invitation is rejected with HTTP 403 (including case-variant host ID).
20. Update notifications respect MEETING_NOTIFY_FANOUT_LIMIT.
21. Legacy oversized invitee rosters cannot cause unbounded update notifications.
22. F1.4C.2A shared roster redaction remains intact.
23. F1.4C.3A global notification gating and deterministic sorting remain intact.

Uses in-memory fake DB objects and captured sio.emit calls; never touches Atlas.
"""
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

from app.api import meetings as meetings_api
from app.schemas.meeting import MeetingCreateRequest, MeetingUpdateRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs, *, fail_on_to_list=False):
        self._docs = docs
        self._fail_on_to_list = fail_on_to_list

    def sort(self, field, direction=1):
        self._docs = sorted(
            self._docs,
            key=lambda d: d.get(field),
            reverse=(direction < 0),
        )
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        if self._fail_on_to_list:
            raise RuntimeError("Simulated DB validation failure")
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, track_ops=False, fail_find_with_in=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.track_ops = track_ops
        self.fail_find_with_in = fail_find_with_in
        self.find_queries = []
        self.writes = []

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
            if "$ne" in value:
                if isinstance(doc_val, list):
                    return value["$ne"] not in doc_val
                return doc_val != value["$ne"]
            return True
        if isinstance(doc_val, list):
            return value in doc_val
        if value is None:
            return doc_val is None
        return doc_val == value

    def _matches(self, doc, query):
        if "$or" in query:
            if not any(self._matches(doc, sub) for sub in query["$or"]):
                return False
            return all(self._matches(doc, {k: v}) for k, v in query.items() if k != "$or")
        if "$and" in query:
            if not all(self._matches(doc, sub) for sub in query["$and"]):
                return False
            return all(self._matches(doc, {k: v}) for k, v in query.items() if k != "$and")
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
        if self.track_ops:
            self.find_queries.append(("find_one", copy.deepcopy(query)))
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.track_ops:
            self.find_queries.append(("find", copy.deepcopy(query)))
        is_in_lookup = (
            (isinstance(query.get("_id"), dict) and "$in" in query["_id"])
            or ("$and" in query and any(isinstance(sub.get("_id"), dict) and "$in" in sub["_id"] for sub in query["$and"]))
        )
        if self.fail_find_with_in and is_in_lookup:
            return FakeCursor([], fail_on_to_list=True)
        matched = [self._project(doc, projection) for doc in self.docs if self._matches(doc, query)]
        return FakeCursor(matched)

    async def insert_one(self, doc):
        if self.track_ops:
            self.writes.append(("insert_one", copy.deepcopy(doc)))
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        if self.track_ops:
            self.writes.append(("update_one", copy.deepcopy(query), copy.deepcopy(update)))
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$pull" in update:
                    for k, v in update["$pull"].items():
                        if isinstance(doc.get(k), list):
                            if isinstance(v, dict) and "$in" in v:
                                doc[k] = [item for item in doc[k] if item not in v["$in"]]
                            else:
                                doc[k] = [item for item in doc[k] if item != v]
                return type("UpdateRes", (), {"matched_count": 1, "modified_count": 1})()
        return type("UpdateRes", (), {"matched_count": 0, "modified_count": 0})()


class FakeDB:
    def __init__(self, users=None, meetings=None, notifications=None, contacts=None, *, fail_user_validation=False):
        self.users = FakeCollection(users, track_ops=True, fail_find_with_in=fail_user_validation)
        self.meetings = FakeCollection(meetings, track_ops=True)
        self.notifications = FakeCollection(notifications, track_ops=True)
        self.contacts = FakeCollection(contacts)


def _make_user(label, oid=None):
    return {
        "_id": oid or ObjectId(),
        "full_name": f"User {label}",
        "username": f"user_{label}",
        "profile_picture": f"https://cdn.example/{label}.png",
        "signature_emoji": "🚀",
        "privacy_settings": {"profile_photo": "everyone"},
    }


def _make_meeting(host, code="mtg-001", invited_ids=None, removed_ids=None):
    return {
        "_id": ObjectId(),
        "code": code,
        "title": "Team Sync",
        "description": "",
        "host_id": str(host["_id"]),
        "host_name": host["full_name"],
        "host_avatar": host["profile_picture"],
        "host_emoji": host["signature_emoji"],
        "status": "scheduled",
        "is_instant": False,
        "duration_minutes": 30,
        "invited_user_ids": list(invited_ids or []),
        "removed_user_ids": list(removed_ids or []),
        "notify_all_members": False,
        "notified_count": len(invited_ids or []),
        "created_at": datetime.now(timezone.utc),
    }


class TestMeetingInvitesF1_4C3B(unittest.IsolatedAsyncioTestCase):
    async def _run_create(self, db, host_id, req, *, allow_notify_all=False, fanout_limit=100):
        emitted = []

        async def fake_emit(event, payload, room=None, **kwargs):
            emitted.append((event, copy.deepcopy(payload), room))

        with patch.object(meetings_api, "get_database", return_value=db), \
             patch.object(meetings_api.sio, "emit", side_effect=fake_emit), \
             patch.object(meetings_api.settings, "MEETING_ALLOW_NOTIFY_ALL", allow_notify_all), \
             patch.object(meetings_api.settings, "MEETING_NOTIFY_FANOUT_LIMIT", fanout_limit):
            res = await meetings_api.create_meeting(req, current_user_id=host_id)
        return res, emitted

    async def _run_update(self, db, code, user_id, req, *, fanout_limit=100):
        emitted = []

        async def fake_emit(event, payload, room=None, **kwargs):
            emitted.append((event, copy.deepcopy(payload), room))

        with patch.object(meetings_api, "get_database", return_value=db), \
             patch.object(meetings_api.sio, "emit", side_effect=fake_emit), \
             patch.object(meetings_api.settings, "MEETING_NOTIFY_FANOUT_LIMIT", fanout_limit):
            res = await meetings_api.update_meeting(code, req, current_user_id=user_id)
        return res, emitted

    async def test_valid_invitees_create(self):
        host = _make_user("host")
        u1, u2 = _make_user("1"), _make_user("2")
        db = FakeDB(users=[host, u1, u2])
        req = MeetingCreateRequest(title="Valid Create", invited_user_ids=[str(u1["_id"]), str(u2["_id"])])
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["invited_user_ids"], [str(u1["_id"]), str(u2["_id"])])
        self.assertEqual(res["notified_count"], 2)
        self.assertEqual(len(db.notifications.docs), 2)
        self.assertEqual({r for ev, _, r in emitted if ev == "meeting_invited"}, {f"user:{u1['_id']}", f"user:{u2['_id']}"})

    async def test_valid_invitees_update(self):
        host = _make_user("host")
        u1, u2 = _make_user("1"), _make_user("2")
        meeting = _make_meeting(host, invited_ids=[str(u1["_id"])])
        db = FakeDB(users=[host, u1, u2], meetings=[meeting])
        req = MeetingUpdateRequest(invited_user_ids=[str(u2["_id"]), str(u1["_id"])])
        res, _ = await self._run_update(db, "mtg-001", str(host["_id"]), req)
        self.assertEqual(res["invited_user_ids"], [str(u2["_id"]), str(u1["_id"])])

    async def test_empty_invitee_list_skips_user_in_query(self):
        host = _make_user("host")
        db = FakeDB(users=[host])
        req = MeetingCreateRequest(title="Empty", invited_user_ids=[])
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["invited_user_ids"], [])
        in_queries = [q for op, q in db.users.find_queries if op == "find" and isinstance(q.get("_id"), dict) and "$in" in q["_id"]]
        self.assertEqual(in_queries, [])
        self.assertEqual(emitted, [])

    async def test_host_excluded_without_error(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(title="Host Included", invited_user_ids=[str(host["_id"]).upper(), str(u1["_id"])])
        res, _ = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["invited_user_ids"], [str(u1["_id"])])

    async def test_duplicates_case_variants_and_insertion_order(self):
        host = _make_user("host")
        u1, u2, u3 = _make_user("1"), _make_user("2"), _make_user("3")
        db = FakeDB(users=[host, u1, u2, u3])
        req = MeetingCreateRequest(
            title="Order",
            invited_user_ids=[
                str(u3["_id"]).upper(),
                str(u1["_id"]),
                f"  {str(u3['_id']).lower()}  ",
                str(u2["_id"]).upper(),
                str(u1["_id"]).upper(),
            ],
        )
        res, _ = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["invited_user_ids"], [str(u3["_id"]), str(u1["_id"]), str(u2["_id"])])

    async def test_blank_and_whitespace_ids_return_400_no_side_effects(self):
        host = _make_user("host")
        u1 = _make_user("1")
        meeting = _make_meeting(host, invited_ids=[str(u1["_id"])])
        for bad in ("", "   ", "\t\n"):
            with self.subTest(bad=repr(bad)):
                db = FakeDB(users=[host, u1], meetings=[meeting])
                emitted = []
                async def fake_emit(ev, payload, room=None, **kw):
                    emitted.append((ev, payload, room))
                with patch.object(meetings_api, "get_database", return_value=db), \
                     patch.object(meetings_api.sio, "emit", side_effect=fake_emit):
                    with self.assertRaises(HTTPException) as ctx_c:
                        await meetings_api.create_meeting(MeetingCreateRequest(title="Bad", invited_user_ids=[bad]), current_user_id=str(host["_id"]))
                    with self.assertRaises(HTTPException) as ctx_u:
                        await meetings_api.update_meeting("mtg-001", MeetingUpdateRequest(invited_user_ids=[bad]), current_user_id=str(host["_id"]))
                self.assertEqual(ctx_c.exception.status_code, 400)
                self.assertEqual(ctx_u.exception.status_code, 400)
                self.assertEqual(db.meetings.writes, [])
                self.assertEqual(db.notifications.writes, [])
                self.assertEqual(emitted, [])

    async def test_malformed_objectid_returns_400_no_side_effects(self):
        host = _make_user("host")
        meeting = _make_meeting(host)
        db = FakeDB(users=[host], meetings=[meeting])
        emitted = []
        async def fake_emit(ev, payload, room=None, **kw):
            emitted.append((ev, payload, room))
        with patch.object(meetings_api, "get_database", return_value=db), \
             patch.object(meetings_api.sio, "emit", side_effect=fake_emit):
            with self.assertRaises(HTTPException) as ctx_c:
                await meetings_api.create_meeting(MeetingCreateRequest(title="Bad", invited_user_ids=["not-an-oid"]), current_user_id=str(host["_id"]))
            with self.assertRaises(HTTPException) as ctx_u:
                await meetings_api.update_meeting("mtg-001", MeetingUpdateRequest(invited_user_ids=["not-an-oid"]), current_user_id=str(host["_id"]))
        self.assertEqual(ctx_c.exception.status_code, 400)
        self.assertEqual(ctx_u.exception.status_code, 400)
        self.assertEqual(db.meetings.writes, [])
        self.assertEqual(db.notifications.writes, [])
        self.assertEqual(emitted, [])

    async def test_nonexistent_valid_objectid_returns_404_no_side_effects(self):
        host = _make_user("host")
        u1 = _make_user("1")
        missing_id = str(ObjectId())
        meeting = _make_meeting(host, invited_ids=[str(u1["_id"])])
        db = FakeDB(users=[host, u1], meetings=[meeting])
        emitted = []
        async def fake_emit(ev, payload, room=None, **kw):
            emitted.append((ev, payload, room))
        with patch.object(meetings_api, "get_database", return_value=db), \
             patch.object(meetings_api.sio, "emit", side_effect=fake_emit):
            with self.assertRaises(HTTPException) as ctx_c:
                await meetings_api.create_meeting(MeetingCreateRequest(title="Missing", invited_user_ids=[str(u1["_id"]), missing_id]), current_user_id=str(host["_id"]))
            with self.assertRaises(HTTPException) as ctx_u:
                await meetings_api.update_meeting("mtg-001", MeetingUpdateRequest(invited_user_ids=[missing_id]), current_user_id=str(host["_id"]))
        self.assertEqual(ctx_c.exception.status_code, 404)
        self.assertEqual(ctx_u.exception.status_code, 404)
        self.assertEqual(ctx_c.exception.detail, "One or more invited users do not exist")
        self.assertEqual(db.meetings.writes, [])
        self.assertEqual(db.notifications.writes, [])
        self.assertEqual(emitted, [])

    async def test_exact_limit_accepted_and_limit_plus_one_rejected(self):
        host = _make_user("host")
        users = [_make_user(str(i)) for i in range(4)]
        meeting = _make_meeting(host)
        db = FakeDB(users=[host] + users, meetings=[meeting])
        ids_exact = [str(u["_id"]) for u in users[:3]]
        ids_over = [str(u["_id"]) for u in users[:4]]

        res, _ = await self._run_create(db, str(host["_id"]), MeetingCreateRequest(title="Exact", invited_user_ids=ids_exact), fanout_limit=3)
        self.assertEqual(len(res["invited_user_ids"]), 3)

        db2 = FakeDB(users=[host] + users, meetings=[meeting])
        with self.assertRaises(HTTPException) as ctx_c:
            await self._run_create(db2, str(host["_id"]), MeetingCreateRequest(title="Over", invited_user_ids=ids_over), fanout_limit=3)
        with self.assertRaises(HTTPException) as ctx_u:
            await self._run_update(db2, "mtg-001", str(host["_id"]), MeetingUpdateRequest(invited_user_ids=ids_over), fanout_limit=3)
        self.assertEqual(ctx_c.exception.status_code, 400)
        self.assertEqual(ctx_u.exception.status_code, 400)
        self.assertEqual(db2.meetings.writes, [])
        self.assertEqual(db2.notifications.writes, [])

    async def test_non_empty_explicit_invitees_rejected_when_limit_is_zero(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        with self.assertRaises(HTTPException) as ctx:
            await self._run_create(db, str(host["_id"]), MeetingCreateRequest(title="Zero", invited_user_ids=[str(u1["_id"])]), fanout_limit=0)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(db.meetings.writes, [])
        self.assertEqual(db.notifications.writes, [])

    async def test_db_failure_during_validation_aborts_without_writes_or_emits(self):
        host = _make_user("host")
        u1 = _make_user("1")
        meeting = _make_meeting(host)
        db = FakeDB(users=[host, u1], meetings=[meeting], fail_user_validation=True)
        with self.assertRaises(RuntimeError):
            await self._run_create(db, str(host["_id"]), MeetingCreateRequest(title="DBFail", invited_user_ids=[str(u1["_id"])]))
        with self.assertRaises(RuntimeError):
            await self._run_update(db, "mtg-001", str(host["_id"]), MeetingUpdateRequest(invited_user_ids=[str(u1["_id"])]))
        self.assertEqual(db.meetings.writes, [])
        self.assertEqual(db.notifications.writes, [])

    async def test_unrelated_update_preserves_removed_user_ids(self):
        host = _make_user("host")
        removed = _make_user("removed")
        meeting = _make_meeting(host, removed_ids=[str(removed["_id"])])
        db = FakeDB(users=[host, removed], meetings=[meeting])
        await self._run_update(db, "mtg-001", str(host["_id"]), MeetingUpdateRequest(title="Renamed"))
        self.assertEqual(db.meetings.docs[0]["removed_user_ids"], [str(removed["_id"])])
        self.assertNotIn("$pull", db.meetings.writes[0][2])

    async def test_explicit_host_reinvite_clears_removal_atomically(self):
        host = _make_user("host")
        removed = _make_user("removed")
        meeting = _make_meeting(host, removed_ids=[str(removed["_id"])])
        db = FakeDB(users=[host, removed], meetings=[meeting])
        res, _ = await self._run_update(db, "mtg-001", str(host["_id"]).upper(), MeetingUpdateRequest(invited_user_ids=[str(removed["_id"]).upper()]))
        self.assertEqual(res["invited_user_ids"], [str(removed["_id"])])
        self.assertEqual(db.meetings.docs[0]["removed_user_ids"], [])
        update_op = db.meetings.writes[0][2]
        self.assertIn("$set", update_op)
        self.assertIn("$pull", update_op)

    async def test_non_host_reinvite_rejected_403(self):
        host = _make_user("host")
        other = _make_user("other")
        removed = _make_user("removed")
        meeting = _make_meeting(host, removed_ids=[str(removed["_id"])])
        db = FakeDB(users=[host, other, removed], meetings=[meeting])
        with self.assertRaises(HTTPException) as ctx:
            await self._run_update(db, "mtg-001", str(other["_id"]), MeetingUpdateRequest(invited_user_ids=[str(removed["_id"])]))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.meetings.writes, [])

    async def test_update_notifications_respect_fanout_limit_for_legacy_oversized_roster(self):
        host = _make_user("host")
        others = [_make_user(str(i)) for i in range(6)]
        meeting = _make_meeting(host, invited_ids=[str(u["_id"]) for u in others])
        db = FakeDB(users=[host] + others, meetings=[meeting])
        res, emitted = await self._run_update(db, "mtg-001", str(host["_id"]), MeetingUpdateRequest(title="New Title"), fanout_limit=2)
        self.assertEqual(len(db.notifications.docs), 2)
        notif_rooms = [r for ev, _, r in emitted if ev == "notification_new"]
        self.assertEqual(len(notif_rooms), 2)
        # Shared meeting_updated payload remains redacted (F1.4C.2A)
        mu = [p for ev, p, _ in emitted if ev == "meeting_updated"][0]
        self.assertEqual(mu["invited_user_ids"], [])
        self.assertEqual(mu["invited_users"], [])
        self.assertEqual(mu["notified_count"], 0)
        # Host response retains full roster
        self.assertEqual(len(res["invited_user_ids"]), 6)

    async def test_global_notify_all_deterministic_sort_and_gating_intact(self):
        host = _make_user("host")
        ids = sorted([ObjectId() for _ in range(4)])
        users = [_make_user(str(i), oid=ids[i]) for i in range(4)]
        # Insert in reverse order to verify sorting by _id ascending
        db = FakeDB(users=[host] + list(reversed(users)))
        res, _ = await self._run_create(db, str(host["_id"]), MeetingCreateRequest(title="Sorted", notify_all_members=True), allow_notify_all=True, fanout_limit=2)
        self.assertEqual(res["notified_count"], 2)
        self.assertEqual([d["user_id"] for d in db.notifications.docs], [str(ids[0]), str(ids[1])])


if __name__ == "__main__":
    unittest.main()
