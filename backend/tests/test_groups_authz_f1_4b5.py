"""Focused isolated security & compatibility tests for Batch 1 / F1.4B.5.

Verifies group membership validation, ID normalization, co-admin compatibility,
and F1.4A privacy preservation:
- leave_group:
  - Authorized member succeeds (200), pulls from group/conv, emits expected events.
  - Non-member receives 403 with zero DB writes and zero Socket.IO events.
  - Missing group returns 404.
  - Malformed/missing members list fails closed (403).
  - ObjectId/string participants and uppercase group_id work consistently.
- create_group:
  - Valid members create group & conversation with canonical string IDs.
  - Nonexistent, malformed, and blank member IDs are rejected before any insert/emit.
  - Uppercase/lowercase duplicate ObjectIds are deduplicated.
  - Creator included in member_ids is stored exactly once (not rejected).
- Co-admin regression (Decision 2):
  - Co-admin can update group, add member, remove ordinary member, and remove
    another co-admin.
  - Creator cannot be removed (including with uppercase ObjectId representation).
- F1.4A privacy regression:
  - member_details privacy filtering and peer group_created public-only payload
    remain intact.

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

from app.api import groups as groups_api
from app.schemas.group import GroupCreateRequest, GroupMemberActionRequest, GroupUpdateRequest


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.inserts = []
        self.updates = []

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
            return True
        if value is None:
            return doc_val is None
        return doc_val == value

    def _matches(self, doc, query):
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
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update):
        self.updates.append({"query": copy.deepcopy(query), "update": copy.deepcopy(update)})
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if isinstance(v, dict) and "$each" in v:
                            for item in v["$each"]:
                                if item not in lst:
                                    lst.append(copy.deepcopy(item))
                        elif v not in lst:
                            lst.append(copy.deepcopy(v))
                if "$pull" in update:
                    for k, v in update["$pull"].items():
                        if isinstance(doc.get(k), list):
                            if isinstance(v, dict) and "$in" in v:
                                doc[k] = [item for item in doc[k] if item not in v["$in"]]
                            else:
                                doc[k] = [item for item in doc[k] if item != v]
                return


class FakeDB:
    def __init__(self, users=None, contacts=None, groups=None, conversations=None):
        self.users = FakeCollection(users)
        self.contacts = FakeCollection(contacts)
        self.groups = FakeCollection(groups)
        self.conversations = FakeCollection(conversations)


class TestGroupsAuthzF1_4B5(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 9, 45, 0, tzinfo=timezone.utc)
        self.creator_id = str(ObjectId())
        self.admin1_id = str(ObjectId())
        self.admin2_id = str(ObjectId())
        self.member_id = str(ObjectId())
        self.new_user_id = str(ObjectId())
        self.outsider_id = str(ObjectId())

        self.group_id = str(ObjectId())
        self.conv_id = str(ObjectId())
        self.malformed_group_id = str(ObjectId())
        self.oid_group_id = str(ObjectId())
        self.oid_conv_id = str(ObjectId())

        self.users = [
            {
                "_id": ObjectId(self.creator_id),
                "full_name": "Creator",
                "username": "creator",
                "profile_picture": "/uploads/avatars/creator.png",
                "signature_emoji": "🚀",
                "privacy_settings": {"profile_picture": "everyone"},
            },
            {
                "_id": ObjectId(self.admin1_id),
                "full_name": "Admin One",
                "username": "admin1",
                "profile_picture": "/uploads/avatars/admin1.png",
                "signature_emoji": "✨",
                "privacy_settings": {"profile_picture": "contacts"},
            },
            {
                "_id": ObjectId(self.admin2_id),
                "full_name": "Admin Two",
                "username": "admin2",
                "profile_picture": "/uploads/avatars/admin2.png",
                "signature_emoji": "🔥",
                "privacy_settings": {"profile_picture": "nobody"},
            },
            {
                "_id": ObjectId(self.member_id),
                "full_name": "Member",
                "username": "member",
                "profile_picture": "",
                "signature_emoji": "🎯",
            },
            {
                "_id": ObjectId(self.new_user_id),
                "full_name": "New User",
                "username": "newuser",
                "profile_picture": "",
                "signature_emoji": "🌟",
            },
            {
                "_id": ObjectId(self.outsider_id),
                "full_name": "Outsider",
                "username": "outsider",
                "profile_picture": "",
                "signature_emoji": "👀",
            },
        ]

        # admin1 saved creator as contact (so creator sees admin1's contacts-only avatar)
        self.contacts = [
            {"owner_id": self.admin1_id, "registered_user_id": self.creator_id},
        ]

        self.groups = [
            {
                "_id": ObjectId(self.group_id),
                "group_name": "Team Alpha",
                "group_picture": "",
                "description": "Core team",
                "creator_id": self.creator_id,
                "admins": [self.creator_id, self.admin1_id, self.admin2_id],
                "members": [self.creator_id, self.admin1_id, self.admin2_id, self.member_id],
                "created_at": self.now,
                "updated_at": self.now,
            },
            {
                "_id": ObjectId(self.malformed_group_id),
                "group_name": "Broken",
                "creator_id": self.creator_id,
                "admins": "not-a-list",
                "members": "corrupted",
                "created_at": self.now,
                "updated_at": self.now,
            },
            {
                "_id": ObjectId(self.oid_group_id),
                "group_name": "OID Group",
                "creator_id": ObjectId(self.creator_id),
                "admins": [ObjectId(self.creator_id), ObjectId(self.admin1_id)],
                "members": [ObjectId(self.creator_id), ObjectId(self.admin1_id), ObjectId(self.member_id)],
                "created_at": self.now,
                "updated_at": self.now,
            },
        ]

        self.conversations = [
            {
                "_id": ObjectId(self.conv_id),
                "type": "group",
                "group_id": self.group_id,
                "participants": [self.creator_id, self.admin1_id, self.admin2_id, self.member_id],
            },
            {
                "_id": ObjectId(self.oid_conv_id),
                "type": "group",
                "group_id": self.oid_group_id,
                "participants": [self.creator_id, self.admin1_id, self.member_id],
            },
        ]

    def _make_db(self):
        return FakeDB(
            users=self.users,
            contacts=self.contacts,
            groups=self.groups,
            conversations=self.conversations,
        )

    def _run(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(groups_api, "get_database", return_value=db), \
                 patch.object(groups_api.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        return asyncio.run(run()), emitted

    def test_leave_group_member_allowed_and_uppercase_group_id(self):
        db = self._make_db()
        res, emitted = self._run(db, lambda: groups_api.leave_group(self.group_id.upper(), self.member_id))
        self.assertTrue(res["success"])
        self.assertEqual(db.conversations.updates[0]["query"]["$and"][1], {"type": "group", "group_id": self.group_id})
        events = [e["event"] for e in emitted]
        self.assertIn("member_removed", events)
        self.assertIn("conversation_deleted", events)
        self.assertIn("group_updated", events)
        removed_evt = next(e for e in emitted if e["event"] == "member_removed")
        self.assertEqual(removed_evt["data"]["group_id"], self.group_id)

    def test_leave_group_non_member_missing_malformed_and_oid_compat(self):
        db = self._make_db()
        # Non-member rejected 403, zero writes, zero emits
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event})

        async def run_outsider():
            with patch.object(groups_api, "get_database", return_value=db), \
                 patch.object(groups_api.sio, "emit", side_effect=fake_emit):
                return await groups_api.leave_group(self.group_id, self.outsider_id)

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(run_outsider())
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.groups.updates, [])
        self.assertEqual(db.conversations.updates, [])
        self.assertEqual(emitted, [])

        # Missing group returns 404
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: groups_api.leave_group(str(ObjectId()), self.member_id))
        self.assertEqual(ctx.exception.status_code, 404)

        # Malformed members fails closed 403
        with self.assertRaises(HTTPException) as ctx:
            self._run(db, lambda: groups_api.leave_group(self.malformed_group_id, self.creator_id))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(db.groups.updates, [])

        # ObjectId member compatibility succeeds
        res_oid, _ = self._run(db, lambda: groups_api.leave_group(self.oid_group_id, self.member_id))
        self.assertTrue(res_oid["success"])

    def test_create_group_rejects_nonexistent_malformed_and_blank_member_ids(self):
        bad_lists = [
            ([str(ObjectId())], 404),            # nonexistent
            (["not-an-object-id"], 400),         # malformed
            (["   "], 400),                      # blank
            ([self.member_id, str(ObjectId())], 404),  # mixed valid + nonexistent
        ]
        for bad_members, expected_status in bad_lists:
            db = self._make_db()
            emitted = []

            async def fake_emit(event, data, room=None, **kwargs):
                emitted.append({"event": event})

            async def run():
                with patch.object(groups_api, "get_database", return_value=db), \
                     patch.object(groups_api.sio, "emit", side_effect=fake_emit):
                    return await groups_api.create_group(
                        GroupCreateRequest(group_name="Bad Group", member_ids=bad_members),
                        self.creator_id,
                    )

            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(run())
            self.assertEqual(ctx.exception.status_code, expected_status, f"Failed for {bad_members}")
            self.assertEqual(db.groups.inserts, [], f"Group inserted for {bad_members}")
            self.assertEqual(db.conversations.inserts, [], f"Conv inserted for {bad_members}")
            self.assertEqual(emitted, [], f"Event emitted for {bad_members}")

    def test_create_group_deduplicates_canonical_ids_and_preserves_f1_4a_privacy(self):
        db = self._make_db()
        req = GroupCreateRequest(
            group_name="Canonical Team",
            member_ids=[
                self.creator_id.upper(),   # creator self-listed uppercase -> must NOT reject, dedup to 1
                self.admin1_id.upper(),    # duplicate uppercase
                self.admin1_id,            # duplicate lowercase
                self.admin2_id,
            ],
        )
        created, emitted = self._run(db, lambda: groups_api.create_group(req, self.creator_id))
        expected_members = [self.creator_id, self.admin1_id, self.admin2_id]
        self.assertEqual(created["members"], expected_members)
        self.assertEqual(db.groups.inserts[0]["members"], expected_members)
        self.assertEqual(db.conversations.inserts[0]["participants"], expected_members)

        # F1.4A privacy intact: creator sees admin1's contacts-only avatar, NOT admin2's nobody avatar
        creator_details = {m["id"]: m for m in created["member_details"]}
        self.assertEqual(creator_details[self.admin1_id]["profile_picture"], "/uploads/avatars/admin1.png")
        self.assertEqual(creator_details[self.admin2_id]["profile_picture"], "")

        # Peer group_created payload MUST be public-only (is_self=False, is_contact=False)
        peer_evt = next(e for e in emitted if e["event"] == "group_created" and e["room"] == f"user:{self.admin2_id}")
        peer_details = {m["id"]: m for m in peer_evt["data"]["member_details"]}
        self.assertEqual(peer_details[self.admin1_id]["profile_picture"], "")
        self.assertEqual(peer_details[self.admin2_id]["profile_picture"], "")

    def test_coadmin_permissions_preserved_and_creator_protected_case_insensitive(self):
        db = self._make_db()
        # Co-admin can update group info
        updated, _ = self._run(
            db,
            lambda: groups_api.update_group(
                self.group_id.upper(),
                GroupUpdateRequest(group_name="Team Alpha v2"),
                self.admin1_id,
            ),
        )
        self.assertEqual(updated["group_name"], "Team Alpha v2")

        # Co-admin can add a member
        added, _ = self._run(
            db,
            lambda: groups_api.add_group_member(
                self.group_id.upper(),
                GroupMemberActionRequest(user_id=self.new_user_id),
                self.admin1_id,
            ),
        )
        self.assertEqual(added["added_user_ids"], [self.new_user_id])

        # Co-admin can remove an ordinary member
        rem_member, _ = self._run(
            db,
            lambda: groups_api.remove_group_member(self.group_id, self.member_id, self.admin1_id),
        )
        self.assertTrue(rem_member["success"])

        # Decision 2: Co-admin can remove another co-admin
        rem_coadmin, _ = self._run(
            db,
            lambda: groups_api.remove_group_member(self.group_id, self.admin2_id, self.admin1_id),
        )
        self.assertTrue(rem_coadmin["success"])

        # Creator CANNOT be removed, including with uppercase ObjectId representation
        with self.assertRaises(HTTPException) as ctx:
            self._run(
                db,
                lambda: groups_api.remove_group_member(self.group_id, self.creator_id.upper(), self.admin1_id),
            )
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
