"""Focused isolated security & compatibility tests for Batch 1A (F1.1).

Verifies that PUT /api/users/me emits strictly allowlisted user_profile_updated
payloads only to the user's personal Socket.IO room and authorized related peers,
never globally and never exposing sensitive account fields.

Uses an in-memory fake database and captured sio.emit calls so MongoDB Atlas
is never contacted and no production data is touched.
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

from app.api import users as users_api
from app.core.authz import build_public_user_profile
from app.schemas.user import UserUpdateRequest

FORBIDDEN_EVENT_FIELDS = {
    "password_hash",
    "phone_number",
    "privacy_settings",
    "notification_settings",
    "theme",
    "token_version",
    "access_token",
    "refresh_token",
    "otp_code",
    "internal_secret",
    "role",
}

ALLOWED_EVENT_FIELDS = {
    "id",
    "full_name",
    "username",
    "profile_picture",
    "about",
    "signature_emoji",
    "online_status",
    "last_seen",
}


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, fail_find=False):
        self.docs = list(docs or [])
        self.fail_find = fail_find

    def _matches(self, doc, query):
        for key, value in query.items():
            if key == "$or":
                if not any(self._matches(doc, sub) for sub in value):
                    return False
                continue
            if key == "$and":
                if not all(self._matches(doc, sub) for sub in value):
                    return False
                continue
            if isinstance(value, dict):
                if "$exists" in value and ((key in doc) != bool(value["$exists"])):
                    return False
                if "$ne" in value and doc.get(key) == value["$ne"]:
                    return False
            else:
                doc_val = doc.get(key)
                if isinstance(doc_val, list):
                    if value not in doc_val:
                        return False
                elif doc_val != value:
                    return False
        return True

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
        if self.fail_find:
            raise RuntimeError("Simulated database failure")
        matched = [
            self._project(doc, projection)
            for doc in self.docs
            if self._matches(doc, query)
        ]
        return FakeCursor(matched)

    async def update_one(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return


class FakeDB:
    def __init__(self, users=None, conversations=None, contacts=None, *, fail_conv_find=False):
        self.users = FakeCollection(users)
        self.conversations = FakeCollection(conversations, fail_find=fail_conv_find)
        self.contacts = FakeCollection(contacts)


class TestUserProfilePrivacyF1_1(unittest.TestCase):
    def _make_sample_world(self, *, privacy_settings=None, fail_conv_find=False):
        self.user_a_id = str(ObjectId())
        self.user_b_conv_id = str(ObjectId())       # Shares conversation with A (NOT saved by A)
        self.user_d_contact_id = str(ObjectId())    # Saved by A AND saved A
        self.user_c_unrelated_id = str(ObjectId())  # Completely unrelated

        now = datetime(2026, 12, 22, 7, 0, 0, tzinfo=timezone.utc)
        user_a_doc = {
            "_id": ObjectId(self.user_a_id),
            "full_name": "Alice Smith",
            "username": "alice_s",
            "phone_number": "+919876543210",
            "phone_verified": True,
            "password_hash": "$2b$12$FAKEBCRYPTHASHSHOULDNEVERLEAK1234567890",
            "profile_picture": "/uploads/avatars/alice.png",
            "about": "Original bio",
            "signature_emoji": "🚀",
            "theme": "ocean",
            "privacy_settings": privacy_settings or {
                "last_seen": "everyone",
                "online_status": "everyone",
                "profile_picture": "everyone",
                "about": "everyone",
                "read_receipts": True,
                "chronicle_privacy": "contacts",
            },
            "notification_settings": {
                "messages": True,
                "groups": False,
                "calls": True,
                "sound": True,
                "preview": False,
            },
            "token_version": 3,
            "created_at": now,
            "updated_at": now,
            "last_seen": now,
            "online_status": True,
        }

        conversations = [
            {
                "_id": ObjectId(),
                "type": "private",
                "participants": [self.user_a_id, self.user_b_conv_id],
            }
        ]
        contacts = [
            # D saved A -> D should be notified of A's profile updates
            {
                "_id": ObjectId(),
                "owner_id": self.user_d_contact_id,
                "registered_user_id": self.user_a_id,
            },
            # A saved D -> D is in A's contacts for "contacts" privacy setting
            {
                "_id": ObjectId(),
                "owner_id": self.user_a_id,
                "registered_user_id": self.user_d_contact_id,
            },
        ]
        return FakeDB(
            users=[user_a_doc],
            conversations=conversations,
            contacts=contacts,
            fail_conv_find=fail_conv_find,
        )

    def _run_update(self, db, req):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "kwargs": kwargs})

        async def run():
            with patch.object(users_api, "get_database", return_value=db), \
                 patch.object(users_api.sio, "emit", side_effect=fake_emit):
                response = await users_api.update_my_profile(req, current_user_id=self.user_a_id)
            return response

        response = asyncio.run(run())
        return response, emitted

    def test_profile_update_emits_only_to_self_and_authorized_peers_with_allowlist(self):
        db = self._make_sample_world()
        req = UserUpdateRequest(full_name="Alice Updated", about="New bio", signature_emoji="✨")

        response, emitted = self._run_update(db, req)

        # 1. API response retains full existing contract (without password_hash)
        self.assertEqual(response["id"], self.user_a_id)
        self.assertEqual(response["full_name"], "Alice Updated")
        self.assertEqual(response["username"], "alice_s")
        self.assertEqual(response["phone_number"], "+919876543210")
        self.assertEqual(response["about"], "New bio")
        self.assertEqual(response["signature_emoji"], "✨")
        self.assertEqual(response["theme"], "ocean")
        self.assertIn("privacy_settings", response)
        self.assertIn("notification_settings", response)
        self.assertNotIn("password_hash", response)

        # 2. Only targeted rooms emitted; zero global broadcasts
        self.assertTrue(all(e["event"] == "user_profile_updated" for e in emitted))
        self.assertTrue(all(e["room"] is not None for e in emitted))

        rooms = {e["room"] for e in emitted}
        self.assertEqual(
            rooms,
            {
                f"user:{self.user_a_id}",
                f"user:{self.user_b_conv_id}",
                f"user:{self.user_d_contact_id}",
            },
        )
        self.assertNotIn(f"user:{self.user_c_unrelated_id}", rooms)

        # 3. No event payload contains any forbidden/sensitive field
        for event in emitted:
            data = event["data"]
            self.assertTrue(set(data.keys()).issubset(ALLOWED_EVENT_FIELDS))
            self.assertEqual(data["id"], self.user_a_id)
            self.assertEqual(data["full_name"], "Alice Updated")
            self.assertEqual(data["username"], "alice_s")
            self.assertEqual(data["about"], "New bio")
            self.assertEqual(data["signature_emoji"], "✨")
            self.assertEqual(data["profile_picture"], "/uploads/avatars/alice.png")
            for forbidden in FORBIDDEN_EVENT_FIELDS:
                self.assertNotIn(forbidden, data, f"Forbidden field {forbidden} leaked in room {event['room']}")

    def test_contacts_privacy_both_asymmetric_directions(self):
        """Verify privacy='contacts' checks the owner's contact list strictly."""
        user_e_saved_owner_only = str(ObjectId())      # E saved A; A did NOT save E
        user_f_saved_by_owner_only = str(ObjectId())   # A saved F; F did NOT save A (shares conv)
        user_g_owner_saved_no_conv = str(ObjectId())   # A saved G; no shared conv, G did NOT save A

        db = self._make_sample_world(
            privacy_settings={
                "profile_picture": "contacts",
                "about": "contacts",
                "online_status": "contacts",
                "last_seen": "contacts",
            }
        )
        # Add asymmetric conversation with F
        db.conversations.docs.append({
            "_id": ObjectId(),
            "type": "private",
            "participants": [self.user_a_id, user_f_saved_by_owner_only],
        })
        # E saved A (one-way incoming)
        db.contacts.docs.append({
            "_id": ObjectId(),
            "owner_id": user_e_saved_owner_only,
            "registered_user_id": self.user_a_id,
        })
        # A saved F (one-way outgoing, shares conv)
        db.contacts.docs.append({
            "_id": ObjectId(),
            "owner_id": self.user_a_id,
            "registered_user_id": user_f_saved_by_owner_only,
        })
        # A saved G (one-way outgoing, no shared conv)
        db.contacts.docs.append({
            "_id": ObjectId(),
            "owner_id": self.user_a_id,
            "registered_user_id": user_g_owner_saved_no_conv,
        })

        _, emitted = self._run_update(db, UserUpdateRequest(about="Contacts only bio"))
        by_room = {e["room"]: e["data"] for e in emitted}

        # Incoming-only contact E receives update (so UI clears hidden fields) but CANNOT see contacts-only data
        self.assertIn(f"user:{user_e_saved_owner_only}", by_room)
        e_data = by_room[f"user:{user_e_saved_owner_only}"]
        self.assertEqual(e_data["profile_picture"], "")
        self.assertEqual(e_data["about"], "")
        self.assertNotIn("online_status", e_data)
        self.assertNotIn("last_seen", e_data)

        # Outgoing-only contact F (saved by A, shares conv) CAN see contacts-only data
        self.assertIn(f"user:{user_f_saved_by_owner_only}", by_room)
        f_data = by_room[f"user:{user_f_saved_by_owner_only}"]
        self.assertEqual(f_data["profile_picture"], "/uploads/avatars/alice.png")
        self.assertEqual(f_data["about"], "Contacts only bio")
        self.assertIn("online_status", f_data)
        self.assertIn("last_seen", f_data)

        # Outgoing contact G with no shared conv and not tracking A gets no unsolicited push
        self.assertNotIn(f"user:{user_g_owner_saved_no_conv}", by_room)

        # Strict allowlist check on every emitted payload
        for data in by_room.values():
            self.assertTrue(set(data.keys()).issubset(ALLOWED_EVENT_FIELDS))

    def test_unexpected_private_fields_never_leak(self):
        doc = {
            "_id": ObjectId(),
            "full_name": "Alice",
            "username": "alice",
            "password_hash": "$2b$12$secret",
            "phone_number": "+919999999999",
            "privacy_settings": {"profile_picture": "everyone", "about": "everyone"},
            "notification_settings": {"sound": True},
            "theme": "night",
            "otp_code": "123456",
            "internal_secret": "top-secret",
            "role": "superadmin",
        }
        payload = build_public_user_profile(doc, is_self=True)
        self.assertTrue(set(payload.keys()).issubset(ALLOWED_EVENT_FIELDS))
        for forbidden in FORBIDDEN_EVENT_FIELDS:
            self.assertNotIn(forbidden, payload)

    def test_privacy_settings_contacts_and_nobody_enforced(self):
        db = self._make_sample_world(
            privacy_settings={
                "profile_picture": "contacts",
                "about": "nobody",
                "online_status": "contacts",
                "last_seen": "nobody",
            }
        )
        req = UserUpdateRequest(profile_picture="/uploads/avatars/new.png")

        _, emitted = self._run_update(db, req)
        by_room = {e["room"]: e["data"] for e in emitted}

        # Self sees own fields (still strictly allowlisted)
        self_data = by_room[f"user:{self.user_a_id}"]
        self.assertEqual(self_data["profile_picture"], "/uploads/avatars/new.png")
        self.assertEqual(self_data["about"], "Original bio")
        self.assertIn("online_status", self_data)
        self.assertIn("last_seen", self_data)
        for forbidden in FORBIDDEN_EVENT_FIELDS:
            self.assertNotIn(forbidden, self_data)

        # Saved contact D sees picture & online_status, NOT about or last_seen
        contact_data = by_room[f"user:{self.user_d_contact_id}"]
        self.assertEqual(contact_data["profile_picture"], "/uploads/avatars/new.png")
        self.assertEqual(contact_data["about"], "")
        self.assertIn("online_status", contact_data)
        self.assertNotIn("last_seen", contact_data)

        # Non-contact conversation peer B sees neither picture, about, online_status, nor last_seen
        peer_data = by_room[f"user:{self.user_b_conv_id}"]
        self.assertEqual(peer_data["profile_picture"], "")
        self.assertEqual(peer_data["about"], "")
        self.assertNotIn("online_status", peer_data)
        self.assertNotIn("last_seen", peer_data)

    def test_peer_lookup_failure_does_not_broadcast_globally(self):
        db = self._make_sample_world(fail_conv_find=True)
        req = UserUpdateRequest(full_name="Alice Safe Fail")

        response, emitted = self._run_update(db, req)

        self.assertEqual(response["full_name"], "Alice Safe Fail")
        # Only self room emitted; never global
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["room"], f"user:{self.user_a_id}")
        self.assertNotIn("password_hash", emitted[0]["data"])

    def test_optional_and_missing_fields_handled_safely(self):
        minimal_doc = {
            "_id": ObjectId(),
            "full_name": "Minimal User",
            "username": "minimal",
            "password_hash": "secret",
            "phone_number": "+910000000000",
            "profile_picture": None,
            "about": None,
            "signature_emoji": "",
            "privacy_settings": None,
            "last_seen": None,
        }
        payload = build_public_user_profile(minimal_doc)
        self.assertEqual(payload["full_name"], "Minimal User")
        self.assertEqual(payload["username"], "minimal")
        self.assertEqual(payload["profile_picture"], "")
        self.assertEqual(payload["about"], "")
        self.assertEqual(payload["signature_emoji"], "🚀")
        self.assertEqual(payload["online_status"], False)
        self.assertNotIn("last_seen", payload)
        for forbidden in FORBIDDEN_EVENT_FIELDS:
            self.assertNotIn(forbidden, payload)


if __name__ == "__main__":
    unittest.main()
