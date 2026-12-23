"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.1.

Verifies meeting chat authorization, persistent participant removal, and
explicit re-invitation:
- Host can read and send (including allow_chat=False host bypass).
- Authorized invitee can read and send when allow_chat=True; blocked when allow_chat=False.
- Active authenticated Socket.IO participant can read and send.
- SID-to-user identity mismatch is rejected (never trusts stale SID / peer user_id).
- Stranger cannot read or send (403, zero inserts, zero emits).
- Missing meeting returns 404.
- Historical participant (participants_history only) is denied (403).
- Removed invitee is denied even if still listed in invited_user_ids or active.
- meeting_host_action(action="remove_peer") persists removal ($addToSet removed_user_ids,
  $pull invited_user_ids) BEFORE eviction and emits.
- Persistence failure (exception or matched_count=0) aborts eviction and emits.
- Host self-removal is rejected.
- Explicit host re-invitation via update_meeting pulls user from removed_user_ids.
- Ended meetings allow authorized historical reads (200) and reject sending (400).
- Successful send inserts and emits meeting_chat_message exactly once.
- Malformed IDs and malformed removed_user_ids/invited_user_ids lists fail closed.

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

from app.api import meetings as meetings_api
from app.schemas.meeting import MeetingMessageRequest, MeetingUpdateRequest
from app.sockets import socket_manager


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeUpdateResult:
    def __init__(self, matched_count):
        self.matched_count = matched_count


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, field, direction=1):
        self._docs = sorted(self._docs, key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc), reverse=(direction < 0))
        return self

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, fail_update=False, zero_match=False, event_log=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.inserts = []
        self.updates = []
        self.fail_update = fail_update
        self.zero_match = zero_match
        self.event_log = event_log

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
            if "$or" in value:
                return any(self._matches(doc, sub) for sub in value["$or"])
            return True
        if value is None:
            return doc_val is None
        return doc_val == value

    def _matches(self, doc, query):
        if "$or" in query:
            if not any(self._matches(doc, sub) for sub in query["$or"]):
                return False
            return all(self._match_clause(doc, k, v) for k, v in query.items() if k != "$or")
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

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        self.inserts.append(copy.deepcopy(new_doc))
        if self.event_log is not None:
            self.event_log.append("db_insert")
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        if self.event_log is not None:
            self.event_log.append("db_update")
        if self.fail_update:
            raise RuntimeError("Simulated DB failure")
        self.updates.append({"query": copy.deepcopy(query), "update": copy.deepcopy(update)})
        if self.zero_match:
            return FakeUpdateResult(matched_count=0)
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
                            if isinstance(v, dict) and "$in" in v:
                                doc[k] = [item for item in doc[k] if item not in v["$in"]]
                            else:
                                doc[k] = [item for item in doc[k] if item != v]
                return FakeUpdateResult(matched_count=1)
        return FakeUpdateResult(matched_count=0)


class FakeDB:
    def __init__(self, users=None, contacts=None, meetings=None, meeting_messages=None, notifications=None, *, fail_meeting_update=False, zero_match_meeting=False, event_log=None):
        self.users = FakeCollection(users)
        self.contacts = FakeCollection(contacts)
        self.meetings = FakeCollection(meetings, fail_update=fail_meeting_update, zero_match=zero_match_meeting, event_log=event_log)
        self.meeting_messages = FakeCollection(meeting_messages, event_log=event_log)
        self.notifications = FakeCollection(notifications)


class TestMeetingsAuthzF1_4C1(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)
        self.host_id = str(ObjectId())
        self.invitee_id = str(ObjectId())
        self.removed_id = str(ObjectId())
        self.history_only_id = str(ObjectId())
        self.active_link_id = str(ObjectId())
        self.stranger_id = str(ObjectId())

        self.code = "abc-defg-hij"
        self.ended_code = "end-meet-now"
        self.nochat_code = "noo-chat-mtg"
        self.badlist_code = "bad-list-mtg"

        self.users = [
            {"_id": ObjectId(self.host_id), "full_name": "Host", "username": "host", "profile_picture": "", "signature_emoji": "👑"},
            {"_id": ObjectId(self.invitee_id), "full_name": "Invitee", "username": "invitee", "profile_picture": "/a.png", "signature_emoji": "✨", "privacy_settings": {"profile_picture": "nobody"}},
            {"_id": ObjectId(self.removed_id), "full_name": "Removed", "username": "removed", "profile_picture": "", "signature_emoji": "🚫"},
            {"_id": ObjectId(self.active_link_id), "full_name": "LinkJoin", "username": "linkjoin", "profile_picture": "", "signature_emoji": "🔗"},
        ]

        self.meetings = [
            {
                "_id": ObjectId(),
                "code": self.code,
                "title": "Live Sync",
                "host_id": self.host_id,
                "host_name": "Host",
                "status": "live",
                "allow_chat": True,
                "invited_user_ids": [self.invitee_id, self.removed_id],
                "removed_user_ids": [self.removed_id],
                "participants_history": [self.host_id, self.history_only_id, self.removed_id],
                "created_at": self.now,
            },
            {
                "_id": ObjectId(),
                "code": self.ended_code,
                "title": "Ended Sync",
                "host_id": self.host_id,
                "host_name": "Host",
                "status": "ended",
                "allow_chat": True,
                "invited_user_ids": [self.invitee_id],
                "participants_history": [self.host_id, self.history_only_id],
                "created_at": self.now,
            },
            {
                "_id": ObjectId(),
                "code": self.nochat_code,
                "title": "Muted Chat",
                "host_id": self.host_id,
                "host_name": "Host",
                "status": "live",
                "allow_chat": False,
                "invited_user_ids": [self.invitee_id],
                "participants_history": [self.host_id],
                "created_at": self.now,
            },
            {
                "_id": ObjectId(),
                "code": self.badlist_code,
                "title": "Malformed",
                "host_id": self.host_id,
                "status": "live",
                "allow_chat": True,
                "invited_user_ids": "corrupted",
                "removed_user_ids": "corrupted",
                "created_at": self.now,
            },
        ]

        self.messages = [
            {
                "_id": ObjectId(),
                "meeting_code": self.code,
                "sender_id": self.host_id,
                "sender_name": "Host",
                "content": "Welcome everyone",
                "created_at": self.now,
            },
            {
                "_id": ObjectId(),
                "meeting_code": self.ended_code,
                "sender_id": self.host_id,
                "sender_name": "Host",
                "content": "Final notes",
                "created_at": self.now,
            },
        ]

    def _make_db(self, **kwargs):
        return FakeDB(
            users=self.users,
            meetings=self.meetings,
            meeting_messages=self.messages,
            **kwargs,
        )

    def _run_api(self, db, coro_fn, *, rooms=None, sids=None, event_log=None):
        emitted = []

        async def fake_emit(event, data, room=None, to=None, **kwargs):
            if event_log is not None:
                event_log.append(f"emit:{event}")
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "to": to})

        async def run():
            with patch.object(meetings_api, "get_database", return_value=db), \
                 patch.object(meetings_api.sio, "emit", side_effect=fake_emit), \
                 patch.dict(meetings_api.meeting_rooms, rooms or {}, clear=True), \
                 patch.dict(meetings_api.sid_to_user, sids or {}, clear=True):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_host_and_invitee_can_read_and_send_with_f1_4a_privacy(self):
        event_log = []
        db = self._make_db(event_log=event_log)

        # Host reads & sends
        msgs, _ = self._run_api(db, lambda: meetings_api.get_meeting_messages(self.code, self.host_id))
        self.assertEqual(len(msgs), 1)
        sent, emits = self._run_api(
            db,
            lambda: meetings_api.send_meeting_message(self.code, MeetingMessageRequest(content="Hi team"), self.host_id),
            event_log=event_log,
        )
        self.assertEqual(sent["content"], "Hi team")
        self.assertEqual(len(db.meeting_messages.inserts), 1)
        self.assertEqual(len(emits), 1)
        self.assertEqual(emits[0]["event"], "meeting_chat_message")
        self.assertEqual(event_log, ["db_insert", "emit:meeting_chat_message"])

        # Invitee reads & sends (nobody avatar stays hidden per F1.4A)
        msgs_i, _ = self._run_api(db, lambda: meetings_api.get_meeting_messages(self.code, self.invitee_id))
        self.assertEqual(len(msgs_i), 2)
        sent_i, emits_i = self._run_api(
            db,
            lambda: meetings_api.send_meeting_message(self.code, MeetingMessageRequest(content="Hello!"), self.invitee_id),
        )
        self.assertEqual(sent_i["sender_avatar"], "")
        self.assertEqual(len(emits_i), 1)

    def test_stranger_history_only_and_removed_invitee_denied_zero_writes_zero_emits(self):
        db = self._make_db()
        for uid in (self.stranger_id, self.history_only_id, self.removed_id):
            with self.assertRaises(HTTPException) as ctx:
                self._run_api(db, lambda u=uid: meetings_api.get_meeting_messages(self.code, u))
            self.assertEqual(ctx.exception.status_code, 403)

            _, emits = self._run_api_catch(
                db,
                lambda u=uid: meetings_api.send_meeting_message(self.code, MeetingMessageRequest(content="Sneak"), u),
                expected_status=403,
            )
            self.assertEqual(emits, [])
        self.assertEqual(db.meeting_messages.inserts, [])

        # Missing meeting returns 404
        with self.assertRaises(HTTPException) as ctx:
            self._run_api(db, lambda: meetings_api.get_meeting_messages("zzz-zzzz-zzz", self.host_id))
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            self._run_api(db, lambda: meetings_api.send_meeting_message("zzz-zzzz-zzz", MeetingMessageRequest(content="x"), self.host_id))
        self.assertEqual(ctx.exception.status_code, 404)

    def _run_api_catch(self, db, coro_fn, *, expected_status, rooms=None, sids=None):
        emitted = []

        async def fake_emit(event, data, room=None, to=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "to": to})

        async def run():
            with patch.object(meetings_api, "get_database", return_value=db), \
                 patch.object(meetings_api.sio, "emit", side_effect=fake_emit), \
                 patch.dict(meetings_api.meeting_rooms, rooms or {}, clear=True), \
                 patch.dict(meetings_api.sid_to_user, sids or {}, clear=True):
                return await coro_fn()

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, expected_status)
        return ctx.exception, emitted

    def test_active_authenticated_participant_allowed_and_sid_mismatch_rejected(self):
        db = self._make_db()
        valid_rooms = {self.code: {"sid-link": {"sid": "sid-link", "user_id": self.active_link_id, "is_host": False}}}
        valid_sids = {"sid-link": self.active_link_id}

        msgs, _ = self._run_api(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, self.active_link_id),
            rooms=valid_rooms,
            sids=valid_sids,
        )
        self.assertEqual(len(msgs), 1)

        # Mismatched sid_to_user must be denied even if peer_data claims user_id
        mismatch_sids = {"sid-link": self.stranger_id}
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, self.active_link_id),
            expected_status=403,
            rooms=valid_rooms,
            sids=mismatch_sids,
        )
        # Missing sid_to_user binding must also be denied
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, self.active_link_id),
            expected_status=403,
            rooms=valid_rooms,
            sids={},
        )

    def test_allow_chat_false_and_ended_meeting_rules(self):
        db = self._make_db()
        # allow_chat=False blocks invitee (403) but allows host (200)
        self._run_api_catch(
            db,
            lambda: meetings_api.send_meeting_message(self.nochat_code, MeetingMessageRequest(content="Hi"), self.invitee_id),
            expected_status=403,
        )
        sent_host, _ = self._run_api(
            db,
            lambda: meetings_api.send_meeting_message(self.nochat_code, MeetingMessageRequest(content="Host note"), self.host_id),
        )
        self.assertEqual(sent_host["content"], "Host note")

        # Ended meeting allows authorized historical read (200), blocks send (400) for both host and invitee
        ended_msgs, _ = self._run_api(db, lambda: meetings_api.get_meeting_messages(self.ended_code, self.invitee_id))
        self.assertEqual(len(ended_msgs), 1)
        self._run_api_catch(
            db,
            lambda: meetings_api.send_meeting_message(self.ended_code, MeetingMessageRequest(content="Late"), self.invitee_id),
            expected_status=400,
        )
        self._run_api_catch(
            db,
            lambda: meetings_api.send_meeting_message(self.ended_code, MeetingMessageRequest(content="Late host"), self.host_id),
            expected_status=400,
        )

    def test_malformed_ids_and_lists_fail_closed(self):
        db = self._make_db()
        # Malformed removed_user_ids/invited_user_ids fails closed for non-host
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.badlist_code, self.invitee_id),
            expected_status=403,
        )
        # Blank user_id fails closed
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, "   "),
            expected_status=403,
        )

    def test_remove_peer_persists_before_eviction_and_rejects_self_or_db_failure(self):
        event_log = []
        db = self._make_db(event_log=event_log)
        emitted = []
        left_rooms = []

        async def fake_emit(event, data, room=None, to=None, **kwargs):
            event_log.append(f"emit:{event}")
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "to": to})

        async def fake_leave(sid, room):
            event_log.append(f"leave:{room}")
            left_rooms.append((sid, room))

        rooms = {
            self.code: {
                "sid-host": {"sid": "sid-host", "user_id": self.host_id, "is_host": True},
                "sid-inv": {"sid": "sid-inv", "user_id": self.invitee_id, "is_host": False},
            }
        }
        sids = {"sid-host": self.host_id, "sid-inv": self.invitee_id}

        async def run_action(target_db, target_sid):
            with patch.object(socket_manager, "get_database", return_value=target_db), \
                 patch.object(socket_manager.sio, "emit", side_effect=fake_emit), \
                 patch.object(socket_manager.sio, "leave_room", side_effect=fake_leave), \
                 patch.dict(socket_manager.meeting_rooms, rooms, clear=True), \
                 patch.dict(socket_manager.sid_to_user, sids, clear=True):
                await socket_manager.meeting_host_action(
                    "sid-host",
                    {"code": self.code, "action": "remove_peer", "target_sid": target_sid},
                )
                return copy.deepcopy(dict(socket_manager.meeting_rooms))

        # 1. Host self-removal rejected
        after_self = asyncio.run(run_action(db, "sid-host"))
        self.assertIn("sid-host", after_self[self.code])
        self.assertEqual(db.meetings.updates, [])
        self.assertEqual(emitted, [])

        # 2. DB failure prevents eviction and emits
        db_fail = self._make_db(fail_meeting_update=True)
        after_fail = asyncio.run(run_action(db_fail, "sid-inv"))
        self.assertIn("sid-inv", after_fail[self.code])
        self.assertEqual(emitted, [])

        # 3. matched_count=0 prevents eviction and emits
        db_zero = self._make_db(zero_match_meeting=True)
        after_zero = asyncio.run(run_action(db_zero, "sid-inv"))
        self.assertIn("sid-inv", after_zero[self.code])
        self.assertEqual(emitted, [])

        # 4. Successful removal persists BEFORE eviction/emits
        event_log.clear()
        after_ok = asyncio.run(run_action(db, "sid-inv"))
        self.assertNotIn("sid-inv", after_ok[self.code])
        self.assertEqual(event_log[0], "db_update")
        self.assertIn("emit:meeting_removed", event_log)
        self.assertIn("emit:meeting_peer_left", event_log)
        self.assertIn(f"leave:meeting:{self.code}", event_log)
        self.assertEqual(db.meetings.updates[0]["update"], {
            "$addToSet": {"removed_user_ids": self.invitee_id},
            "$pull": {"invited_user_ids": self.invitee_id},
        })

        # Removed invitee can no longer read meeting chat
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, self.invitee_id),
            expected_status=403,
        )

    def test_explicit_reinvitation_restores_authorization(self):
        db = self._make_db()
        # Initially self.removed_id is denied
        self._run_api_catch(
            db,
            lambda: meetings_api.get_meeting_messages(self.code, self.removed_id),
            expected_status=403,
        )
        # Host explicitly re-invites self.removed_id via update_meeting
        updated, _ = self._run_api(
            db,
            lambda: meetings_api.update_meeting(
                self.code,
                MeetingUpdateRequest(invited_user_ids=[self.invitee_id, self.removed_id]),
                self.host_id,
            ),
        )
        self.assertIn(self.removed_id, updated["invited_user_ids"])
        # Now self.removed_id can read meeting chat again
        msgs, _ = self._run_api(db, lambda: meetings_api.get_meeting_messages(self.code, self.removed_id))
        self.assertEqual(len(msgs), 1)


if __name__ == "__main__":
    unittest.main()
