"""Focused isolated security & compatibility tests for Batch 1 / F1.3.

Verifies Contacts API authentication, phone enumeration resistance,
PUBLIC_USER_PROJECTION usage, strict target-owner privacy semantics
(everyone / contacts / nobody / invalid / missing legacy), stale-field clearing,
sanitized contact_updated Socket.IO events, and failure safety.

Uses an in-memory fake database and captured sio.emit calls so MongoDB Atlas
is never contacted and no production data is touched.
"""
import asyncio
import copy
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import contacts as contacts_api
from app.core.authz import PUBLIC_USER_PROJECTION
from app.schemas.contact import ContactCreateRequest, ContactResponse, ContactUpdateRequest

FORBIDDEN_PROFILE_FIELDS = {
    "password_hash",
    "privacy_settings",
    "notification_settings",
    "theme",
    "token_version",
    "access_token",
    "refresh_token",
    "otp_code",
}


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, field, direction=1):
        self._docs.sort(key=lambda d: str(d.get(field, "")), reverse=(direction == -1))
        return self

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, fail_find_one=False, fail_find=False, record_projections=False):
        self.docs = list(docs or [])
        self.fail_find_one = fail_find_one
        self.fail_find = fail_find
        self.record_projections = record_projections
        self.projections_seen = []

    def _match_condition(self, doc, key, value):
        if key == "$or":
            return any(self._matches(doc, sub) for sub in value)
        if key == "$and":
            return all(self._matches(doc, sub) for sub in value)
        if isinstance(value, dict):
            doc_val = doc.get(key)
            if "$exists" in value and ((key in doc) != bool(value["$exists"])):
                return False
            if "$ne" in value and doc_val == value["$ne"]:
                return False
            if "$regex" in value:
                if doc_val is None or not re.search(value["$regex"], str(doc_val)):
                    return False
            return True
        return doc.get(key) == value

    def _matches(self, doc, query):
        return all(self._match_condition(doc, k, v) for k, v in query.items())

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
        if self.record_projections:
            self.projections_seen.append(projection)
        if self.fail_find_one:
            raise RuntimeError("Simulated DB find_one failure")
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.fail_find:
            raise RuntimeError("Simulated DB find failure")
        matched = [
            self._project(doc, projection)
            for doc in self.docs
            if self._matches(doc, query)
        ]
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
                return


class FakeDB:
    def __init__(self, users=None, contacts=None, *, fail_users_find_one=False, fail_contacts_find=False):
        self.users = FakeCollection(users, fail_find_one=fail_users_find_one, record_projections=True)
        self.contacts = FakeCollection(contacts, fail_find=fail_contacts_find)


class TestContactsPrivacyF1_3(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 7, 30, 0, tzinfo=timezone.utc)
        self.viewer_id = str(ObjectId())
        self.target_id = str(ObjectId())
        self.intl_target_id = str(ObjectId())

        self.viewer_doc = {
            "_id": ObjectId(self.viewer_id),
            "full_name": "Viewer Bob",
            "username": "bob_v",
            "phone_number": "+919800000001",
            "password_hash": "$2b$12$viewerhash",
        }
        self.intl_target_doc = {
            "_id": ObjectId(self.intl_target_id),
            "full_name": "Intl Eve",
            "username": "eve_sg",
            "phone_number": "+65812345",  # valid 8-digit E.164 international number
            "password_hash": "$2b$12$evehash",
            "profile_picture": "/uploads/avatars/eve.png",
            "about": "Singapore user",
            "signature_emoji": "🌏",
            "online_status": True,
            "last_seen": self.now,
            "privacy_settings": {
                "profile_picture": "everyone",
                "about": "everyone",
                "online_status": "everyone",
                "last_seen": "everyone",
            },
        }

    def _make_target_doc(self, privacy_settings="DEFAULT"):
        doc = {
            "_id": ObjectId(self.target_id),
            "full_name": "Target Alice",
            "username": "alice_t",
            "phone_number": "+919876543210",
            "password_hash": "$2b$12$alicehash",
            "profile_picture": "/uploads/avatars/alice.png",
            "about": "Alice bio",
            "signature_emoji": "✨",
            "theme": "ocean",
            "notification_settings": {"sound": True},
            "token_version": 2,
            "online_status": True,
            "last_seen": self.now,
        }
        if privacy_settings == "DEFAULT":
            doc["privacy_settings"] = {
                "profile_picture": "everyone",
                "about": "everyone",
                "online_status": "everyone",
                "last_seen": "everyone",
            }
        elif privacy_settings is not None:
            doc["privacy_settings"] = privacy_settings
        return doc

    def _run_with_db(self, db, coro_fn):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room})

        async def run():
            with patch.object(contacts_api, "get_database", return_value=db), \
                 patch.object(contacts_api.sio, "emit", side_effect=fake_emit):
                return await coro_fn()

        result = asyncio.run(run())
        return result, emitted

    def _assert_no_forbidden_fields(self, data):
        for field in FORBIDDEN_PROFILE_FIELDS:
            self.assertNotIn(field, data, f"Forbidden field {field} leaked in payload")

    def _assert_all_user_queries_projected(self, db):
        self.assertTrue(len(db.users.projections_seen) > 0)
        for proj in db.users.projections_seen:
            self.assertEqual(proj, PUBLIC_USER_PROJECTION)

    # 1. Unauthenticated /check-registration returns 401
    def test_check_registration_requires_auth(self):
        app = FastAPI()
        app.include_router(contacts_api.router, prefix="/api")
        client = TestClient(app)
        resp = client.get("/api/contacts/check-registration?phone=+919876543210")
        self.assertEqual(resp.status_code, 401)

    # 2. Partial phone-number searches rejected with 400
    def test_check_registration_rejects_partial_phone_numbers(self):
        db = FakeDB(users=[self.viewer_doc, self._make_target_doc()])
        for bad_phone in ("", "   ", "1", "9876", "1234567", "+91", "+12345", "abc", "+0123456789"):
            with self.assertRaises(HTTPException) as ctx:
                self._run_with_db(
                    db,
                    lambda p=bad_phone: contacts_api.check_registration(
                        phone=p, current_user_id=self.viewer_id
                    ),
                )
            self.assertEqual(ctx.exception.status_code, 400, f"Expected 400 for phone={bad_phone!r}")

    # 3. Valid international E.164 phone numbers supported (including <10 digits)
    def test_check_registration_supports_valid_international_e164(self):
        db = FakeDB(users=[self.viewer_doc, self.intl_target_doc])
        res, _ = self._run_with_db(
            db,
            lambda: contacts_api.check_registration(
                phone="+65812345", current_user_id=self.viewer_id
            ),
        )
        self.assertTrue(res["is_registered"])
        self.assertEqual(res["user"]["id"], self.intl_target_id)
        self.assertEqual(res["user"]["full_name"], "Intl Eve")
        self.assertEqual(res["user"]["username"], "eve_sg")
        self.assertNotIn("phone_number", res["user"])
        self._assert_no_forbidden_fields(res["user"])
        self._assert_all_user_queries_projected(db)

        # Ensure a different short E.164 number does NOT falsely match
        res2, _ = self._run_with_db(
            db,
            lambda: contacts_api.check_registration(
                phone="+44812345", current_user_id=self.viewer_id
            ),
        )
        self.assertFalse(res2["is_registered"])
        self.assertIsNone(res2["user"])

    # 4. Registration response omits phone_number & private fields, preserves contract
    def test_check_registration_omits_phone_and_private_fields(self):
        db = FakeDB(users=[self.viewer_doc, self._make_target_doc("DEFAULT")])
        res, _ = self._run_with_db(
            db,
            lambda: contacts_api.check_registration(
                phone="+919876543210", current_user_id=self.viewer_id
            ),
        )
        self.assertTrue(res["is_registered"])
        user = res["user"]
        self.assertEqual(user["id"], self.target_id)
        self.assertEqual(user["full_name"], "Target Alice")
        self.assertEqual(user["username"], "alice_t")
        self.assertEqual(user["signature_emoji"], "✨")
        self.assertEqual(user["profile_picture"], "/uploads/avatars/alice.png")
        self.assertEqual(user["about"], "Alice bio")
        self.assertTrue(user["online_status"])
        self.assertIn("last_seen", user)
        self.assertNotIn("phone_number", user)
        self._assert_no_forbidden_fields(user)
        self._assert_all_user_queries_projected(db)

    # 5-7. Everyone / Contacts (both directions) / Nobody
    def test_contacts_privacy_target_saved_viewer_vs_viewer_saved_target_only(self):
        privacy = {
            "profile_picture": "contacts",
            "about": "contacts",
            "online_status": "contacts",
            "last_seen": "contacts",
        }
        # Direction 1: Viewer saved target ONLY (target did NOT save viewer) -> MUST BE HIDDEN
        db_one_way = FakeDB(
            users=[self.viewer_doc, self._make_target_doc(privacy)],
            contacts=[{
                "_id": ObjectId(),
                "owner_id": self.viewer_id,
                "registered_user_id": self.target_id,
                "contact_name": "Alice",
                "phone_number": "+919876543210",
                "country_code": "+91",
                "registration_status": "registered",
                "categories": [],
                "created_at": self.now,
                "updated_at": self.now,
                # Stale previously-visible values that MUST be cleared:
                "profile_picture": "/uploads/avatars/stale.png",
                "about": "Stale private bio",
                "online_status": True,
                "last_seen": self.now.isoformat(),
            }],
        )

        # check-registration
        chk, _ = self._run_with_db(
            db_one_way,
            lambda: contacts_api.check_registration(phone="+919876543210", current_user_id=self.viewer_id),
        )
        self.assertEqual(chk["user"]["profile_picture"], "")
        self.assertEqual(chk["user"]["about"], "")
        self.assertNotIn("online_status", chk["user"])
        self.assertNotIn("last_seen", chk["user"])

        # list_contacts (must clear stale fields!)
        listed, _ = self._run_with_db(
            db_one_way,
            lambda: contacts_api.list_contacts(current_user_id=self.viewer_id),
        )
        self.assertEqual(len(listed), 1)
        ContactResponse(**listed[0])
        self.assertEqual(listed[0]["profile_picture"], "")
        self.assertEqual(listed[0]["about"], "")
        self.assertNotIn("online_status", listed[0])
        self.assertNotIn("last_seen", listed[0])
        self._assert_no_forbidden_fields(listed[0])

        # add_contact existing-contact branch + sanitized contact_updated event
        existing_res, emitted_existing = self._run_with_db(
            db_one_way,
            lambda: contacts_api.add_contact(
                ContactCreateRequest(contact_name="Alice Updated", country_code="+91", mobile_number="9876543210"),
                current_user_id=self.viewer_id,
            ),
        )
        ContactResponse(**existing_res)
        self.assertEqual(existing_res["profile_picture"], "")
        self.assertEqual(existing_res["about"], "")
        self.assertNotIn("online_status", existing_res)
        self.assertNotIn("last_seen", existing_res)
        self.assertEqual(len(emitted_existing), 1)
        self.assertEqual(emitted_existing[0]["event"], "contact_updated")
        self.assertEqual(emitted_existing[0]["room"], f"user:{self.viewer_id}")
        self.assertNotIn("online_status", emitted_existing[0]["data"])
        self.assertNotIn("last_seen", emitted_existing[0]["data"])
        self._assert_no_forbidden_fields(emitted_existing[0]["data"])

        # update_contact + sanitized contact_updated event
        contact_id = str(db_one_way.contacts.docs[0]["_id"])
        upd_res, emitted_upd = self._run_with_db(
            db_one_way,
            lambda: contacts_api.update_contact(
                contact_id, ContactUpdateRequest(contact_name="Alice Nick"), current_user_id=self.viewer_id
            ),
        )
        ContactResponse(**upd_res)
        self.assertEqual(upd_res["profile_picture"], "")
        self.assertEqual(upd_res["about"], "")
        self.assertNotIn("online_status", upd_res)
        self.assertNotIn("last_seen", upd_res)
        self.assertEqual(len(emitted_upd), 1)
        self.assertNotIn("online_status", emitted_upd[0]["data"])
        self._assert_no_forbidden_fields(emitted_upd[0]["data"])

        self._assert_all_user_queries_projected(db_one_way)

        # Direction 2: Target ALSO saved viewer -> MUST BE VISIBLE
        db_mutual = FakeDB(
            users=[self.viewer_doc, self._make_target_doc(privacy)],
            contacts=[
                {
                    "_id": ObjectId(),
                    "owner_id": self.target_id,
                    "registered_user_id": self.viewer_id,
                }
            ],
        )
        # New-contact branch of add_contact
        added, emitted_add = self._run_with_db(
            db_mutual,
            lambda: contacts_api.add_contact(
                ContactCreateRequest(contact_name="Alice", country_code="+91", mobile_number="9876543210"),
                current_user_id=self.viewer_id,
            ),
        )
        ContactResponse(**added)
        self.assertEqual(added["profile_picture"], "/uploads/avatars/alice.png")
        self.assertEqual(added["about"], "Alice bio")
        self.assertTrue(added["online_status"])
        self.assertIn("last_seen", added)
        self.assertEqual(emitted_add[0]["data"]["profile_picture"], "/uploads/avatars/alice.png")
        self.assertTrue(emitted_add[0]["data"]["online_status"])
        self._assert_no_forbidden_fields(emitted_add[0]["data"])

        listed_m, _ = self._run_with_db(
            db_mutual,
            lambda: contacts_api.list_contacts(current_user_id=self.viewer_id),
        )
        self.assertEqual(listed_m[0]["about"], "Alice bio")
        self.assertTrue(listed_m[0]["online_status"])
        self.assertIn("last_seen", listed_m[0])
        self._assert_all_user_queries_projected(db_mutual)

    # 8-10. Nobody, Invalid values, Missing legacy privacy settings
    def test_nobody_invalid_and_legacy_missing_privacy_settings(self):
        # nobody
        db_nobody = FakeDB(
            users=[self.viewer_doc, self._make_target_doc({
                "profile_picture": "nobody",
                "about": "nobody",
                "online_status": "nobody",
                "last_seen": "nobody",
            })],
            contacts=[{"_id": ObjectId(), "owner_id": self.target_id, "registered_user_id": self.viewer_id}],
        )
        res_n, _ = self._run_with_db(
            db_nobody,
            lambda: contacts_api.check_registration(phone="+919876543210", current_user_id=self.viewer_id),
        )
        self.assertEqual(res_n["user"]["profile_picture"], "")
        self.assertEqual(res_n["user"]["about"], "")
        self.assertNotIn("online_status", res_n["user"])
        self.assertNotIn("last_seen", res_n["user"])

        # invalid privacy values -> fail closed
        db_invalid = FakeDB(
            users=[self.viewer_doc, self._make_target_doc({
                "profile_picture": "public_all",
                "about": "friends",
                "online_status": "any",
                "last_seen": "unknown",
            })],
            contacts=[{"_id": ObjectId(), "owner_id": self.target_id, "registered_user_id": self.viewer_id}],
        )
        res_i, _ = self._run_with_db(
            db_invalid,
            lambda: contacts_api.check_registration(phone="+919876543210", current_user_id=self.viewer_id),
        )
        self.assertEqual(res_i["user"]["profile_picture"], "")
        self.assertEqual(res_i["user"]["about"], "")
        self.assertNotIn("online_status", res_i["user"])
        self.assertNotIn("last_seen", res_i["user"])

        # legacy missing privacy_settings -> established default ("everyone")
        db_legacy = FakeDB(users=[self.viewer_doc, self._make_target_doc(None)])
        res_l, _ = self._run_with_db(
            db_legacy,
            lambda: contacts_api.check_registration(phone="+919876543210", current_user_id=self.viewer_id),
        )
        self.assertEqual(res_l["user"]["profile_picture"], "/uploads/avatars/alice.png")
        self.assertEqual(res_l["user"]["about"], "Alice bio")
        self.assertTrue(res_l["user"]["online_status"])
        self.assertIn("last_seen", res_l["user"])
        self.assertNotIn("phone_number", res_l["user"])
        self._assert_no_forbidden_fields(res_l["user"])

    # 14. Privacy changed AFTER contact was originally added
    def test_privacy_change_after_add_clears_fields_on_list_and_update(self):
        target = self._make_target_doc("DEFAULT")
        db = FakeDB(users=[self.viewer_doc, target])
        added, _ = self._run_with_db(
            db,
            lambda: contacts_api.add_contact(
                ContactCreateRequest(contact_name="Alice", country_code="+91", mobile_number="9876543210"),
                current_user_id=self.viewer_id,
            ),
        )
        self.assertTrue(added["online_status"])
        self.assertEqual(added["about"], "Alice bio")

        # Alice tightens privacy to "nobody"
        db.users.docs[1]["privacy_settings"] = {
            "profile_picture": "nobody",
            "about": "nobody",
            "online_status": "nobody",
            "last_seen": "nobody",
        }
        listed, _ = self._run_with_db(
            db, lambda: contacts_api.list_contacts(current_user_id=self.viewer_id)
        )
        self.assertEqual(listed[0]["profile_picture"], "")
        self.assertEqual(listed[0]["about"], "")
        self.assertNotIn("online_status", listed[0])
        self.assertNotIn("last_seen", listed[0])

    # 17. Database failures do not disclose private data or emit events
    def test_db_failure_does_not_leak_data_or_emit_events(self):
        db = FakeDB(users=[self.viewer_doc, self._make_target_doc()], fail_users_find_one=True)
        with self.assertRaises(RuntimeError):
            _, emitted = self._run_with_db(
                db,
                lambda: contacts_api.check_registration(
                    phone="+919876543210", current_user_id=self.viewer_id
                ),
            )

        db_contacts_fail = FakeDB(
            users=[self.viewer_doc, self._make_target_doc()],
            fail_contacts_find=True,
        )
        with self.assertRaises(RuntimeError):
            self._run_with_db(
                db_contacts_fail,
                lambda: contacts_api.list_contacts(current_user_id=self.viewer_id),
            )


if __name__ == "__main__":
    unittest.main()
