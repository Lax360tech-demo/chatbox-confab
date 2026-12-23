"""Focused isolated security & compatibility tests for F1.4D Batch 2A.

Verifies:
- P0-C2: Production SECRET_KEY fails fast if missing or < 32 chars; dev uses ephemeral secret.
- P0-C3: Production rejects SMS_PROVIDER='mock'; debug_otp suppressed; plaintext OTP never logged; CSPRNG generation.
- P0-H1: OTP expiry, max attempts (bounded atomic increment), conditional atomic verification, single-use consumption.
- P0-C1: register() requires verified/unexpired/unused OTP, checks uniqueness before consuming, prevents concurrent reuse.
- forgot_password() consumes OTP atomically to prevent replay.

Uses in-memory fake MongoDB collections; never touches Atlas.
"""
import asyncio
import copy
import os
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

from app.api import auth as auth_api
from app.core import config as config_mod
from app.schemas.auth import ForgotPasswordRequest, RegisterRequest
from app.services.otp_service import OTPService


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCollection:
    def __init__(self, docs=None, *, fail_insert_one=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_insert_one = fail_insert_one

    def _matches(self, doc, query):
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
                continue
            if k == "$and":
                if not all(self._matches(doc, sub) for sub in v):
                    return False
                continue
            dv = doc.get(k)
            if isinstance(v, dict):
                if "$exists" in v and ((k in doc) != bool(v["$exists"])):
                    return False
                if "$ne" in v and dv == v["$ne"]:
                    return False
                if "$lt" in v and not (isinstance(dv, int) and dv < v["$lt"]):
                    return False
                if "$gt" in v:
                    exp = dv
                    target = v["$gt"]
                    if isinstance(exp, datetime) and exp.tzinfo is None:
                        exp = exp.replace(tzinfo=timezone.utc)
                    if not isinstance(exp, datetime) or not (exp > target):
                        return False
            else:
                if dv != v:
                    return False
        return True

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return copy.deepcopy(doc)
        return None

    async def insert_one(self, doc):
        if self.fail_insert_one:
            raise RuntimeError("Simulated insert failure")
        new_doc = copy.deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self.docs.append(new_doc)
        doc["_id"] = new_doc["_id"]
        return FakeInsertResult(new_doc["_id"])

    async def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$inc" in update:
                    for k, delta in update["$inc"].items():
                        doc[k] = doc.get(k, 0) + delta
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            new_doc = dict(query)
            if "$set" in update:
                new_doc.update(copy.deepcopy(update["$set"]))
            self.docs.append(new_doc)
            return type("Res", (), {"matched_count": 0, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()

    async def update_many(self, query, update):
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()

    async def find_one_and_update(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return copy.deepcopy(doc)
        return None


class FakeDB:
    def __init__(self, users=None, otps=None, *, fail_user_insert=False):
        self.users = FakeCollection(users, fail_insert_one=fail_user_insert)
        self.otps = FakeCollection(otps)
        self.contacts = FakeCollection([])
        self.refresh_tokens = FakeCollection([])


class TestConfigSecretsP0_C2_C3(unittest.TestCase):
    def test_production_rejects_missing_or_short_secret_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                config_mod._resolve_secret_key("production")
        with patch.dict(os.environ, {"SECRET_KEY": "too-short"}, clear=True):
            with self.assertRaises(RuntimeError):
                config_mod._resolve_secret_key("prod")

    def test_production_accepts_strong_secret_key(self):
        strong = "a" * 40
        with patch.dict(os.environ, {"SECRET_KEY": strong}, clear=True):
            self.assertEqual(config_mod._resolve_secret_key("production"), strong)

    def test_dev_uses_ephemeral_secret_never_static_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            s1 = config_mod._resolve_secret_key("development")
            s2 = config_mod._resolve_secret_key("development")
            self.assertGreaterEqual(len(s1), 32)
            self.assertNotEqual(s1, s2)
            self.assertNotIn("confab_super_secret", s1)

    def test_production_rejects_mock_sms_provider(self):
        with patch.dict(os.environ, {"SMS_PROVIDER": "mock"}, clear=True):
            with self.assertRaises(RuntimeError):
                config_mod._resolve_sms_provider("production")
        with patch.dict(os.environ, {"SMS_PROVIDER": "twilio"}, clear=True):
            self.assertEqual(config_mod._resolve_sms_provider("production"), "twilio")


class TestAuthOtpHardening2A(unittest.IsolatedAsyncioTestCase):
    async def test_send_otp_never_logs_plaintext_and_gates_debug_otp(self):
        db = FakeDB()
        with patch("app.services.otp_service.get_database", return_value=db), \
             patch.object(config_mod.settings, "IS_PRODUCTION", False), \
             patch.object(config_mod.settings, "SMS_PROVIDER", "mock"), \
             patch.object(config_mod.settings, "ALLOW_DEBUG_OTP", False), \
             self.assertLogs("lax360.otp", level="INFO") as logs:
            res = await OTPService.send_otp("+919876543210")

        stored_code = db.otps.docs[0]["otp_code"]
        self.assertEqual(len(stored_code), 6)
        self.assertTrue(stored_code.isdigit())
        self.assertIsNone(res["debug_otp"])
        joined_logs = "\n".join(logs.output)
        self.assertNotIn(stored_code, joined_logs)

    async def test_send_otp_rejects_mock_in_production(self):
        with patch.object(config_mod.settings, "IS_PRODUCTION", True), \
             patch.object(config_mod.settings, "SMS_PROVIDER", "mock"):
            with self.assertRaises(RuntimeError):
                await OTPService.send_otp("+919876543210")

    async def test_verify_otp_enforces_expiry_and_max_attempts(self):
        phone = "+919876543210"
        expired = {
            "phone_number": phone,
            "otp_code": "123456",
            "expires_at": datetime.now(timezone.utc) - timedelta(seconds=1),
            "verified": False,
            "used": False,
            "attempts": 0,
        }
        db_exp = FakeDB(otps=[expired])
        with patch("app.services.otp_service.get_database", return_value=db_exp):
            self.assertFalse(await OTPService.verify_otp(phone, "123456"))

        valid = {
            "phone_number": phone,
            "otp_code": "654321",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            "verified": False,
            "used": False,
            "attempts": 0,
        }
        db = FakeDB(otps=[valid])
        with patch("app.services.otp_service.get_database", return_value=db), \
             patch.object(config_mod.settings, "OTP_MAX_ATTEMPTS", 3):
            for _ in range(3):
                self.assertFalse(await OTPService.verify_otp(phone, "000000"))
            self.assertEqual(db.otps.docs[0]["attempts"], 3)
            # Even the correct code is rejected once max attempts exhausted
            self.assertFalse(await OTPService.verify_otp(phone, "654321"))
            self.assertEqual(db.otps.docs[0]["attempts"], 3)

    async def test_concurrent_verify_and_consume_allow_only_one_success(self):
        phone = "+919876543210"
        rec = {
            "phone_number": phone,
            "otp_code": "654321",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            "verified": False,
            "used": False,
            "attempts": 0,
        }
        db = FakeDB(otps=[rec])
        with patch("app.services.otp_service.get_database", return_value=db):
            results = await asyncio.gather(
                OTPService.verify_otp(phone, "654321"),
                OTPService.verify_otp(phone, "654321"),
                OTPService.verify_otp(phone, "654321"),
            )
            self.assertEqual(sum(1 for r in results if r), 1)

            c_results = await asyncio.gather(
                OTPService.consume_verified_otp(phone),
                OTPService.consume_verified_otp(phone),
                OTPService.consume_verified_otp(phone),
            )
            self.assertEqual(sum(1 for r in c_results if r), 1)

    async def test_register_requires_verified_otp_checks_uniqueness_first_and_prevents_replay(self):
        phone = "+919876543210"
        req = RegisterRequest(full_name="Alice Test", username="alice1", phone_number=phone, password="password123")

        # Unverified phone rejected
        db_unver = FakeDB(otps=[])
        with patch.object(auth_api, "get_database", return_value=db_unver), \
             patch("app.services.otp_service.get_database", return_value=db_unver):
            with self.assertRaises(HTTPException) as ctx:
                await auth_api.register(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(len(db_unver.users.docs), 0)

        # Duplicate username fails BEFORE consuming OTP
        verified_otp = {
            "phone_number": phone,
            "otp_code": "654321",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            "verified": True,
            "used": False,
            "attempts": 0,
        }
        db_dup = FakeDB(users=[{"_id": ObjectId(), "username": "alice1", "phone_number": "+919999999999"}], otps=[verified_otp])
        with patch.object(auth_api, "get_database", return_value=db_dup), \
             patch("app.services.otp_service.get_database", return_value=db_dup):
            with self.assertRaises(HTTPException):
                await auth_api.register(req)
        self.assertFalse(db_dup.otps.docs[0]["used"])

        # Valid registration succeeds once; replay fails
        db_ok = FakeDB(otps=[verified_otp])
        with patch.object(auth_api, "get_database", return_value=db_ok), \
             patch("app.services.otp_service.get_database", return_value=db_ok):
            res = await auth_api.register(req)
            self.assertIn("access_token", res)
            self.assertTrue(db_ok.otps.docs[0]["used"])
            req2 = RegisterRequest(full_name="Bob Test", username="bob2", phone_number=phone, password="password123")
            with self.assertRaises(HTTPException):
                await auth_api.register(req2)

    async def test_failed_insert_after_consume_does_not_leave_reusable_otp(self):
        phone = "+919876543210"
        verified_otp = {
            "phone_number": phone,
            "otp_code": "654321",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            "verified": True,
            "used": False,
            "attempts": 0,
        }
        db = FakeDB(otps=[verified_otp], fail_user_insert=True)
        req = RegisterRequest(full_name="Alice Test", username="alice1", phone_number=phone, password="password123")
        with patch.object(auth_api, "get_database", return_value=db), \
             patch("app.services.otp_service.get_database", return_value=db):
            with self.assertRaises(RuntimeError):
                await auth_api.register(req)
        self.assertTrue(db.otps.docs[0]["used"])

    async def test_forgot_password_consumes_otp_and_blocks_replay(self):
        phone = "+919876543210"
        user = {"_id": ObjectId(), "phone_number": phone, "password_hash": "old"}
        otp = {
            "phone_number": phone,
            "otp_code": "654321",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            "verified": False,
            "used": False,
            "attempts": 0,
        }
        db = FakeDB(users=[user], otps=[otp])
        req = ForgotPasswordRequest(phone_number=phone, otp_code="654321", new_password="newpassword123")
        with patch.object(auth_api, "get_database", return_value=db), \
             patch("app.services.otp_service.get_database", return_value=db):
            res = await auth_api.forgot_password(req)
            self.assertTrue(res["success"])
            self.assertTrue(db.otps.docs[0]["used"])
            with self.assertRaises(HTTPException) as ctx:
                await auth_api.forgot_password(req)
            self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
