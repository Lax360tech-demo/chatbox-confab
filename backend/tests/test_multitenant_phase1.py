import copy
from datetime import datetime, timezone
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import auth as auth_api
from app.api import contacts as contacts_api
from app.api import tenants as tenants_api
from app.api import uploads as uploads_api
from app.api import users as users_api
from app.core import authz, security, tenant as tenant_mod
from app.core.rate_limit import rate_limiter
from app.core.tenant import (
    DEFAULT_TENANT_ID,
    TenantContext,
    build_default_tenant_doc,
    ensure_default_tenant,
    is_token_tenant_valid,
    require_active_tenant,
    resolve_tenant_for_auth,
    tenant_matches,
    tenant_query,
)
from app.schemas.auth import LoginRequest, RefreshTokenRequest
from app.schemas.tenant import (
    TenantBootstrapAdminRequest,
    TenantCreateRequest,
    TenantStatusUpdateRequest,
    TenantUpdateRequest,
)
from app.services.tenant_migration import migrate_legacy_to_default_tenant
from app.sockets import socket_manager


class _Col:
    def __init__(self, docs=None):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]

    def _match_clause(self, doc, key, val):
        if key == "$or":
            return any(self._matches(doc, s) for s in val)
        if key == "$and":
            return all(self._matches(doc, s) for s in val)
        if isinstance(val, dict):
            dval = doc.get(key)
            if "$exists" in val:
                return (key in doc) == bool(val["$exists"])
            if "$ne" in val:
                return dval != val["$ne"]
            if "$in" in val:
                if isinstance(dval, list):
                    return any(x in val["$in"] for x in dval)
                return dval in val["$in"]
            if "$all" in val:
                return isinstance(dval, list) and all(x in dval for x in val["$all"])
            return True
        if hasattr(val, "search"):
            return doc.get(key) is not None and bool(val.search(str(doc.get(key))))
        if key == "_id":
            return str(doc.get("_id")) == str(val)
        dval = doc.get(key)
        if isinstance(dval, list) and not isinstance(val, list):
            return val in dval
        return dval == val

    def _matches(self, doc, query):
        return all(self._match_clause(doc, k, v) for k, v in (query or {}).items())

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        has_inc = any(v for k, v in projection.items() if k != "_id")
        if has_inc:
            out = {}
            if projection.get("_id", 1):
                out["_id"] = copy.deepcopy(doc.get("_id"))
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
        for d in self.docs:
            if self._matches(d, query):
                return self._project(d, projection)
        return None

    def find(self, query=None, projection=None):
        items = [self._project(d, projection) for d in self.docs if self._matches(d, query or {})]

        class _Cursor:
            def __init__(self, rows):
                self._rows = rows

            def sort(self, field, direction=1):
                return self

            def limit(self, n):
                self._rows = self._rows[:n]
                return self

            async def to_list(self, length=1000):
                return self._rows[:length]

        return _Cursor(items)

    async def insert_one(self, doc):
        entry = copy.deepcopy(doc)
        entry.setdefault("_id", ObjectId())
        self.docs.append(entry)
        return type("Res", (), {"inserted_id": entry["_id"]})()

    async def update_one(self, query, update, upsert=False):
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                for k, inc in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + inc
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()

    async def update_many(self, query, update):
        count = 0
        for d in self.docs:
            if self._matches(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                count += 1
        return type("Res", (), {"matched_count": count, "modified_count": count})()

    async def find_one_and_update(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                before = copy.deepcopy(d)
                for k, v in update.get("$set", {}).items():
                    d[k] = copy.deepcopy(v)
                return before
        return None


class _MultiTenantDB:
    def __init__(self):
        self.tenants = _Col([build_default_tenant_doc()])
        self.users = _Col()
        self.contacts = _Col()
        self.conversations = _Col()
        self.messages = _Col()
        self.groups = _Col()
        self.polls = _Col()
        self.meetings = _Col()
        self.meeting_messages = _Col()
        self.notifications = _Col()
        self.categories = _Col()
        self.chat_settings = _Col()
        self.otps = _Col()
        self.refresh_tokens = _Col()
        self.uploads = _Col()


class TestMultiTenantPhase1(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rate_limiter.reset()
        self.db = _MultiTenantDB()
        self.lax_user_id = str(ObjectId())
        self.acme_user_id = str(ObjectId())
        self.acme_admin_id = str(ObjectId())
        self.platform_admin_id = str(ObjectId())
        self.pw_hash = security.hash_password("Pass12345!")

        # Legacy LAX360 user without tenant_id field (simulates pre-migration user)
        self.db.users.docs.extend([
            {
                "_id": ObjectId(self.lax_user_id),
                "username": "alice",
                "full_name": "Alice Lax",
                "phone_number": "+919876543210",
                "password_hash": self.pw_hash,
                "token_version": 0,
            },
            {
                "_id": ObjectId(self.acme_user_id),
                "tenant_id": "acme-corp",
                "role": "member",
                "username": "alice",
                "full_name": "Alice Acme",
                "phone_number": "+919876543210",
                "password_hash": self.pw_hash,
                "token_version": 0,
            },
            {
                "_id": ObjectId(self.acme_admin_id),
                "tenant_id": "acme-corp",
                "role": "tenant_admin",
                "username": "admin_acme",
                "full_name": "Acme Admin",
                "phone_number": "+919876543211",
                "password_hash": self.pw_hash,
                "token_version": 0,
            },
            {
                "_id": ObjectId(self.platform_admin_id),
                "tenant_id": DEFAULT_TENANT_ID,
                "role": "platform_admin",
                "username": "superadmin",
                "full_name": "Platform Admin",
                "phone_number": "+919876543299",
                "password_hash": self.pw_hash,
                "token_version": 0,
            },
        ])
        self.db.tenants.docs.append({
            "tenant_id": "acme-corp",
            "slug": "acme-corp",
            "display_name": "Acme Corp",
            "status": "active",
            "is_default": False,
            "branding": {"app_name": "Acme Chat", "primary_color": "#112233"},
            "features": {"messaging": True, "meetings": True},
            "settings": {"storage_limit_mb": 2048, "default_theme": "bw"},
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        })
        self.platform_ctx = TenantContext(
            tenant_id=DEFAULT_TENANT_ID,
            slug=DEFAULT_TENANT_ID,
            display_name="LAX360",
            status="active",
            user_id=self.platform_admin_id,
            role="platform_admin",
            is_default=True,
        )
        self.acme_admin_ctx = TenantContext(
            tenant_id="acme-corp",
            slug="acme-corp",
            display_name="Acme Corp",
            status="active",
            user_id=self.acme_admin_id,
            role="tenant_admin",
            is_default=False,
        )
        self.acme_member_ctx = TenantContext(
            tenant_id="acme-corp",
            slug="acme-corp",
            display_name="Acme Corp",
            status="active",
            user_id=self.acme_user_id,
            role="member",
            is_default=False,
        )

    def tearDown(self):
        socket_manager.sid_to_user.clear()
        socket_manager.sid_to_tenant.clear()
        socket_manager.connected_users.clear()
        socket_manager.meeting_rooms.clear()
        rate_limiter.reset()

    async def test_tenant_creation_uniqueness_and_admin_boundaries(self):
        with patch.object(tenants_api, "get_database", return_value=self.db):
            # Platform admin creates new tenant
            created = await tenants_api.create_tenant(
                TenantCreateRequest(slug="beta-inc", display_name="Beta Inc"),
                ctx=self.platform_ctx,
            )
            self.assertEqual(created["tenant_id"], "beta-inc")
            self.assertEqual(created["status"], "active")

            # Duplicate rejected with 409
            with self.assertRaises(HTTPException) as ctx_dup:
                await tenants_api.create_tenant(
                    TenantCreateRequest(slug="beta-inc", display_name="Beta Dup"),
                    ctx=self.platform_ctx,
                )
            self.assertEqual(ctx_dup.exception.status_code, 409)

            # Tenant admin CANNOT create tenants, list all tenants, suspend tenants, or read/update another tenant
            with self.assertRaises(HTTPException) as ctx_c:
                await tenants_api.create_tenant(
                    TenantCreateRequest(slug="gamma-inc", display_name="Gamma"),
                    ctx=self.acme_admin_ctx,
                )
            self.assertEqual(ctx_c.exception.status_code, 403)

            with self.assertRaises(HTTPException):
                await tenants_api.list_tenants(ctx=self.acme_admin_ctx)

            with self.assertRaises(HTTPException):
                await tenants_api.get_tenant("beta-inc", ctx=self.acme_admin_ctx)

            with self.assertRaises(HTTPException):
                await tenants_api.update_tenant(
                    "beta-inc",
                    TenantUpdateRequest(display_name="Hacked"),
                    ctx=self.acme_admin_ctx,
                )

            with self.assertRaises(HTTPException):
                await tenants_api.update_tenant_status(
                    "beta-inc",
                    TenantStatusUpdateRequest(status="suspended"),
                    ctx=self.acme_admin_ctx,
                )

            # Tenant admin CAN read & update OWN tenant without affecting default lax360
            updated = await tenants_api.update_tenant(
                "acme-corp",
                TenantUpdateRequest(display_name="Acme Global"),
                ctx=self.acme_admin_ctx,
            )
            self.assertEqual(updated["display_name"], "Acme Global")
            lax = await tenants_api.get_tenant(DEFAULT_TENANT_ID, ctx=self.platform_ctx)
            self.assertEqual(lax["display_name"], "LAX360")

            # Ordinary member cannot update own tenant
            with self.assertRaises(HTTPException):
                await tenants_api.update_tenant(
                    "acme-corp",
                    TenantUpdateRequest(display_name="No"),
                    ctx=self.acme_member_ctx,
                )

    async def test_bootstrap_platform_admin_disabled_without_env_secret(self):
        with patch.object(tenants_api, "get_database", return_value=self.db), patch.object(
            tenants_api.settings, "PLATFORM_ADMIN_BOOTSTRAP_TOKEN", ""
        ):
            with self.assertRaises(HTTPException) as ctx:
                await tenants_api.bootstrap_platform_admin(
                    TenantBootstrapAdminRequest(
                        bootstrap_token="a" * 24,
                        user_id=self.acme_user_id,
                    )
                )
            self.assertEqual(ctx.exception.status_code, 403)

    async def test_suspended_and_missing_tenant_rejected_across_auth_and_socket(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ), patch.object(socket_manager, "get_database", return_value=self.db), patch.object(
            socket_manager.sio, "enter_room", new_callable=AsyncMock
        ):
            # Login works while acme-corp is active
            res = await auth_api.login(
                LoginRequest(identifier="alice", password="Pass12345!", tenant_slug="acme-corp")
            )
            acme_access = res["access_token"]
            acme_refresh = res["refresh_token"]
            self.assertEqual(security.decode_token(acme_access)["tid"], "acme-corp")
            self.assertEqual(self.db.refresh_tokens.docs[0]["tenant_id"], "acme-corp")

            # Suspend acme-corp
            await self.db.tenants.update_one(
                {"tenant_id": "acme-corp"},
                {"$set": {"status": "suspended"}},
            )

            # HTTP auth, refresh, login, and Socket.IO connect all fail closed
            with self.assertRaises(HTTPException) as ctx_http:
                await security.get_current_user_id(token=acme_access)
            self.assertEqual(ctx_http.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_ref:
                await auth_api.refresh_token(RefreshTokenRequest(refresh_token=acme_refresh))
            self.assertEqual(ctx_ref.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_login:
                await auth_api.login(
                    LoginRequest(identifier="alice", password="Pass12345!", tenant_slug="acme-corp")
                )
            self.assertEqual(ctx_login.exception.status_code, 403)

            connected = await socket_manager.connect("sid-acme", {}, {"token": acme_access})
            self.assertFalse(connected)

            # Missing tenant rejected
            with self.assertRaises(HTTPException):
                await resolve_tenant_for_auth(self.db, "does-not-exist")

    async def test_legacy_lax360_user_and_cross_tenant_token_mismatch_rejected(self):
        with patch.object(auth_api, "get_database", return_value=self.db), patch.object(
            security, "get_database", return_value=self.db
        ):
            # Legacy user without tenant_id logs into default lax360 seamlessly
            lax_res = await auth_api.login(LoginRequest(identifier="alice", password="Pass12345!"))
            self.assertEqual(lax_res["user"]["id"], self.lax_user_id)
            self.assertEqual(security.decode_token(lax_res["access_token"])["tid"], DEFAULT_TENANT_ID)

            # Forged cross-tenant token claiming lax360 for an acme-corp user is rejected
            forged = security.create_access_token(self.acme_user_id, tenant_id=DEFAULT_TENANT_ID)
            with self.assertRaises(HTTPException) as ctx:
                await security.get_current_user_id(token=forged)
            self.assertEqual(ctx.exception.status_code, 401)

    async def test_cross_tenant_user_search_and_check_registration_isolated(self):
        with patch.object(users_api, "get_database", return_value=self.db), patch.object(
            contacts_api, "get_database", return_value=self.db
        ):
            # acme_admin searching "alice" sees ONLY Alice Acme, NOT Alice Lax
            results = await users_api.search_users(q="alice", current_user_id=self.acme_admin_id)
            self.assertEqual([r["id"] for r in results], [self.acme_user_id])

            # check_registration for lax user checks only lax360 tenant
            reg = await contacts_api.check_registration(
                phone="+919876543210",
                current_user_id=self.lax_user_id,
            )
            self.assertTrue(reg["is_registered"])
            self.assertEqual(reg["user"]["id"], self.lax_user_id)

    async def test_cross_tenant_conversation_socket_and_webrtc_isolated(self):
        lax_conv_id = str(ObjectId())
        self.db.conversations.docs.append({
            "_id": ObjectId(lax_conv_id),
            "tenant_id": DEFAULT_TENANT_ID,
            "participants": [self.lax_user_id, self.acme_user_id],  # even if mislinked, tenant_id blocks!
        })

        # HTTP conversation guard returns 404 on cross-tenant
        with self.assertRaises(HTTPException) as ctx:
            await authz.require_conversation_member(
                self.db,
                lax_conv_id,
                self.acme_user_id,
                tenant_id="acme-corp",
            )
        self.assertEqual(ctx.exception.status_code, 404)

        # Socket.IO conversation join blocked across tenants
        socket_manager.sid_to_user["sid-acme"] = self.acme_user_id
        socket_manager.sid_to_tenant["sid-acme"] = "acme-corp"
        with patch.object(socket_manager, "get_database", return_value=self.db), patch.object(
            socket_manager.sio, "enter_room", new_callable=AsyncMock
        ) as enter_mock, patch.object(
            socket_manager.sio, "emit", new_callable=AsyncMock
        ) as emit_mock:
            await socket_manager.join_conversation("sid-acme", {"conversation_id": lax_conv_id})
            enter_mock.assert_not_awaited()

            # WebRTC meeting_join and meeting_signal blocked across tenants
            self.db.meetings.docs.append({
                "_id": ObjectId(),
                "code": "lax-room",
                "tenant_id": DEFAULT_TENANT_ID,
                "host_id": self.lax_user_id,
                "status": "live",
                "allow_link_join": True,
            })
            await socket_manager.meeting_join("sid-acme", {"code": "lax-room"})
            enter_mock.assert_not_awaited()
            self.assertNotIn("lax-room", socket_manager.meeting_rooms)

            # Even if both SIDs appear in meeting_rooms, mismatched sid_to_tenant blocks signaling
            socket_manager.sid_to_user["sid-lax"] = self.lax_user_id
            socket_manager.sid_to_tenant["sid-lax"] = DEFAULT_TENANT_ID
            socket_manager.meeting_rooms["lax-room"] = {
                "sid-lax": {"sid": "sid-lax", "user_id": self.lax_user_id},
                "sid-acme": {"sid": "sid-acme", "user_id": self.acme_user_id},
            }
            emit_mock.reset_mock()
            await socket_manager.meeting_signal(
                "sid-acme",
                {"code": "lax-room", "target_sid": "sid-lax", "signal": {"type": "offer"}},
            )
            emit_mock.assert_not_awaited()

    async def test_cross_tenant_upload_download_blocked(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            avatars_dir = os.path.join(tmpdir, "avatars")
            os.makedirs(avatars_dir, exist_ok=True)
            fname = "avatar_secret.png"
            with open(os.path.join(avatars_dir, fname), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

            self.db.uploads.docs.append({
                "_id": ObjectId(),
                "tenant_id": DEFAULT_TENANT_ID,
                "owner_id": self.lax_user_id,
                "category": "avatars",
                "filename": fname,
                "mime_type": "image/png",
            })

            with patch.object(uploads_api, "get_database", return_value=self.db), patch.object(
                uploads_api.settings, "UPLOAD_DIR", tmpdir
            ):
                # Same tenant succeeds
                resp = await uploads_api.download_tenant_upload("avatars", fname, current_user_id=self.lax_user_id)
                self.assertEqual(resp.media_type, "image/png")

                # Different tenant receives 404
                with self.assertRaises(HTTPException) as ctx:
                    await uploads_api.download_tenant_upload("avatars", fname, current_user_id=self.acme_user_id)
                self.assertEqual(ctx.exception.status_code, 404)

    async def test_migration_dry_run_ambiguous_detection_and_idempotency(self):
        # Insert a legacy message under an acme-corp conversation (ambiguous!)
        acme_conv_id = ObjectId()
        self.db.conversations.docs.append({
            "_id": acme_conv_id,
            "tenant_id": "acme-corp",
            "participants": [self.acme_user_id],
        })
        self.db.messages.docs.append({
            "_id": ObjectId(),
            "conversation_id": str(acme_conv_id),
            "text": "ambiguous legacy msg",
        })
        # Insert an unambiguous legacy conversation (no tenant_id)
        lax_conv_id = ObjectId()
        self.db.conversations.docs.append({
            "_id": lax_conv_id,
            "participants": [self.lax_user_id],
        })

        # Dry run must NOT mutate anything
        dry = await migrate_legacy_to_default_tenant(self.db, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["total_migrated"], 0)
        self.assertEqual(dry["total_skipped_ambiguous"], 1)
        self.assertEqual(dry["collections"]["users"]["candidates"], 1)
        self.assertNotIn("tenant_id", self.db.users.docs[0])

        # Apply migrates unambiguous records and SKIPS ambiguous message
        applied = await migrate_legacy_to_default_tenant(self.db, dry_run=False)
        self.assertEqual(self.db.users.docs[0]["tenant_id"], DEFAULT_TENANT_ID)
        self.assertEqual(self.db.conversations.docs[-1]["tenant_id"], DEFAULT_TENANT_ID)
        self.assertNotIn("tenant_id", self.db.messages.docs[0])
        self.assertEqual(applied["total_skipped_ambiguous"], 1)

        # Second run is idempotent (only the 1 skipped ambiguous doc remains)
        second = await migrate_legacy_to_default_tenant(self.db, dry_run=False)
        self.assertEqual(second["total_migrated"], 0)
        self.assertEqual(second["total_skipped_ambiguous"], 1)


if __name__ == "__main__":
    unittest.main()
