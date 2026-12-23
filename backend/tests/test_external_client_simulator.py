"""Lightweight External Client Integration Simulator for Confab API.

Simulates an independent external client integrating with Confab using ONLY
documented public interfaces:
- REST API (`/api/v1/*`) with `X-Confab-API-Key`
- Short-lived realtime token (`POST /api/v1/realtime/tokens`) + Socket.IO auth/revocation
- Media & avatar uploads (`/api/v1/uploads` & `/api/v1/uploads/{category}/{filename}`)
- Outbound webhooks (HMAC-SHA256 signature verification, invalid-sig rejection, retries, dead-letter, idempotency)
- Error handling (`400`, `401`, `403`, `404`, `429`)

Runs strictly against an isolated in-memory MongoDB fake and temporary upload directory.
Never accesses production data, credentials, or `.env`.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core import api_keys, webhook_dispatcher, webhooks
from app.core.rate_limit import rate_limiter
from app.core.config import settings
from app.main import fastapi_app
from app.sockets import socket_manager
from tests.test_client_readiness_integration import _FakeDB


def _client_verify_confab_webhook(secret: str, header: str, raw_body: bytes, tolerance_seconds: int = 300) -> bool:
    """Exact verification helper published in docs/confab_client_integration_guide.md."""
    parts = dict(item.split("=", 1) for item in (header or "").split(",") if "=" in item)
    ts_str, sig = parts.get("t", ""), parts.get("v1", "")
    if not ts_str.isdigit() or not sig:
        return False
    if abs(int(time.time()) - int(ts_str)) > tolerance_seconds:
        return False
    signed = f"{ts_str}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


class TestExternalClientSimulator(unittest.TestCase):
    def setUp(self):
        rate_limiter.reset()
        socket_manager.sid_to_user.clear()
        socket_manager.connected_users.clear()
        self.db = _FakeDB()
        now = datetime.now(timezone.utc)
        self.db.tenants.docs.extend([
            {
                "tenant_id": "client_a", "slug": "client-a", "name": "Client A",
                "status": "active",
                "features": {"private_messaging": True, "group_messaging": True, "meetings": True},
            },
            {
                "tenant_id": "client_b", "slug": "client-b", "name": "Client B",
                "status": "active",
                "features": {"private_messaging": True, "group_messaging": True, "meetings": True},
            },
        ])

        self.full_secret, full_hash, full_prefix = api_keys.generate_api_key("development")
        self.readonly_secret, ro_hash, ro_prefix = api_keys.generate_api_key("development")
        self.revoked_secret, rev_hash, rev_prefix = api_keys.generate_api_key("development")
        self.expired_secret, exp_hash, exp_prefix = api_keys.generate_api_key("development")
        self.tenant_b_secret, tb_hash, tb_prefix = api_keys.generate_api_key("development")
        self.limited_secret, lim_hash, lim_prefix = api_keys.generate_api_key("development")

        all_scopes = sorted(api_keys.VALID_API_SCOPES)
        self.db.api_keys.docs.extend([
            {
                "key_id": "k_a_full", "tenant_id": "client_a", "name": "Full", "environment": "development",
                "key_prefix": full_prefix, "key_hash": full_hash, "scopes": all_scopes,
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
            {
                "key_id": "k_a_ro", "tenant_id": "client_a", "name": "ReadOnly", "environment": "development",
                "key_prefix": ro_prefix, "key_hash": ro_hash, "scopes": ["users:read"],
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
            {
                "key_id": "k_a_rev", "tenant_id": "client_a", "name": "Revoked", "environment": "development",
                "key_prefix": rev_prefix, "key_hash": rev_hash, "scopes": all_scopes,
                "status": "revoked", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
            {
                "key_id": "k_a_exp", "tenant_id": "client_a", "name": "Expired", "environment": "development",
                "key_prefix": exp_prefix, "key_hash": exp_hash, "scopes": all_scopes,
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now - timedelta(minutes=10), "created_at": now - timedelta(days=1),
            },
            {
                "key_id": "k_b_full", "tenant_id": "client_b", "name": "Tenant B", "environment": "development",
                "key_prefix": tb_prefix, "key_hash": tb_hash, "scopes": all_scopes,
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
            {
                "key_id": "k_a_lim", "tenant_id": "client_a", "name": "RateLimited", "environment": "development",
                "key_prefix": lim_prefix, "key_hash": lim_hash, "scopes": ["users:read"],
                "status": "active", "rate_limit_per_minute": 1, "expires_at": now + timedelta(days=30), "created_at": now,
            },
        ])
        self.tmpdir = tempfile.mkdtemp(prefix="confab_ext_sim_")

    def tearDown(self):
        socket_manager.sid_to_user.clear()
        socket_manager.connected_users.clear()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_1_rest_auth_scopes_tenant_isolation_and_error_handling(self):
        client = TestClient(fastapi_app)
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db):
            # Missing / invalid / revoked / expired -> 401
            self.assertEqual(client.get("/api/v1/users").status_code, 401)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": "cfb_test_wrong"}).status_code, 401)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.revoked_secret}).status_code, 401)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.expired_secret}).status_code, 401)

            # Valid read key works for users:read (200), denied for users:write (403)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.readonly_secret}).status_code, 200)
            r_403 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.readonly_secret},
                json={"full_name": "Denied", "username": "denied_u", "phone_number": "+919555555501"},
            )
            self.assertEqual(r_403.status_code, 403)

            # 400 validation error
            r_400 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.full_secret},
                json={"full_name": "Bad Phone", "username": "badphone", "phone_number": "12345abc"},
            )
            self.assertEqual(r_400.status_code, 400)

            # 429 rate limiting on per-key limit=1
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.limited_secret}).status_code, 200)
            r_429 = client.get("/api/v1/users", headers={"X-Confab-API-Key": self.limited_secret})
            self.assertEqual(r_429.status_code, 429)
            self.assertIn("retry-after", {k.lower() for k in r_429.headers})

            # Create user in Tenant A; Tenant B cannot see it (404)
            u_a = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.full_secret},
                json={"full_name": "Alice Sim", "username": "alice_sim", "phone_number": "+919555555502"},
            ).json()["id"]
            self.assertEqual(client.get(f"/api/v1/users/{u_a}", headers={"X-Confab-API-Key": self.tenant_b_secret}).status_code, 404)
            self.assertEqual(client.get("/api/v1/users", headers={"X-Confab-API-Key": self.tenant_b_secret}).json()["count"], 0)

    def test_2_messaging_and_socketio_end_to_end_with_revocation(self):
        client = TestClient(fastapi_app)
        emitted = []
        entered_rooms = []

        async def _fake_emit(event, data, room=None, to=None):
            emitted.append((event, data, room or to))

        async def _fake_enter_room(sid, room):
            entered_rooms.append((sid, room))

        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db), \
             patch("app.sockets.socket_manager.get_database", return_value=self.db), \
             patch("app.core.security.get_database", return_value=self.db), \
             patch("app.api.v1.sio.emit", side_effect=_fake_emit), \
             patch("app.sockets.socket_manager.sio.emit", side_effect=_fake_emit), \
             patch("app.sockets.socket_manager.sio.enter_room", side_effect=_fake_enter_room):
            # Provision 2 users, create conversation
            u1 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.full_secret},
                json={"full_name": "Sender Sim", "username": "sender_sim", "phone_number": "+919666666601"},
            ).json()["id"]
            u2 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.full_secret},
                json={"full_name": "Recv Sim", "username": "recv_sim", "phone_number": "+919666666602"},
            ).json()["id"]

            conv_id = client.post(
                "/api/v1/conversations", headers={"X-Confab-API-Key": self.full_secret},
                json={"participant_ids": [u1, u2]},
            ).json()["id"]

            # Mint short-lived socket tokens via documented endpoint
            tok_res = client.post(
                "/api/v1/realtime/tokens", headers={"X-Confab-API-Key": self.full_secret},
                json={"user_id": u2, "ttl_seconds": 300},
            )
            self.assertEqual(tok_res.status_code, 200)
            u2_socket_token = tok_res.json()["socket_token"]

            # Authorized Socket.IO connect
            async def _run_socket_flow():
                conn_ok = await socket_manager.connect("sid-u2", {}, auth={"token": u2_socket_token})
                self.assertIsNot(conn_ok, False)
                self.assertIn(("sid-u2", f"user:{u2}"), entered_rooms)

                # Unauthorized Socket.IO connect (invalid token)
                conn_bad = await socket_manager.connect("sid-bad", {}, auth={"token": "invalid.jwt.token"})
                self.assertFalse(conn_bad)

                # Send message via REST -> confirm realtime receive_message & conversation_update emitted
                m_res = client.post(
                    f"/api/v1/conversations/{conv_id}/messages",
                    headers={"X-Confab-API-Key": self.full_secret},
                    json={"sender_id": u1, "content": "Live hello!", "message_type": "text"},
                )
                self.assertEqual(m_res.status_code, 201)
                self.assertTrue(any(ev == "receive_message" and rm == f"user:{u2}" for ev, _, rm in emitted))
                self.assertTrue(any(ev == "conversation_update" and rm == f"user:{u2}" for ev, _, rm in emitted))

                # History & read receipt
                hist = client.get(f"/api/v1/conversations/{conv_id}/messages", headers={"X-Confab-API-Key": self.full_secret})
                self.assertEqual(hist.status_code, 200)
                self.assertEqual(hist.json()["count"], 1)

                rr = client.post(
                    f"/api/v1/conversations/{conv_id}/read",
                    headers={"X-Confab-API-Key": self.full_secret},
                    json={"user_id": u2},
                )
                self.assertEqual(rr.status_code, 200)

                # Revoke user's token_version -> old socket_token must now be rejected
                for u in self.db.users.docs:
                    if str(u["_id"]) == u2:
                        u["token_version"] = u.get("token_version", 0) + 1
                conn_revoked = await socket_manager.connect("sid-revoked", {}, auth={"token": u2_socket_token})
                self.assertFalse(conn_revoked)

            asyncio.run(_run_socket_flow())

    def test_3_uploads_and_zero_leftover_files_on_failure(self):
        client = TestClient(fastapi_app)
        valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db), \
             patch.object(settings, "UPLOAD_DIR", self.tmpdir):
            u1 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.full_secret},
                json={"full_name": "Up Sim", "username": "up_sim", "phone_number": "+919777777701"},
            ).json()["id"]

            # Unauthorized upload (401)
            self.assertEqual(
                client.post(
                    "/api/v1/uploads", data={"category": "media", "owner_id": u1},
                    files={"file": ("a.png", valid_png, "image/png")},
                ).status_code,
                401,
            )

            # Invalid file type (spoofed HTML) -> 400 and NO leftover file
            r_bad = client.post(
                "/api/v1/uploads", headers={"X-Confab-API-Key": self.full_secret},
                data={"category": "media", "owner_id": u1},
                files={"file": ("evil.png", b"<html>bad</html>", "image/png")},
            )
            self.assertEqual(r_bad.status_code, 400)
            media_dir = os.path.join(self.tmpdir, "media")
            if os.path.exists(media_dir):
                self.assertEqual(os.listdir(media_dir), [])

            # Oversized avatar (>5MB) -> 413 and NO leftover file
            big_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * (5 * 1024 * 1024 + 1024)
            r_big = client.post(
                "/api/v1/uploads", headers={"X-Confab-API-Key": self.full_secret},
                data={"category": "avatars", "owner_id": u1},
                files={"file": ("big.png", big_png, "image/png")},
            )
            self.assertEqual(r_big.status_code, 413)
            av_dir = os.path.join(self.tmpdir, "avatars")
            if os.path.exists(av_dir):
                self.assertEqual(os.listdir(av_dir), [])

            # Valid media & avatar uploads -> authorized download (200), cross-tenant download (404)
            r_media = client.post(
                "/api/v1/uploads", headers={"X-Confab-API-Key": self.full_secret},
                data={"category": "media", "owner_id": u1},
                files={"file": ("ok.png", valid_png, "image/png")},
            )
            self.assertEqual(r_media.status_code, 201)
            r_av = client.post(
                "/api/v1/uploads", headers={"X-Confab-API-Key": self.full_secret},
                data={"category": "avatars", "owner_id": u1},
                files={"file": ("av.png", valid_png, "image/png")},
            )
            self.assertEqual(r_av.status_code, 201)
            self.assertEqual(client.get(r_media.json()["url"], headers={"X-Confab-API-Key": self.full_secret}).status_code, 200)
            self.assertEqual(client.get(r_media.json()["url"], headers={"X-Confab-API-Key": self.tenant_b_secret}).status_code, 404)

    def test_4_webhooks_local_receiver_hmac_retry_dead_letter_and_idempotency(self):
        async def _run():
            raw_secret, secret_prefix = webhooks.generate_webhook_secret()
            ct = webhooks.encrypt_webhook_secret(raw_secret)
            self.db.webhooks.docs.append({
                "webhook_id": "wh_ext", "tenant_id": "client_a",
                "url": "https://client-receiver.example.com/hook",
                "events": ["message.created"],
                "secret_prefix": secret_prefix,
                "secret_ciphertext": ct,
                "status": "active",
            })

            # Enqueue + duplicate event rejected idempotently
            c1 = await webhook_dispatcher.dispatch_webhook_event(
                self.db, tenant_id="client_a", event_type="message.created", payload={"id": "msg_1"}, event_id="evt_sim_1",
            )
            c_dup = await webhook_dispatcher.dispatch_webhook_event(
                self.db, tenant_id="client_a", event_type="message.created", payload={"id": "msg_1"}, event_id="evt_sim_1",
            )
            self.assertEqual(c1, 1)
            self.assertEqual(c_dup, 0)

            received = []

            async def _receiver_ok(url, content=None, headers=None):
                sig = headers.get("X-Confab-Signature", "")
                self.assertTrue(_client_verify_confab_webhook(raw_secret, sig, content))
                self.assertFalse(_client_verify_confab_webhook("wrong_secret", sig, content))
                received.append((headers.get("X-Confab-Event"), headers.get("X-Confab-Delivery-Id")))
                return SimpleNamespace(status_code=200)

            done = await webhook_dispatcher.process_due_webhook_jobs(self.db, http_post=_receiver_ok)
            self.assertEqual(done, 1)
            self.assertEqual(len(received), 1)
            self.assertEqual(self.db.webhook_jobs.docs[0]["status"], "delivered")

            # Retry -> dead-letter flow on receiver failure
            job_fail = await webhook_dispatcher.enqueue_webhook_job(
                self.db, tenant_id="client_a", webhook_id="wh_ext",
                url="https://client-receiver.example.com/hook",
                event_type="message.created", payload={"id": "msg_2"},
                max_retries=2,
            )

            async def _receiver_500(url, content=None, headers=None):
                return SimpleNamespace(status_code=500)

            r1 = await webhook_dispatcher.process_webhook_job(self.db, job_fail, signing_secret=raw_secret, http_post=_receiver_500)
            self.assertEqual(r1["status"], "retrying")
            r2 = await webhook_dispatcher.process_webhook_job(
                self.db, self.db.webhook_jobs.docs[1], signing_secret=raw_secret, http_post=_receiver_500,
            )
            self.assertEqual(r2["status"], "dead_letter")
            self.assertGreaterEqual(len(self.db.webhook_deliveries.docs), 3)

        asyncio.run(_run())
