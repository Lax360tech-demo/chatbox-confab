"""Focused isolated security & compatibility tests for Batch 1 / F1.4B.3.

Verifies poll authorization, option/state validation, and CAS vote concurrency:
- get_poll / vote_poll enforce parent conversation membership (403/404).
- Missing poll and missing parent conversation fail closed.
- ObjectId/string participant and voter ID normalization works consistently.
- Negative, out-of-range, duplicate, and excess single-choice indices return 400
  and preserve existing ballots with zero DB writes and zero Socket.IO emissions.
- Valid single-choice, multiple-choice, and vote-switching flows succeed.
- Explicitly closed polls and past expires_at values block voting and report is_closed=True.
- Datetime, UTC Z, timezone-offset, and naive expiry formats parse as UTC.
- Malformed non-empty expires_at values are rejected on create_poll (400).
- Optimistic CAS retry preserves concurrent votes, blocks concurrent poll closure,
  and returns 409 without emitting poll_updated when retries are exhausted.
- create_poll reuses require_conversation_member and preserves F1.4A sender privacy.
- Malformed/missing votes arrays are handled defensively in format_poll_response.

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

from app.api import polls as polls_api
from app.schemas.poll import PollCreateRequest, PollVoteRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeUpdateResult:
    def __init__(self, matched_count, modified_count=None):
        self.matched_count = matched_count
        self.modified_count = matched_count if modified_count is None else modified_count


class FakeCollection:
    def __init__(self, docs=None, *, on_before_update=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.inserts = []
        self.updates = []
        self.on_before_update = on_before_update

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
        if value is None:
            return doc_val is None
        return doc_val == value

    def _matches(self, doc, query):
        return all(self._match_clause(doc, k, v) for k, v in query.items())

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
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
        return None

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        self.inserts.append(copy.deepcopy(new_doc))
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        if self.on_before_update is not None:
            self.on_before_update(self, query, update)
        self.updates.append({"query": copy.deepcopy(query), "update": copy.deepcopy(update)})
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    for k, v in update["$set"].items():
                        doc[k] = copy.deepcopy(v)
                return FakeUpdateResult(matched_count=1, modified_count=1)
        return FakeUpdateResult(matched_count=0, modified_count=0)


class FakeDB:
    def __init__(self, users=None, conversations=None, messages=None, polls=None, *, on_before_poll_update=None):
        self.users = FakeCollection(users)
        self.conversations = FakeCollection(conversations)
        self.messages = FakeCollection(messages)
        self.polls = FakeCollection(polls, on_before_update=on_before_poll_update)


class TestPollsAuthzF1_4B3(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.alice_id = str(ObjectId())
        self.bob_id = str(ObjectId())
        self.eve_id = str(ObjectId())

        self.conv_ab_id = str(ObjectId())
        self.conv_oid_parts_id = str(ObjectId())

        self.single_poll_id = str(ObjectId())
        self.multi_poll_id = str(ObjectId())
        self.oid_parts_poll_id = str(ObjectId())
        self.orphan_poll_id = str(ObjectId())

        self.users = [
            {
                "_id": ObjectId(self.alice_id),
                "full_name": "Alice",
                "profile_picture": "/uploads/avatars/alice.png",
                "signature_emoji": "🚀",
                "privacy_settings": {"profile_picture": "nobody"},
            },
            {
                "_id": ObjectId(self.bob_id),
                "full_name": "Bob",
                "profile_picture": "/uploads/avatars/bob.png",
                "signature_emoji": "✨",
                "privacy_settings": {"profile_picture": "everyone"},
            },
            {
                "_id": ObjectId(self.eve_id),
                "full_name": "Eve",
                "profile_picture": "",
                "signature_emoji": "🔥",
            },
        ]

        self.conversations = [
            {
                "_id": ObjectId(self.conv_ab_id),
                "type": "group",
                "participants": [self.alice_id, self.bob_id],
            },
            {
                "_id": ObjectId(self.conv_oid_parts_id),
                "type": "group",
                "participants": [ObjectId(self.alice_id), ObjectId(self.bob_id)],
            },
        ]

        self.base_polls = [
            {
                "_id": ObjectId(self.single_poll_id),
                "conversation_id": self.conv_ab_id,
                "message_id": str(ObjectId()),
                "question": "Lunch?",
                "options": [
                    {"index": 0, "text": "Pizza", "votes": [self.alice_id]},
                    {"index": 1, "text": "Sushi", "votes": []},
                    {"index": 2, "text": "Tacos", "votes": []},
                ],
                "allow_multiple": False,
                "expires_at": None,
                "created_by": self.alice_id,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.multi_poll_id),
                "conversation_id": self.conv_ab_id,
                "message_id": str(ObjectId()),
                "question": "Days?",
                "options": [
                    {"index": 0, "text": "Mon", "votes": []},
                    {"index": 1, "text": "Tue", "votes": []},
                    {"index": 2, "text": "Wed", "votes": []},
                ],
                "allow_multiple": True,
                "expires_at": None,
                "created_by": self.alice_id,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.oid_parts_poll_id),
                "conversation_id": self.conv_oid_parts_id,
                "message_id": str(ObjectId()),
                "question": "OID parts?",
                "options": [
                    {"index": 0, "text": "Yes", "votes": [ObjectId(self.alice_id)]},
                    {"index": 1, "text": "No", "votes": []},
                ],
                "allow_multiple": False,
                "expires_at": None,
                "created_by": self.alice_id,
                "created_at": self.now,
            },
            {
                "_id": ObjectId(self.orphan_poll_id),
                "conversation_id": str(ObjectId()),  # missing conversation
                "message_id": str(ObjectId()),
                "question": "Orphan?",
                "options": [
                    {"index": 0, "text": "A", "votes": []},
                    {"index": 1, "text": "B", "votes": []},
                ],
                "allow_multiple": False,
                "expires_at": None,
                "created_by": self.alice_id,
                "created_at": self.now,
            },
        ]

    def _make_db(self, *, polls=None, on_before_poll_update=None):
        return FakeDB(
            users=self.users,
            conversations=self.conversations,
            polls=self.base_polls if polls is None else polls,
            on_before_poll_update=on_before_poll_update,
        )

    def _run_with_sio(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(polls_api, "get_database", return_value=db), \
                 patch.object(polls_api.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_get_poll_member_allowed_and_non_member_rejected(self):
        db = self._make_db()
        res, _ = self._run_with_sio(db, lambda: polls_api.get_poll(self.single_poll_id, self.bob_id))
        self.assertEqual(res["id"], self.single_poll_id)
        self.assertEqual(res["question"], "Lunch?")
        self.assertEqual(res["total_votes"], 1)
        self.assertFalse(res["is_closed"])

        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(db, lambda: polls_api.get_poll(self.single_poll_id, self.eve_id))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_get_poll_missing_poll_and_missing_parent_conversation(self):
        db = self._make_db()
        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(db, lambda: polls_api.get_poll(str(ObjectId()), self.alice_id))
        self.assertEqual(ctx.exception.status_code, 404)

        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(db, lambda: polls_api.get_poll(self.orphan_poll_id, self.alice_id))
        self.assertEqual(ctx.exception.status_code, 404)

    def test_vote_poll_non_member_rejected_no_write_no_emit(self):
        db = self._make_db()
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(polls_api, "get_database", return_value=db), \
                 patch.object(polls_api.sio, "emit", side_effect=fake_emit):
                return await polls_api.vote_poll(
                    self.single_poll_id,
                    PollVoteRequest(option_indices=[1]),
                    self.eve_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.polls.updates, [])
        self.assertEqual(emitted, [])

    def test_objectid_and_string_participant_and_voter_compatibility(self):
        db = self._make_db()
        got, _ = self._run_with_sio(db, lambda: polls_api.get_poll(self.oid_parts_poll_id, self.alice_id))
        self.assertEqual(got["user_votes"], [0])
        self.assertEqual(got["options"][0]["votes"], [self.alice_id])

        # Switch Alice's vote from 0 to 1 -> ObjectId voter ID replaced cleanly
        voted, emitted = self._run_with_sio(
            db,
            lambda: polls_api.vote_poll(self.oid_parts_poll_id, PollVoteRequest(option_indices=[1]), self.alice_id),
        )
        self.assertEqual(voted["user_votes"], [1])
        self.assertEqual(voted["options"][0]["votes"], [])
        self.assertEqual(voted["options"][1]["votes"], [self.alice_id])
        self.assertEqual(voted["total_votes"], 1)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["event"], "poll_updated")

    def test_vote_poll_invalid_indices_rejected_and_preserve_existing_ballot(self):
        invalid_cases = [
            (self.single_poll_id, [-1]),
            (self.single_poll_id, [99]),
            (self.single_poll_id, [0, 0]),
            (self.single_poll_id, [0, 1]),  # multiple on single-choice
            (self.multi_poll_id, [0, 0]),   # duplicate on multi-choice
            (self.multi_poll_id, [0, 5]),   # mixed valid + out-of-range
        ]
        for poll_id, bad_indices in invalid_cases:
            db = self._make_db()
            emitted = []

            async def fake_emit(event, data, room=None, **kwargs):
                emitted.append({"event": event})

            async def run():
                with patch.object(polls_api, "get_database", return_value=db), \
                     patch.object(polls_api.sio, "emit", side_effect=fake_emit):
                    return await polls_api.vote_poll(poll_id, PollVoteRequest(option_indices=bad_indices), self.alice_id)

            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(run())
            self.assertEqual(ctx.exception.status_code, 400, f"Failed for {bad_indices}")
            self.assertEqual(db.polls.updates, [], f"Should not write for {bad_indices}")
            self.assertEqual(emitted, [], f"Should not emit for {bad_indices}")

        # Verify Alice's original vote on option 0 in single_poll_id was preserved
        db = self._make_db()
        with self.assertRaises(HTTPException):
            self._run_with_sio(
                db,
                lambda: polls_api.vote_poll(self.single_poll_id, PollVoteRequest(option_indices=[99]), self.alice_id),
            )
        after, _ = self._run_with_sio(db, lambda: polls_api.get_poll(self.single_poll_id, self.alice_id))
        self.assertEqual(after["user_votes"], [0])
        self.assertEqual(after["total_votes"], 1)

    def test_valid_single_multiple_and_vote_switching(self):
        db = self._make_db()
        # Single-choice switch for Alice: 0 -> 2
        res1, emits1 = self._run_with_sio(
            db,
            lambda: polls_api.vote_poll(self.single_poll_id, PollVoteRequest(option_indices=[2]), self.alice_id),
        )
        self.assertEqual(res1["user_votes"], [2])
        self.assertEqual(res1["total_votes"], 1)
        self.assertEqual(res1["options"][0]["vote_count"], 0)
        self.assertEqual(res1["options"][2]["vote_count"], 1)
        self.assertEqual(res1["options"][2]["percentage"], 100.0)
        self.assertEqual(emits1[0]["room"], f"conv:{self.conv_ab_id}")

        # Multiple-choice for Bob: [0, 2]
        res2, _ = self._run_with_sio(
            db,
            lambda: polls_api.vote_poll(self.multi_poll_id, PollVoteRequest(option_indices=[0, 2]), self.bob_id),
        )
        self.assertEqual(res2["user_votes"], [0, 2])
        self.assertEqual(res2["total_votes"], 2)
        self.assertEqual(res2["options"][0]["percentage"], 50.0)
        self.assertEqual(res2["options"][2]["percentage"], 50.0)

        # Multiple-choice switch for Bob: [1]
        res3, _ = self._run_with_sio(
            db,
            lambda: polls_api.vote_poll(self.multi_poll_id, PollVoteRequest(option_indices=[1]), self.bob_id),
        )
        self.assertEqual(res3["user_votes"], [1])
        self.assertEqual(res3["total_votes"], 1)

    def test_explicit_closed_poll_blocks_voting_and_reports_is_closed(self):
        poll_id = ObjectId()
        closed_poll = {
            "_id": poll_id,
            "conversation_id": self.conv_ab_id,
            "question": "Closed?",
            "options": [{"index": 0, "text": "A", "votes": []}, {"index": 1, "text": "B", "votes": []}],
            "allow_multiple": False,
            "is_closed": True,
            "expires_at": None,
            "created_by": self.alice_id,
            "created_at": self.now,
        }
        db = self._make_db(polls=[closed_poll])
        got, _ = self._run_with_sio(db, lambda: polls_api.get_poll(str(poll_id), self.alice_id))
        self.assertTrue(got["is_closed"])

        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(db, lambda: polls_api.vote_poll(str(poll_id), PollVoteRequest(option_indices=[0]), self.alice_id))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(db.polls.updates, [])

    def test_expiry_formats_past_future_and_none(self):
        past = self.now - timedelta(minutes=10)
        future = self.now + timedelta(hours=2)

        past_values = [
            past,                                                    # aware datetime
            past.replace(tzinfo=None),                               # naive datetime (treated as UTC)
            past.isoformat().replace("+00:00", "Z"),                 # UTC Z string
            past.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),  # offset string
            past.replace(tzinfo=None).isoformat(),                   # naive ISO string
        ]
        for idx, exp in enumerate(past_values):
            pid = ObjectId()
            doc = {
                "_id": pid,
                "conversation_id": self.conv_ab_id,
                "question": f"Past {idx}",
                "options": [{"index": 0, "text": "A", "votes": []}, {"index": 1, "text": "B", "votes": []}],
                "allow_multiple": False,
                "expires_at": exp,
                "created_by": self.alice_id,
                "created_at": self.now,
            }
            db = self._make_db(polls=[doc])
            got, _ = self._run_with_sio(db, lambda: polls_api.get_poll(str(pid), self.alice_id))
            self.assertTrue(got["is_closed"], f"Expected closed for expires_at={exp!r}")
            with self.assertRaises(HTTPException) as ctx:
                self._run_with_sio(db, lambda: polls_api.vote_poll(str(pid), PollVoteRequest(option_indices=[0]), self.alice_id))
            self.assertEqual(ctx.exception.status_code, 400)

        future_values = [
            None,
            future,
            future.isoformat().replace("+00:00", "Z"),
            future.astimezone(timezone(timedelta(hours=-4))).isoformat(),
            future.replace(tzinfo=None).isoformat(),
        ]
        for idx, exp in enumerate(future_values):
            pid = ObjectId()
            doc = {
                "_id": pid,
                "conversation_id": self.conv_ab_id,
                "question": f"Open {idx}",
                "options": [{"index": 0, "text": "A", "votes": []}, {"index": 1, "text": "B", "votes": []}],
                "allow_multiple": False,
                "expires_at": exp,
                "created_by": self.alice_id,
                "created_at": self.now,
            }
            db = self._make_db(polls=[doc])
            got, _ = self._run_with_sio(db, lambda: polls_api.get_poll(str(pid), self.alice_id))
            self.assertFalse(got["is_closed"], f"Expected open for expires_at={exp!r}")

    def test_cas_retry_preserves_concurrent_vote(self):
        triggered = {"done": False}

        def simulate_concurrent_bob_vote(coll, query, update):
            if not triggered["done"]:
                triggered["done"] = True
                # Simulate Bob voting for option 1 right before Alice's CAS write
                coll.docs[0]["options"][1]["votes"].append(self.bob_id)

        poll_doc = copy.deepcopy(self.base_polls[0])
        poll_doc["options"][0]["votes"] = []
        db = self._make_db(polls=[poll_doc], on_before_poll_update=simulate_concurrent_bob_vote)

        res, emitted = self._run_with_sio(
            db,
            lambda: polls_api.vote_poll(self.single_poll_id, PollVoteRequest(option_indices=[0]), self.alice_id),
        )
        self.assertEqual(len(db.polls.updates), 2)  # 1st missed CAS, 2nd succeeded
        self.assertEqual(res["options"][0]["votes"], [self.alice_id])
        self.assertEqual(res["options"][1]["votes"], [self.bob_id])
        self.assertEqual(res["total_votes"], 2)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["data"]["total_votes"], 2)

    def test_cas_retry_detects_concurrent_poll_closure(self):
        def simulate_concurrent_close(coll, query, update):
            coll.docs[0]["is_closed"] = True

        db = self._make_db(polls=[self.base_polls[0]], on_before_poll_update=simulate_concurrent_close)
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(polls_api, "get_database", return_value=db), \
                 patch.object(polls_api.sio, "emit", side_effect=fake_emit):
                return await polls_api.vote_poll(
                    self.single_poll_id,
                    PollVoteRequest(option_indices=[1]),
                    self.bob_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(emitted, [])

    def test_cas_retry_exhaustion_returns_409_no_emit(self):
        counter = {"n": 0}

        def always_conflict(coll, query, update):
            counter["n"] += 1
            coll.docs[0]["options"][2]["votes"].append(f"other-{counter['n']}")

        db = self._make_db(polls=[self.base_polls[0]], on_before_poll_update=always_conflict)
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run():
            with patch.object(polls_api, "get_database", return_value=db), \
                 patch.object(polls_api.sio, "emit", side_effect=fake_emit):
                return await polls_api.vote_poll(
                    self.single_poll_id,
                    PollVoteRequest(option_indices=[1]),
                    self.bob_id,
                )

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(len(db.polls.updates), polls_api.MAX_VOTE_CAS_RETRIES)
        self.assertEqual(emitted, [])

    def test_create_poll_membership_expiry_validation_and_f1_4a_privacy(self):
        db = self._make_db()
        # Non-member rejected 403
        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(
                db,
                lambda: polls_api.create_poll(
                    PollCreateRequest(conversation_id=self.conv_ab_id, question="Q?", options=["A", "B"]),
                    self.eve_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.polls.inserts, [])

        # Missing conversation rejected 404
        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(
                db,
                lambda: polls_api.create_poll(
                    PollCreateRequest(conversation_id=str(ObjectId()), question="Q?", options=["A", "B"]),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 404)

        # Malformed non-empty expires_at rejected 400
        with self.assertRaises(HTTPException) as ctx:
            self._run_with_sio(
                db,
                lambda: polls_api.create_poll(
                    PollCreateRequest(
                        conversation_id=self.conv_ab_id,
                        question="Bad expiry?",
                        options=["A", "B"],
                        expires_at="not-a-date",
                    ),
                    self.alice_id,
                ),
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(db.polls.inserts, [])

        # Valid create by Alice (profile_picture=nobody) preserves F1.4A privacy & normalizes expires_at
        future_offset = (self.now + timedelta(hours=3)).astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat()
        created, emitted = self._run_with_sio(
            db,
            lambda: polls_api.create_poll(
                PollCreateRequest(
                    conversation_id=self.conv_oid_parts_id,
                    question="Team sync?",
                    options=["Morning", "Afternoon"],
                    expires_at=future_offset,
                ),
                self.alice_id,
            ),
        )
        self.assertFalse(created["is_closed"])
        self.assertTrue(db.polls.inserts[0]["expires_at"].endswith("Z"))
        recv_events = [e for e in emitted if e["event"] == "receive_message"]
        self.assertTrue(len(recv_events) > 0)
        self.assertEqual(recv_events[0]["data"]["sender_avatar"], "")

    def test_format_poll_response_handles_malformed_votes_defensively(self):
        poll = {
            "_id": ObjectId(),
            "conversation_id": self.conv_ab_id,
            "question": "Malformed?",
            "options": [
                {"index": 0, "text": "A", "votes": None},
                {"index": 1, "text": "B", "votes": [ObjectId(self.alice_id), None]},
            ],
            "allow_multiple": False,
            "created_by": self.alice_id,
            "created_at": self.now,
        }
        formatted = polls_api.format_poll_response(poll, self.alice_id)
        self.assertEqual(formatted["options"][0]["votes"], [])
        self.assertEqual(formatted["options"][1]["votes"], [self.alice_id])
        self.assertEqual(formatted["total_votes"], 1)
        self.assertEqual(formatted["user_votes"], [1])
        self.assertFalse(formatted["is_closed"])


if __name__ == "__main__":
    unittest.main()
