"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.2A.

Verifies meeting roster privacy hardening:
1. Host receives full roster (invited_user_ids, invited_users, notified_count).
2. Current invitee receives full roster (with F1.4A avatar privacy intact).
3. Non-invitee receives redacted roster ([], [], 0) without querying invitee user docs.
4. Removed invitee receives redacted roster even if still in invited_user_ids/history.
5. Historical-only participant receives redacted roster.
6. viewer_user_id=None produces redacted shared output.
7. meeting_updated shared payload does not expose the roster.
8. meeting_invited shared payload does not expose the roster.
9. Removed user is excluded from list_meetings().
10. Host remains able to list their own meeting.
11. Authorized invitee remains able to list their meeting.
12. Malformed/missing roster fields do not raise exceptions or disclose roster.
13. Meeting with >50 invitees resolves host AND all authorized invitees without truncation.
14. Host and invitee avatar privacy remains enforced.
15. Existing response keys remain present after redaction.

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

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import meetings as meetings_api
from app.schemas.meeting import MeetingCreateRequest, MeetingUpdateRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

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
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, track_finds=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.find_queries = []
        self.track_finds = track_finds

    def _match_clause(self, doc, key, value):
        doc_val = doc.get(key)
        if isinstance(value, dict):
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
                if "$pull" in update:
                    for k, v in update["$pull"].items():
                        if isinstance(doc.get(k), list):
                            if isinstance(v, dict) and "$in" in v:
                                doc[k] = [item for item in doc[k] if item not in v["$in"]]
                            else:
                                doc[k] = [item for item in doc[k] if item != v]
                return


class FakeDB:
    def __init__(self, users=None, contacts=None, meetings=None, notifications=None):
        self.users = FakeCollection(users, track_finds=True)
        self.contacts = FakeCollection(contacts)
        self.meetings = FakeCollection(meetings)
        self.notifications = FakeCollection(notifications)


class TestMeetingsPrivacyF1_4C2A(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 10, 30, 0, tzinfo=timezone.utc)
        self.host_id = str(ObjectId())
        self.invitee_id = str(ObjectId())
        self.removed_id = str(ObjectId())
        self.history_only_id = str(ObjectId())
        self.stranger_id = str(ObjectId())

        self.code = "prv-meet-one"
        self.malformed_code = "bad-rost-mtg"

        self.users = [
            {
                "_id": ObjectId(self.host_id),
                "full_name": "Host User",
                "username": "host",
                "profile_picture": "/uploads/host.png",
                "signature_emoji": "👑",
                "privacy_settings": {"profile_picture": "contacts"},
            },
            {
                "_id": ObjectId(self.invitee_id),
                "full_name": "Invitee User",
                "username": "invitee",
                "profile_picture": "/uploads/invitee.png",
                "signature_emoji": "✨",
                "privacy_settings": {"profile_picture": "everyone"},
            },
            {
                "_id": ObjectId(self.removed_id),
                "full_name": "Removed User",
                "username": "removed",
                "profile_picture": "/uploads/removed.png",
                "signature_emoji": "🚫",
                "privacy_settings": {"profile_picture": "nobody"},
            },
            {
                "_id": ObjectId(self.history_only_id),
                "full_name": "History User",
                "username": "history",
                "profile_picture": "/uploads/history.png",
                "signature_emoji": "🕒",
            },
        ]

        # Host saved invitee in contacts (so invitee sees host avatar; stranger does not)
        self.contacts = [
            {"owner_id": self.host_id, "registered_user_id": self.invitee_id},
        ]

        self.meetings = [
            {
                "_id": ObjectId(),
                "code": self.code,
                "title": "Team Review",
                "description": "Quarterly",
                "host_id": self.host_id,
                "host_name": "Host User",
                "host_avatar": "/uploads/stale_host.png",
                "status": "scheduled",
                "invited_user_ids": [self.invitee_id, self.removed_id],
                "removed_user_ids": [self.removed_id],
                "participants_history": [self.host_id, self.history_only_id, self.removed_id],
                "notify_all_members": False,
                "notified_count": 2,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(),
                "code": self.malformed_code,
                "title": "Malformed Roster",
                "host_id": self.host_id,
                "host_name": "Host User",
                "invited_user_ids": "not-a-list",
                "removed_user_ids": "not-a-list",
                "participants_history": [self.host_id, self.history_only_id],
                "notified_count": 5,
                "created_at": self.now,
            },
        ]

    def _run(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, to=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "to": to})

        async def run():
            with patch.object(meetings_api, "get_database", return_value=db), \
                 patch.object(meetings_api.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_host_and_invitee_see_full_roster_with_avatar_privacy(self):
        db = FakeDB(users=self.users, contacts=self.contacts, meetings=self.meetings)

        host_res, _ = self._run(db, lambda: meetings_api.get_meeting(self.code, self.host_id))
        self.assertEqual(host_res["invited_user_ids"], [self.invitee_id, self.removed_id])
        self.assertEqual(len(host_res["invited_users"]), 2)
        self.assertEqual(host_res["notified_count"], 2)
        self.assertEqual(host_res["host_avatar"], "/uploads/host.png")
        host_inv_map = {u["id"]: u for u in host_res["invited_users"]}
        self.assertEqual(host_inv_map[self.invitee_id]["profile_picture"], "/uploads/invitee.png")
        self.assertEqual(host_inv_map[self.removed_id]["profile_picture"], "")  # nobody privacy

        inv_res, _ = self._run(db, lambda: meetings_api.get_meeting(self.code, self.invitee_id))
        self.assertEqual(inv_res["invited_user_ids"], [self.invitee_id, self.removed_id])
        self.assertEqual(len(inv_res["invited_users"]), 2)
        self.assertEqual(inv_res["notified_count"], 2)
        self.assertEqual(inv_res["host_avatar"], "/uploads/host.png")  # host saved invitee

    def test_non_invitee_removed_history_only_and_shared_are_redacted(self):
        expected_keys = {
            "id", "code", "title", "description", "host_id", "host_name",
            "host_avatar", "host_emoji", "status", "is_instant", "scheduled_at",
            "duration_minutes", "invited_user_ids", "invited_users",
            "notify_all_members", "notified_count", "allow_chat",
            "allow_screen_share", "mute_on_entry", "is_locked",
            "active_participants", "created_at", "started_at", "ended_at",
        }
        for viewer in (self.stranger_id, self.removed_id, self.history_only_id, None):
            db = FakeDB(users=self.users, contacts=self.contacts, meetings=self.meetings)
            if viewer is None:
                res, _ = self._run(db, lambda: meetings_api._format_meeting(db, self.meetings[0], viewer_user_id=None))
            else:
                res, _ = self._run(db, lambda v=viewer: meetings_api.get_meeting(self.code, v))
            self.assertEqual(set(res.keys()), expected_keys)
            self.assertEqual(res["invited_user_ids"], [])
            self.assertEqual(res["invited_users"], [])
            self.assertEqual(res["notified_count"], 0)
            self.assertEqual(res["host_avatar"], "")  # host avatar is contacts-only
            # Invitee user documents must NOT be queried when redacted
            self.assertEqual([q[0] for q in db.users.find_queries], ["find_one"])

    def test_meeting_updated_and_meeting_invited_shared_payloads_redact_roster(self):
        db = FakeDB(users=self.users, contacts=self.contacts, meetings=self.meetings)
        # update_meeting emits meeting_updated AND still sends notifications to invited members
        _, upd_emits = self._run(
            db,
            lambda: meetings_api.update_meeting(
                self.code,
                MeetingUpdateRequest(title="Renamed Team Review"),
                self.host_id,
            ),
        )
        mu = next(e for e in upd_emits if e["event"] == "meeting_updated")
        self.assertEqual(mu["data"]["invited_user_ids"], [])
        self.assertEqual(mu["data"]["invited_users"], [])
        self.assertEqual(mu["data"]["notified_count"], 0)
        self.assertEqual(mu["data"]["host_avatar"], "")
        # Notifications still delivered to invited users (even though shared event is redacted)
        notif_emits = [e for e in upd_emits if e["event"] == "notification_new"]
        self.assertEqual(len(notif_emits), 2)

        # create_meeting emits meeting_invited with redacted roster
        req = MeetingCreateRequest(
            title="New Planning",
            is_instant=False,
            invited_user_ids=[self.invitee_id],
            notify_all_members=False,
        )
        created, create_emits = self._run(db, lambda: meetings_api.create_meeting(req, self.host_id))
        self.assertEqual(created["invited_user_ids"], [self.invitee_id])
        self.assertEqual(created["notified_count"], 1)
        mi = next(e for e in create_emits if e["event"] == "meeting_invited")
        self.assertEqual(mi["data"]["invited_user_ids"], [])
        self.assertEqual(mi["data"]["invited_users"], [])
        self.assertEqual(mi["data"]["notified_count"], 0)

    def test_list_meetings_excludes_removed_and_keeps_host_and_invitee(self):
        db = FakeDB(users=self.users, contacts=self.contacts, meetings=self.meetings)

        host_list, _ = self._run(db, lambda: meetings_api.list_meetings(self.host_id))
        self.assertEqual({m["code"] for m in host_list}, {self.code, self.malformed_code})

        inv_list, _ = self._run(db, lambda: meetings_api.list_meetings(self.invitee_id))
        self.assertEqual([m["code"] for m in inv_list], [self.code])
        self.assertEqual(len(inv_list[0]["invited_users"]), 2)

        removed_list, _ = self._run(db, lambda: meetings_api.list_meetings(self.removed_id))
        self.assertEqual(removed_list, [])

        hist_list, _ = self._run(db, lambda: meetings_api.list_meetings(self.history_only_id))
        self.assertEqual([m["code"] for m in hist_list], [self.code])
        self.assertEqual(hist_list[0]["invited_user_ids"], [])
        self.assertEqual(hist_list[0]["invited_users"], [])

    def test_malformed_roster_fields_fail_closed_without_exception(self):
        db = FakeDB(users=self.users, contacts=self.contacts, meetings=self.meetings)
        # Non-host receives redacted empty roster with no TypeError
        res_other, _ = self._run(db, lambda: meetings_api.get_meeting(self.malformed_code, self.invitee_id))
        self.assertEqual(res_other["invited_user_ids"], [])
        self.assertEqual(res_other["invited_users"], [])
        self.assertEqual(res_other["notified_count"], 0)

        # Host still sees their own meeting safely
        res_host, _ = self._run(db, lambda: meetings_api.get_meeting(self.malformed_code, self.host_id))
        self.assertEqual(res_host["code"], self.malformed_code)
        self.assertEqual(res_host["invited_user_ids"], [])
        self.assertEqual(res_host["invited_users"], [])

    def test_more_than_50_invitees_resolves_host_and_all_invitees(self):
        invitee_users = [
            {
                "_id": ObjectId(),
                "full_name": f"Member {i}",
                "username": f"member{i}",
                "profile_picture": f"/uploads/m{i}.png",
                "signature_emoji": "👤",
                "privacy_settings": {"profile_picture": "everyone" if i % 2 == 0 else "nobody"},
            }
            for i in range(60)
        ]
        all_ids = [str(u["_id"]) for u in invitee_users]
        big_meeting = {
            "_id": ObjectId(),
            "code": "big-meet-six",
            "title": "All Hands",
            "host_id": self.host_id,
            "host_name": "Host User",
            "host_avatar": "",
            "invited_user_ids": all_ids,
            "notified_count": 60,
            "created_at": self.now,
        }
        db = FakeDB(users=[self.users[0], *invitee_users], contacts=[], meetings=[big_meeting])
        res, _ = self._run(db, lambda: meetings_api.get_meeting("big-meet-six", self.host_id))
        self.assertEqual(res["host_avatar"], "/uploads/host.png")
        self.assertEqual(len(res["invited_user_ids"]), 60)
        self.assertEqual(len(res["invited_users"]), 60)
        # Privacy still enforced across all 60
        for i, u in enumerate(invitee_users):
            expected_pic = f"/uploads/m{i}.png" if i % 2 == 0 else ""
            match = next(x for x in res["invited_users"] if x["id"] == str(u["_id"]))
            self.assertEqual(match["profile_picture"], expected_pic)


if __name__ == "__main__":
    unittest.main()
