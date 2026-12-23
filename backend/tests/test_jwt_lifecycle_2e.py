from datetime import datetime, timedelta, timezone
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException
import jwt

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import auth as auth_api
from app.core.config import settings
from app.core.rate_limit import rate_limiter
from app.core import security
from app.schemas.auth import ForgotPasswordRequest, LoginRequest, RefreshTokenRequest
from app.sockets import socket_manager


class _FakeUsersCol:
    def __init__(self, docs):
        self.docs = list(docs)

    def _matches(self, doc, query):
        if "$or" in query:
            if not any(self._matches(doc, sub) for sub in query["$or"]):
                return False
        if "$and" in query:
            if not all(self._matches(doc, sub) for sub in query["$and"]):
                return False
        for k, v in query.items():
            if k in ("$or", "$and"):
                continue
            if isinstance(v, dict) and "$exists" in v:
                if (k in doc) != bool(v["$exists"]):
                    return False
                continue
            if k == "_id":
                if str(doc.get("_id")) != str(v):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    async def find_one(self, query, projection=None):
        for d in self.docs:
            if self._matches(d, query):
                if projection:
                    return {k: d[k] for k in projection if k in d}
                return dict(d)
        return None

    async def update_one(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                for k, inc in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + inc
                return type("Res", (), {"matched_count": 1})()
        return type("Res", (), {"matched_count": 0})()


class _FakeRefreshTokensCol:
    def __init__(self):
        self.docs = []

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
            if isinstance(v, dict) and "$exists" in v:
                if (k in doc) != bool(v["$exists"]):
                    return False
            elif isinstance(v, dict) and "$ne" in v:
                if doc.get(k) == v["$ne"]:
                    return False
            elif k == "_id":
                if str(doc.get("_id")) != str(v):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    async def insert_one(self, doc):
        entry = dict(doc)
        entry.setdefault("_id", ObjectId())
        self.docs.append(entry)
        return type("Res", (), {"inserted_id": entry["_id"]})()

    async def find_one(self, query, projection=None):
        for d in self.docs:
            if self._matches(d, query):
                return dict(d)
        return None

    async def find_one_and_update(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                before = dict(d)
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                return before
        return None

    async def update_many(self, query, update):
        count = 0
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                count += 1
        return type("Res", (), {"matched_count": count})()


class _FakeDB:
    def __init__(self, users):
        self.users = _FakeUsersCol(users)
        self.refresh_tokens = _FakeRefreshTokensCol()


class TestJwtLifecycle2E(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rate_limiter.reset()
        self.user_id = str(ObjectId())
        self.user_doc = {
            "_id": ObjectId(self.user_id),
            "username": "alice",
            "phone_number": "+919876543210",
            "password_hash": security.hash_password("SecretPass123!"),
            "token_version": 0,
        }
        self.db = _FakeDB([self.user_doc])

    def tearDown(self):
        rate_limiter.reset()

    def test_token_lifetimes_and_claims(self):
        # Verify hardened code default in config.py (60m access, 30d refresh) without touching .env
        with patch.object(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", 60), patch.object(
            settings, "REFRESH_TOKEN_EXPIRE_DAYS", 30
        ):
            access = security.create_access_token(self.user_id)
            refresh = security.create_refresh_token(self.user_id)
        a_payload = security.decode_token(access)
        r_payload = security.decode_token(refresh)
        self.assertIsNotNone(a_payload)
        self.assertIsNotNone(r_payload)
        self.assertIn("jti", a_payload)
        self.assertIn("iat", a_payload)
        self.assertEqual(a_payload["type"], "access")
        self.assertEqual(r_payload["type"], "refresh")
        self.assertIn("fid", r_payload)
        access_ttl = a_payload["exp"] - a_payload["iat"]
        refresh_ttl = r_payload["exp"] - r_payload["iat"]
        self.assertEqual(access_ttl, 3600)
        self.assertEqual(refresh_ttl, 30 * 86400)

    async def test_login_stores_hashed_token_and_rotation_with_reuse_detection(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ):
            login_res = await auth_api.login(LoginRequest(identifier="alice", password="SecretPass123!"))
            old_refresh = login_res["refresh_token"]
            self.assertEqual(len(self.db.refresh_tokens.docs), 1)
            stored = self.db.refresh_tokens.docs[0]
            # Plaintext token must NEVER be stored
            self.assertNotEqual(stored["token_hash"], old_refresh)
            self.assertEqual(stored["token_hash"], security.hash_token(old_refresh))
            family_id = stored["family_id"]

            # Valid rotation
            rot_res = await auth_api.refresh_token(RefreshTokenRequest(refresh_token=old_refresh))
            new_refresh = rot_res["refresh_token"]
            self.assertNotEqual(new_refresh, old_refresh)
            self.assertEqual(len(self.db.refresh_tokens.docs), 2)
            self.assertEqual(self.db.refresh_tokens.docs[1]["family_id"], family_id)
            self.assertTrue(self.db.refresh_tokens.docs[0]["revoked"])
            self.assertEqual(self.db.refresh_tokens.docs[0]["revoked_reason"], "rotated")

            # Reusing old rotated refresh token triggers family revocation
            with self.assertRaises(HTTPException) as ctx:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=old_refresh))
            self.assertEqual(ctx.exception.status_code, 401)
            self.assertTrue(self.db.refresh_tokens.docs[1]["revoked"])
            self.assertEqual(self.db.refresh_tokens.docs[1]["revoked_reason"], "reuse_detected")

            # Even the newly rotated token is now rejected
            with self.assertRaises(HTTPException) as ctx2:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=new_refresh))
            self.assertEqual(ctx2.exception.status_code, 401)

    async def test_logout_revokes_access_refresh_and_socketio(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ), patch.object(socket_manager, "get_database", return_value=self.db), patch.object(
            socket_manager.sio, "enter_room", new_callable=AsyncMock
        ):
            login_res = await auth_api.login(LoginRequest(identifier="alice", password="SecretPass123!"))
            access_tok = login_res["access_token"]
            refresh_tok = login_res["refresh_token"]

            # Valid before logout
            uid = await security.get_current_user_id(token=access_tok)
            self.assertEqual(uid, self.user_id)

            # Logout increments token_version and revokes all refresh tokens
            await auth_api.logout(current_user_id=self.user_id)
            self.assertEqual(self.user_doc["token_version"], 1)
            self.assertTrue(self.db.refresh_tokens.docs[0]["revoked"])
            self.assertEqual(self.db.refresh_tokens.docs[0]["revoked_reason"], "logout")

            # Old access token rejected on HTTP
            with self.assertRaises(HTTPException) as ctx:
                await security.get_current_user_id(token=access_tok)
            self.assertEqual(ctx.exception.status_code, 401)

            # Old access token rejected on Socket.IO connect
            connected = await socket_manager.connect("sid-old", {}, {"token": access_tok})
            self.assertFalse(connected)

            # Old refresh token rejected
            with self.assertRaises(HTTPException) as ctx2:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=refresh_tok))
            self.assertEqual(ctx2.exception.status_code, 401)

    async def test_forgot_password_revokes_existing_sessions(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ), patch.object(auth_api.OTPService, "verify_otp", return_value=True), patch.object(
            auth_api.OTPService, "consume_verified_otp", return_value=True
        ):
            login_res = await auth_api.login(LoginRequest(identifier="alice", password="SecretPass123!"))
            old_access = login_res["access_token"]
            old_refresh = login_res["refresh_token"]

            await auth_api.forgot_password(
                ForgotPasswordRequest(
                    phone_number="+919876543210",
                    otp_code="123456",
                    new_password="NewStrongPassword123!",
                )
            )
            self.assertEqual(self.user_doc["token_version"], 1)
            with self.assertRaises(HTTPException):
                await security.get_current_user_id(token=old_access)
            with self.assertRaises(HTTPException):
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=old_refresh))

    async def test_expired_malformed_wrong_type_and_untracked_tokens_rejected(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ):
            expired_access = security.create_access_token(
                self.user_id, expires_delta=timedelta(seconds=-5)
            )
            expired_refresh = security.create_refresh_token(
                self.user_id, expires_delta=timedelta(seconds=-5)
            )
            valid_access = security.create_access_token(self.user_id)
            untracked_refresh = security.create_refresh_token(self.user_id)

            for bad in ("not-a-jwt", expired_access, untracked_refresh):
                with self.assertRaises(HTTPException):
                    await security.get_current_user_id(token=bad)

            for bad_r in ("not-a-jwt", expired_refresh, valid_access, untracked_refresh):
                with self.assertRaises(HTTPException):
                    await auth_api.refresh_token(RefreshTokenRequest(refresh_token=bad_r))

    async def test_legacy_token_without_jti_migrates_once_while_version_zero(self):
        now = datetime.now(timezone.utc)
        legacy_refresh = jwt.encode(
            {"exp": now + timedelta(days=10), "sub": self.user_id, "type": "refresh"},
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        with patch.object(auth_api, "get_database", return_value=self.db):
            res = await auth_api.refresh_token(RefreshTokenRequest(refresh_token=legacy_refresh))
            new_refresh = res["refresh_token"]
            self.assertEqual(len(self.db.refresh_tokens.docs), 2)
            hashes = {d["token_hash"] for d in self.db.refresh_tokens.docs}
            self.assertIn(security.hash_token(legacy_refresh), hashes)
            self.assertIn(security.hash_token(new_refresh), hashes)
            self.assertIn("jti", security.decode_token(new_refresh))

            # Replaying the same legacy token immediately fails even while token_version == 0
            with self.assertRaises(HTTPException) as ctx_replay:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=legacy_refresh))
            self.assertEqual(ctx_replay.exception.status_code, 401)

            # Once token_version increments, legacy token is also rejected
            self.user_doc["token_version"] = 1
            with self.assertRaises(HTTPException) as ctx:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=legacy_refresh))
            self.assertEqual(ctx.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
