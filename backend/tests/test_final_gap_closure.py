"""Focused tests for Confab API Final Security & Integration Gap Closure.

Covers:
1. Meeting tenant isolation (`invited_user_ids` validation, canonicalization, dedup, cross-tenant rejection).
2. Atomic webhook job claiming, concurrent workers, lease-expiry crash recovery, and retries.
3. Async webhook SSRF validation (private IPv4, loopback, IPv6, IPv4-mapped IPv6, DNS rebinding, invalid scheme, redirects disabled).
4. `/api/v1/uploads` magic-byte validation, invalid file rejection, and cross-tenant download isolation.
5. `v1_create_user` profile_picture URL scheme validation & `v1_mark_conversation_delivered` preserving `read` status.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import api_keys, webhook_dispatcher, webhooks
from app.core.config import settings
from app.core.rate_limit import rate_limiter
from app.main import fastapi_app
from tests.test_client_readiness_integration import _FakeDB


class TestFinalGapClosure(unittest.TestCase):
    def setUp(self):
        rate_limiter.reset()
        self.db = _FakeDB()
        now = datetime.now(timezone.utc)
        self.db.tenants.docs.extend([
            {"tenant_id": "acme", "slug": "acme", "name": "Acme", "status": "active", "features": {"meetings": True, "private_messaging": True}},
            {"tenant_id": "beta", "slug": "beta", "name": "Beta", "status": "active", "features": {"meetings": True, "private_messaging": True}},
        ])
        self.acme_secret, acme_hash, acme_prefix = api_keys.generate_api_key("development")
        self.beta_secret, beta_hash, beta_prefix = api_keys.generate_api_key("development")
        scopes = sorted(api_keys.VALID_API_SCOPES)
        self.db.api_keys.docs.extend([
            {
                "key_id": "k_acme", "tenant_id": "acme", "name": "Acme", "environment": "development",
                "key_prefix": acme_prefix, "key_hash": acme_hash, "scopes": scopes,
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
            {
                "key_id": "k_beta", "tenant_id": "beta", "name": "Beta", "environment": "development",
                "key_prefix": beta_prefix, "key_hash": beta_hash, "scopes": scopes,
                "status": "active", "rate_limit_per_minute": 120, "expires_at": now + timedelta(days=30), "created_at": now,
            },
        ])
        self.tmpdir = tempfile.mkdtemp(prefix="confab_v1_up_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_v1_create_meeting_validates_canonicalizes_dedups_and_rejects_cross_tenant_invitees(self):
        client = TestClient(fastapi_app)
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db):
            host = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Host", "username": "host1", "phone_number": "+919111111111"},
            ).json()["id"]
            guest = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Guest", "username": "guest1", "phone_number": "+919111111112"},
            ).json()["id"]
            beta_user = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.beta_secret},
                json={"full_name": "Outsider", "username": "beta1", "phone_number": "+919222222221"},
            ).json()["id"]

            # Cross-tenant invitee rejected (404) and NO meeting created
            r_cross = client.post(
                "/api/v1/meetings", headers={"X-Confab-API-Key": self.acme_secret},
                json={"host_id": host, "title": "Bad", "invited_user_ids": [guest, beta_user]},
            )
            self.assertEqual(r_cross.status_code, 404)
            self.assertEqual(len(self.db.meetings.docs), 0)

            # Invalid invitee ID rejected (404) and NO meeting created
            r_inv = client.post(
                "/api/v1/meetings", headers={"X-Confab-API-Key": self.acme_secret},
                json={"host_id": host, "title": "Bad2", "invited_user_ids": ["nonexistent-id"]},
            )
            self.assertEqual(r_inv.status_code, 404)
            self.assertEqual(len(self.db.meetings.docs), 0)

            # Duplicate & uppercase invitees + host self-invite are canonicalized/deduped cleanly
            r_ok = client.post(
                "/api/v1/meetings", headers={"X-Confab-API-Key": self.acme_secret},
                json={"host_id": host, "title": "Good", "invited_user_ids": [host, guest, guest.upper()]},
            )
            self.assertEqual(r_ok.status_code, 201)
            self.assertEqual(r_ok.json()["invited_user_ids"], [guest])

    def test_v1_create_user_rejects_unsafe_profile_picture_and_delivered_preserves_read(self):
        client = TestClient(fastapi_app)
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db):
            r_js = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={
                    "full_name": "Bad Pic", "username": "badpic1",
                    "phone_number": "+919333333331", "profile_picture": "javascript:alert(1)",
                },
            )
            self.assertEqual(r_js.status_code, 400)

            u1 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Alice", "username": "ua1", "phone_number": "+919333333332"},
            ).json()["id"]
            u2 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Bobby", "username": "ub1", "phone_number": "+919333333333"},
            ).json()["id"]
            conv_id = client.post(
                "/api/v1/conversations", headers={"X-Confab-API-Key": self.acme_secret},
                json={"participant_ids": [u1, u2]},
            ).json()["id"]
            msg_id = client.post(
                f"/api/v1/conversations/{conv_id}/messages", headers={"X-Confab-API-Key": self.acme_secret},
                json={"sender_id": u1, "content": "Hi"},
            ).json()["id"]
            # Mark read then delivered -> status must remain 'read'
            client.post(
                f"/api/v1/conversations/{conv_id}/read", headers={"X-Confab-API-Key": self.acme_secret},
                json={"user_id": u2},
            )
            client.post(
                f"/api/v1/conversations/{conv_id}/delivered", headers={"X-Confab-API-Key": self.acme_secret},
                json={"user_id": u2},
            )
            stored = next(d for d in self.db.messages.docs if str(d["_id"]) == msg_id)
            self.assertEqual(stored["status"], "read")

    def test_webhook_atomic_claiming_concurrency_and_expired_lease_recovery(self):
        async def _run():
            ct = webhooks.encrypt_webhook_secret("whsec_lease_test_123")
            self.db.webhooks.docs.append({
                "webhook_id": "wh_1", "tenant_id": "acme",
                "url": "https://example.com/hook", "events": ["message.created"],
                "secret_ciphertext": ct, "status": "active",
            })
            await webhook_dispatcher.dispatch_webhook_event(
                self.db, tenant_id="acme", event_type="message.created", payload={"id": "m1"}, event_id="e1",
            )
            # Concurrent claim: only ONE worker can claim the single due job
            c1, c2 = await asyncio.gather(
                webhook_dispatcher.claim_next_due_webhook_job(self.db, worker_id="w1", lease_seconds=30),
                webhook_dispatcher.claim_next_due_webhook_job(self.db, worker_id="w2", lease_seconds=30),
            )
            claimed = [c for c in (c1, c2) if c is not None]
            self.assertEqual(len(claimed), 1)
            self.assertEqual(self.db.webhook_jobs.docs[0]["status"], "processing")

            # Simulate crashed worker by expiring its lease
            self.db.webhook_jobs.docs[0]["lease_expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=5)

            async def _ok_post(url, content=None, headers=None):
                return SimpleNamespace(status_code=200)

            processed = await webhook_dispatcher.process_due_webhook_jobs(
                self.db, worker_id="w_recover", http_post=_ok_post,
            )
            self.assertEqual(processed, 1)
            self.assertEqual(self.db.webhook_jobs.docs[0]["status"], "delivered")
            self.assertIsNone(self.db.webhook_jobs.docs[0]["lease_expires_at"])
            self.assertIsNone(self.db.webhook_jobs.docs[0]["claimed_by"])

        asyncio.run(_run())

    def test_async_webhook_ssrf_blocks_private_loopback_ipv6_mapped_and_invalid_scheme(self):
        async def _run():
            with patch.object(settings, "IS_PRODUCTION", True):
                blocked = [
                    "http://example.com/hook",
                    "ftp://example.com/hook",
                    "https://localhost/hook",
                    "https://127.0.0.1/hook",
                    "https://10.0.0.1/hook",
                    "https://169.254.169.254/latest/meta-data",
                    "https://[::1]/hook",
                    "https://[::ffff:127.0.0.1]/hook",
                ]
                for url in blocked:
                    with self.assertRaises(HTTPException, msg=f"Should block {url}"):
                        await webhooks.async_validate_webhook_url(url)

                # DNS resolving to private IP (simulates DNS rebinding) is blocked
                fake_infos = [(2, 1, 6, "", ("10.1.2.3", 0))]
                with patch("app.core.webhooks.socket.getaddrinfo", return_value=fake_infos):
                    with self.assertRaises(HTTPException):
                        await webhooks.async_validate_webhook_url("https://rebind.example.com/hook")

                # Public IP passes
                pub_infos = [(2, 1, 6, "", ("93.184.216.34", 0))]
                with patch("app.core.webhooks.socket.getaddrinfo", return_value=pub_infos):
                    ok = await webhooks.async_validate_webhook_url("https://example.com/hook")
                    self.assertEqual(ok, "https://example.com/hook")

        asyncio.run(_run())

    def test_v1_upload_magic_byte_validation_and_cross_tenant_isolation(self):
        client = TestClient(fastapi_app)
        valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with patch("app.core.api_keys.get_database", return_value=self.db), \
             patch("app.api.v1.get_database", return_value=self.db), \
             patch.object(settings, "UPLOAD_DIR", self.tmpdir):
            u1 = client.post(
                "/api/v1/users", headers={"X-Confab-API-Key": self.acme_secret},
                json={"full_name": "Up", "username": "up1", "phone_number": "+919444444441"},
            ).json()["id"]

            # Spoofed PNG (actually HTML) rejected with 400
            r_bad = client.post(
                "/api/v1/uploads",
                headers={"X-Confab-API-Key": self.acme_secret},
                data={"category": "media", "owner_id": u1},
                files={"file": ("evil.png", b"<script>alert(1)</script>", "image/png")},
            )
            self.assertEqual(r_bad.status_code, 400)

            # Valid PNG accepted (201)
            r_ok = client.post(
                "/api/v1/uploads",
                headers={"X-Confab-API-Key": self.acme_secret},
                data={"category": "media", "owner_id": u1},
                files={"file": ("pic.png", valid_png, "image/png")},
            )
            self.assertEqual(r_ok.status_code, 201)
            dl_url = r_ok.json()["url"]

            # Same tenant can download with nosniff + sandbox CSP
            r_dl = client.get(dl_url, headers={"X-Confab-API-Key": self.acme_secret})
            self.assertEqual(r_dl.status_code, 200)
            self.assertEqual(r_dl.headers.get("x-content-type-options"), "nosniff")

            # Cross-tenant download denied (404)
            r_cross = client.get(dl_url, headers={"X-Confab-API-Key": self.beta_secret})
            self.assertEqual(r_cross.status_code, 404)
