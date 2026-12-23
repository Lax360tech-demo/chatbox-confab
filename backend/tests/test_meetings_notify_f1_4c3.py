"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.3A.

Verifies meeting notification defaults, compatibility flag gating, fan-out cap,
and notification persistence/event consistency:

Config parsing (7):
1. Missing MEETING_ALLOW_NOTIFY_ALL -> False.
2. Recognized true values ("1", "true", "yes", "on", mixed case/whitespace) -> True.
3. Recognized false values ("0", "false", "no", "off", "") -> False.
4. Invalid boolean value -> False (fail closed).
5. Missing MEETING_NOTIFY_FANOUT_LIMIT -> 100.
6. Invalid MEETING_NOTIFY_FANOUT_LIMIT -> 100.
7. Negative MEETING_NOTIFY_FANOUT_LIMIT -> 0.

Notification defaults & gating (5):
8. Omitted notify_all_members defaults to False (schema + response).
9. Explicit notify_all_members=False skips global db.users.find.
10. Explicit notify_all_members=True with flag=False skips global db.users.find and stores False.
11. Explicit notify_all_members=True with flag=True enables global fan-out.
12. Stored meeting document reflects effective_notify_all, not raw request value.

Fan-out enforcement (6):
13. Global notify-all recipients never exceed MEETING_NOTIFY_FANOUT_LIMIT.
14. Explicit invitees take priority over global notify-all recipients.
15. Host is excluded from notified recipients.
16. Duplicate invitee IDs (including case variants) are deduplicated.
17. fanout_limit=0 sends zero notifications and skips global user query.
18. db.users.find({}).to_list(length=...) never uses hardcoded 500.

Notification persistence consistency (3):
19. Successful notification insert emits meeting_invited to recipient room.
20. Failed db.notifications.insert_one does NOT emit meeting_invited to that user.
21. Partial insert failure reports accurate notified_count and emits only to succeeded recipients.

Regression checks (4):
22. meeting_invited shared payload redacts roster ([], [], 0).
23. meeting_updated shared payload redacts roster ([], [], 0).
24. F1.4C.1 removed_user_ids behavior remains unchanged.
25. Explicit invitations still work when notify_all_members=False.

Uses in-memory fake DB objects and captured sio.emit calls; never touches Atlas.
"""
import asyncio
import copy
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import meetings as meetings_api
from app.core import config as config_mod
from app.schemas.meeting import MeetingCreateRequest, MeetingResponse, MeetingUpdateRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs, *, record_length=None):
        self._docs = docs
        self._record_length = record_length

    def sort(self, field, direction=1):
        self._docs = sorted(
            self._docs,
            key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc),
            reverse=(direction < 0),
        )
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        if self._record_length is not None:
            self._record_length.append(length)
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, track_finds=False, fail_user_ids=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.find_queries = []
        self.find_lengths = []
        self.track_finds = track_finds
        self.fail_user_ids = set(fail_user_ids or [])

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
        if self.track_finds:
            self.find_queries.append(("find_one", copy.deepcopy(query)))
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.track_finds:
            self.find_queries.append(("find", copy.deepcopy(query)))
        matched = [self._project(doc, projection) for doc in self.docs if self._matches(doc, query)]
        return FakeCursor(matched, record_length=self.find_lengths if self.track_finds else None)

    async def insert_one(self, doc):
        if str(doc.get("user_id", "")) in self.fail_user_ids:
            raise RuntimeError(f"Simulated insert failure for {doc.get('user_id')}")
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
    def __init__(self, users=None, meetings=None, notifications=None, contacts=None, fail_notif_user_ids=None):
        self.users = FakeCollection(users, track_finds=True)
        self.meetings = FakeCollection(meetings)
        self.notifications = FakeCollection(notifications, fail_user_ids=fail_notif_user_ids)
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


def _global_user_finds(db):
    return [
        q for op, q in db.users.find_queries
        if op == "find" and (q == {} or (list(q.keys()) == ["$or"] and any("tenant_id" in s for s in q["$or"])))
    ]


class TestMeetingNotifyConfigF1_4C3(unittest.TestCase):
    def test_missing_allow_notify_all_defaults_false(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIs(config_mod._parse_bool_env("MEETING_ALLOW_NOTIFY_ALL", default=False), False)

    def test_true_values_parsed_as_true(self):
        for val in ("1", "true", "TRUE", "True", " yes ", "ON", "\t1\n"):
            with self.subTest(val=val):
                with patch.dict(os.environ, {"MEETING_ALLOW_NOTIFY_ALL": val}, clear=True):
                    self.assertIs(config_mod._parse_bool_env("MEETING_ALLOW_NOTIFY_ALL", default=False), True)

    def test_false_values_parsed_as_false(self):
        for val in ("0", "false", "FALSE", " no ", "OFF", ""):
            with self.subTest(val=val):
                with patch.dict(os.environ, {"MEETING_ALLOW_NOTIFY_ALL": val}, clear=True):
                    self.assertIs(config_mod._parse_bool_env("MEETING_ALLOW_NOTIFY_ALL", default=False), False)

    def test_invalid_bool_fails_closed_false(self):
        for val in ("maybe", "2", "enabled", "yep", "null"):
            with self.subTest(val=val):
                with patch.dict(os.environ, {"MEETING_ALLOW_NOTIFY_ALL": val}, clear=True):
                    self.assertIs(config_mod._parse_bool_env("MEETING_ALLOW_NOTIFY_ALL", default=False), False)

    def test_missing_fanout_limit_defaults_100(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config_mod._parse_non_negative_int_env("MEETING_NOTIFY_FANOUT_LIMIT", default=100), 100)

    def test_invalid_fanout_limit_defaults_100(self):
        for val in ("", "   ", "abc", "12.5", "none"):
            with self.subTest(val=val):
                with patch.dict(os.environ, {"MEETING_NOTIFY_FANOUT_LIMIT": val}, clear=True):
                    self.assertEqual(config_mod._parse_non_negative_int_env("MEETING_NOTIFY_FANOUT_LIMIT", default=100), 100)

    def test_negative_fanout_limit_clamped_to_zero(self):
        with patch.dict(os.environ, {"MEETING_NOTIFY_FANOUT_LIMIT": "-25"}, clear=True):
            self.assertEqual(config_mod._parse_non_negative_int_env("MEETING_NOTIFY_FANOUT_LIMIT", default=100), 0)


class TestMeetingNotifyBehaviorF1_4C3(unittest.IsolatedAsyncioTestCase):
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

    async def test_omitted_notify_all_defaults_false_in_schemas(self):
        req = MeetingCreateRequest(title="Standup")
        self.assertIs(req.notify_all_members, False)
        resp = MeetingResponse(id="1", code="abc-def", title="Standup", host_id="h1")
        self.assertIs(resp.notify_all_members, False)

    async def test_explicit_notify_all_false_skips_global_query(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(title="Team Sync", notify_all_members=False)
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=100)
        self.assertEqual(_global_user_finds(db), [])
        self.assertIs(res["notify_all_members"], False)
        self.assertEqual(res["notified_count"], 0)
        self.assertEqual(emitted, [])

    async def test_explicit_notify_all_true_with_flag_false_skips_global_and_stores_false(self):
        host = _make_user("host")
        u1 = _make_user("1")
        u2 = _make_user("2")
        db = FakeDB(users=[host, u1, u2])
        req = MeetingCreateRequest(title="All Hands", notify_all_members=True)
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=False, fanout_limit=100)
        self.assertEqual(_global_user_finds(db), [])
        self.assertIs(res["notify_all_members"], False)
        self.assertIs(db.meetings.docs[0]["notify_all_members"], False)
        self.assertEqual(res["notified_count"], 0)
        self.assertEqual(len(db.notifications.docs), 0)
        self.assertEqual(emitted, [])

    async def test_explicit_notify_all_true_with_flag_true_enables_global_fanout(self):
        host = _make_user("host")
        u1 = _make_user("1")
        u2 = _make_user("2")
        db = FakeDB(users=[host, u1, u2])
        req = MeetingCreateRequest(title="All Hands", notify_all_members=True)
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=100)
        self.assertEqual(len(_global_user_finds(db)), 1)
        self.assertIs(res["notify_all_members"], True)
        self.assertIs(db.meetings.docs[0]["notify_all_members"], True)
        self.assertEqual(res["notified_count"], 2)
        notified_uids = {d["user_id"] for d in db.notifications.docs}
        self.assertEqual(notified_uids, {str(u1["_id"]), str(u2["_id"])})
        invited_rooms = {room for event, _, room in emitted if event == "meeting_invited"}
        self.assertEqual(invited_rooms, {f"user:{u1['_id']}", f"user:{u2['_id']}"})

    async def test_stored_document_reflects_effective_notify_all(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(title="Check Stored", notify_all_members=True, invited_user_ids=[str(u1["_id"])])
        await self._run_create(db, str(host["_id"]), req, allow_notify_all=False, fanout_limit=10)
        self.assertIs(db.meetings.docs[0]["notify_all_members"], False)
        self.assertEqual(db.meetings.docs[0]["notified_count"], 1)

    async def test_global_recipients_capped_at_fanout_limit(self):
        host = _make_user("host")
        others = [_make_user(str(i)) for i in range(10)]
        db = FakeDB(users=[host] + others)
        req = MeetingCreateRequest(title="Capped Meeting", notify_all_members=True)
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=3)
        self.assertEqual(res["notified_count"], 3)
        self.assertEqual(len(db.notifications.docs), 3)
        self.assertEqual(len(res["invited_user_ids"]), 3)
        invited_events = [e for e in emitted if e[0] == "meeting_invited"]
        self.assertEqual(len(invited_events), 3)

    async def test_explicit_invitees_prioritized_over_global_recipients(self):
        host = _make_user("host")
        g1 = _make_user("g1")
        g2 = _make_user("g2")
        exp1 = _make_user("exp1")
        exp2 = _make_user("exp2")
        db = FakeDB(users=[host, g1, g2, exp1, exp2])
        req = MeetingCreateRequest(
            title="Priority Invitees",
            notify_all_members=True,
            invited_user_ids=[str(exp1["_id"]), str(exp2["_id"])],
        )
        res, _ = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=3)
        notified_uids = [d["user_id"] for d in db.notifications.docs]
        self.assertEqual(len(notified_uids), 3)
        self.assertIn(str(exp1["_id"]), notified_uids)
        self.assertIn(str(exp2["_id"]), notified_uids)
        self.assertEqual(res["notified_count"], 3)

    async def test_host_excluded_from_notified_recipients(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(
            title="No Self Notify",
            notify_all_members=True,
            invited_user_ids=[str(host["_id"]), str(u1["_id"])],
        )
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=10)
        notified_uids = {d["user_id"] for d in db.notifications.docs}
        self.assertNotIn(str(host["_id"]), notified_uids)
        self.assertEqual(notified_uids, {str(u1["_id"])})
        self.assertEqual(res["notified_count"], 1)
        invited_rooms = {room for event, _, room in emitted if event == "meeting_invited"}
        self.assertNotIn(f"user:{host['_id']}", invited_rooms)

    async def test_duplicate_invitee_ids_and_case_variants_deduplicated(self):
        host = _make_user("host")
        u1 = _make_user("1")
        u1_lower = str(u1["_id"]).lower()
        u1_upper = str(u1["_id"]).upper()
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(
            title="Dedup",
            notify_all_members=False,
            invited_user_ids=[u1_lower, u1_upper, f"  {u1_lower}  "],
        )
        res, _ = await self._run_create(db, str(host["_id"]), req, allow_notify_all=False, fanout_limit=10)
        self.assertEqual(res["invited_user_ids"], [u1_lower])
        self.assertEqual(res["notified_count"], 1)
        self.assertEqual(len(db.notifications.docs), 1)

    async def test_fanout_limit_zero_sends_zero_notifications_and_skips_global_query(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(
            title="Zero Limit",
            notify_all_members=True,
            invited_user_ids=[],
        )
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=0)
        self.assertEqual(_global_user_finds(db), [])
        self.assertEqual(res["notified_count"], 0)
        self.assertEqual(len(db.notifications.docs), 0)
        self.assertEqual(emitted, [])

    async def test_global_user_cursor_length_never_hardcoded_500(self):
        host = _make_user("host")
        others = [_make_user(str(i)) for i in range(5)]
        db = FakeDB(users=[host] + others)
        req = MeetingCreateRequest(title="Dynamic Length", notify_all_members=True)
        await self._run_create(db, str(host["_id"]), req, allow_notify_all=True, fanout_limit=100)
        self.assertTrue(db.users.find_lengths)
        self.assertNotIn(500, db.users.find_lengths)
        self.assertEqual(db.users.find_lengths[0], 101)

    async def test_notification_insert_success_emits_meeting_invited(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(title="Success", invited_user_ids=[str(u1["_id"])])
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["notified_count"], 1)
        events = [(ev, room) for ev, _, room in emitted]
        self.assertIn(("notification_new", f"user:{u1['_id']}"), events)
        self.assertIn(("meeting_invited", f"user:{u1['_id']}"), events)

    async def test_failed_notification_insert_does_not_emit_meeting_invited(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1], fail_notif_user_ids={str(u1["_id"])})
        req = MeetingCreateRequest(title="Insert Fail", invited_user_ids=[str(u1["_id"])])
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["notified_count"], 0)
        self.assertEqual(db.meetings.docs[0]["notified_count"], 0)
        self.assertEqual(emitted, [])

    async def test_partial_notification_failure_counts_and_emits_only_succeeded(self):
        host = _make_user("host")
        u_ok = _make_user("ok")
        u_fail = _make_user("fail")
        db = FakeDB(users=[host, u_ok, u_fail], fail_notif_user_ids={str(u_fail["_id"])})
        req = MeetingCreateRequest(
            title="Partial",
            invited_user_ids=[str(u_ok["_id"]), str(u_fail["_id"])],
        )
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        self.assertEqual(res["notified_count"], 1)
        self.assertEqual(db.meetings.docs[0]["notified_count"], 1)
        invited_rooms = [room for ev, _, room in emitted if ev == "meeting_invited"]
        self.assertEqual(invited_rooms, [f"user:{u_ok['_id']}"])
        notif_rooms = [room for ev, _, room in emitted if ev == "notification_new"]
        self.assertEqual(notif_rooms, [f"user:{u_ok['_id']}"])

    async def test_meeting_invited_shared_payload_redacts_roster(self):
        host = _make_user("host")
        u1 = _make_user("1")
        db = FakeDB(users=[host, u1])
        req = MeetingCreateRequest(title="Redacted Invite", invited_user_ids=[str(u1["_id"])])
        res, emitted = await self._run_create(db, str(host["_id"]), req)
        invited_payloads = [payload for ev, payload, _ in emitted if ev == "meeting_invited"]
        self.assertEqual(len(invited_payloads), 1)
        p = invited_payloads[0]
        self.assertEqual(p["invited_user_ids"], [])
        self.assertEqual(p["invited_users"], [])
        self.assertEqual(p["notified_count"], 0)
        # Host response retains full roster and accurate notified_count
        self.assertEqual(res["invited_user_ids"], [str(u1["_id"])])
        self.assertEqual(res["notified_count"], 1)

    async def test_meeting_updated_shared_payload_redacts_roster(self):
        host = _make_user("host")
        u1 = _make_user("1")
        meeting_id = ObjectId()
        meeting_doc = {
            "_id": meeting_id,
            "code": "upd-123",
            "title": "Old Title",
            "description": "",
            "host_id": str(host["_id"]),
            "host_name": host["full_name"],
            "host_avatar": host["profile_picture"],
            "host_emoji": host["signature_emoji"],
            "status": "scheduled",
            "is_instant": False,
            "duration_minutes": 30,
            "invited_user_ids": [str(u1["_id"])],
            "removed_user_ids": [],
            "notify_all_members": False,
            "notified_count": 1,
            "created_at": datetime.now(timezone.utc),
        }
        db = FakeDB(users=[host, u1], meetings=[meeting_doc])
        emitted = []

        async def fake_emit(event, payload, room=None, **kwargs):
            emitted.append((event, copy.deepcopy(payload), room))

        with patch.object(meetings_api, "get_database", return_value=db), \
             patch.object(meetings_api.sio, "emit", side_effect=fake_emit):
            res = await meetings_api.update_meeting(
                "upd-123",
                MeetingUpdateRequest(title="New Title"),
                current_user_id=str(host["_id"]),
            )
        updated_payloads = [p for ev, p, _ in emitted if ev == "meeting_updated"]
        self.assertEqual(len(updated_payloads), 1)
        self.assertEqual(updated_payloads[0]["invited_user_ids"], [])
        self.assertEqual(updated_payloads[0]["invited_users"], [])
        self.assertEqual(updated_payloads[0]["notified_count"], 0)
        self.assertEqual(res["invited_user_ids"], [str(u1["_id"])])

    async def test_f1_4c1_removed_user_still_denied_roster(self):
        host = _make_user("host")
        removed = _make_user("removed")
        meeting_doc = {
            "_id": ObjectId(),
            "code": "rem-123",
            "title": "Protected",
            "host_id": str(host["_id"]),
            "status": "scheduled",
            "invited_user_ids": [str(removed["_id"])],
            "removed_user_ids": [str(removed["_id"])],
            "participants_history": [str(host["_id"]), str(removed["_id"])],
            "notified_count": 1,
            "created_at": datetime.now(timezone.utc),
        }
        self.assertIs(meetings_api._can_view_meeting_roster(meeting_doc, str(removed["_id"])), False)
        self.assertIs(meetings_api._can_view_meeting_roster(meeting_doc, str(host["_id"])), True)

    async def test_explicit_invitations_work_when_notify_all_false(self):
        host = _make_user("host")
        u1 = _make_user("1")
        u2 = _make_user("2")
        db = FakeDB(users=[host, u1, u2])
        req = MeetingCreateRequest(
            title="Invite Only",
            notify_all_members=False,
            invited_user_ids=[str(u1["_id"]), str(u2["_id"])],
        )
        res, emitted = await self._run_create(db, str(host["_id"]), req, allow_notify_all=False, fanout_limit=10)
        self.assertEqual(_global_user_finds(db), [])
        self.assertIs(res["notify_all_members"], False)
        self.assertEqual(res["notified_count"], 2)
        self.assertEqual(set(res["invited_user_ids"]), {str(u1["_id"]), str(u2["_id"])})
        invited_rooms = {room for ev, _, room in emitted if ev == "meeting_invited"}
        self.assertEqual(invited_rooms, {f"user:{u1['_id']}", f"user:{u2['_id']}"})


if __name__ == "__main__":
    unittest.main()
