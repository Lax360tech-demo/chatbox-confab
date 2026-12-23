import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import auth as auth_api
from app.api import contacts as contacts_api
from app.api import users as users_api
from app.core import rate_limit as rl
from app.schemas.auth import SendOtpRequest


def _make_request(host: str = "203.0.113.10", headers: dict | None = None):
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers=headers or {},
    )


class TestRateLimiting2D(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rl.rate_limiter.reset()

    def tearDown(self):
        rl.rate_limiter.reset()

    def test_sliding_window_allows_exceeds_and_resets(self):
        now = [100.0]
        limiter = rl.SlidingWindowRateLimiter(clock=lambda: now[0], max_keys=100)

        self.assertEqual(limiter.check("login:ip:1.2.3.4", limit=2, window_seconds=60), (True, 0))
        now[0] = 110.0
        self.assertEqual(limiter.check("login:ip:1.2.3.4", limit=2, window_seconds=60), (True, 0))
        allowed, retry_after = limiter.check("login:ip:1.2.3.4", limit=2, window_seconds=60)
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 1)

        # After first entry expires at 160.0, one new request is allowed
        now[0] = 161.0
        self.assertEqual(limiter.check("login:ip:1.2.3.4", limit=2, window_seconds=60), (True, 0))

    def test_identifier_normalization_collapses_variants(self):
        self.assertEqual(rl.normalize_rate_limit_identifier(" +91 98765-43210 "), "phone:+919876543210")
        self.assertEqual(rl.normalize_rate_limit_identifier("919876543210"), "phone:+919876543210")
        self.assertEqual(rl.normalize_rate_limit_identifier("  Alice  "), "id:alice")
        self.assertEqual(rl.normalize_rate_limit_identifier("alice"), "id:alice")
        self.assertEqual(rl.normalize_rate_limit_identifier(None), "id:unknown")

    def test_client_ip_ignores_spoofed_forwarded_headers_by_default(self):
        req = _make_request(
            host="198.51.100.7",
            headers={"x-forwarded-for": "1.1.1.1, 2.2.2.2"},
        )
        with patch.object(rl.settings, "TRUSTED_PROXY_HEADERS", False):
            self.assertEqual(rl.get_client_ip(req), "198.51.100.7")
        with patch.object(rl.settings, "TRUSTED_PROXY_HEADERS", True):
            self.assertEqual(rl.get_client_ip(req), "1.1.1.1")

    def test_limiter_fails_safely_on_internal_error(self):
        def _broken_clock():
            raise RuntimeError("clock failure")

        fail_open = rl.SlidingWindowRateLimiter(clock=_broken_clock, fail_closed=False)
        self.assertEqual(fail_open.check("k", limit=5, window_seconds=60), (True, 0))

        fail_closed = rl.SlidingWindowRateLimiter(clock=_broken_clock, fail_closed=True)
        self.assertEqual(fail_closed.check("k", limit=5, window_seconds=60), (False, 60))

    async def test_send_otp_rate_limited_per_phone_even_with_spoofed_xff(self):
        sent_phones = []

        async def _fake_send(phone: str, **_kwargs):
            sent_phones.append(phone)
            return {"success": True, "message": "ok", "expires_in_seconds": 600, "debug_otp": None}

        with patch.object(auth_api, "get_database", return_value=SimpleNamespace()), patch.object(
            auth_api.OTPService, "send_otp", side_effect=_fake_send
        ):
            for i in range(3):
                req = _make_request(
                    host=f"203.0.113.{i + 1}",
                    headers={"x-forwarded-for": f"10.0.0.{i + 1}"},
                )
                variant = "+919876543210" if i % 2 == 0 else "919876543210"
                await auth_api.send_otp(SendOtpRequest(phone_number=variant), request=req)

            with self.assertRaises(HTTPException) as ctx:
                await auth_api.send_otp(
                    SendOtpRequest(phone_number="+919876543210"),
                    request=_make_request(host="203.0.113.99", headers={"x-forwarded-for": "10.0.0.99"}),
                )
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("Retry-After", ctx.exception.headers)
        self.assertEqual(len(sent_phones), 3)

    async def test_check_registration_and_user_search_rate_limits(self):
        fake_db = SimpleNamespace(
            users=SimpleNamespace(find_one=lambda *a, **kw: None),
        )

        # check_registration: 20/user limit
        with patch.object(contacts_api, "get_database", return_value=fake_db), patch.object(
            contacts_api, "_normalize_registration_lookup_phone", return_value=("+919876543210", 12)
        ):
            async def _async_none(*a, **kw):
                return None

            fake_db.users.find_one = _async_none
            for _ in range(20):
                res = await contacts_api.check_registration(
                    phone="+919876543210",
                    current_user_id="user_rl_1",
                    request=_make_request(host="198.51.100.5"),
                )
                self.assertFalse(res["is_registered"])

            with self.assertRaises(HTTPException) as ctx:
                await contacts_api.check_registration(
                    phone="+919876543210",
                    current_user_id="user_rl_1",
                    request=_make_request(host="198.51.100.6"),
                )
            self.assertEqual(ctx.exception.status_code, 429)

        # search_users: 30/user limit
        class _EmptyCursor:
            def limit(self, n):
                return self

            async def to_list(self, length=20):
                return []

        search_db = SimpleNamespace(users=SimpleNamespace(find=lambda *a, **kw: _EmptyCursor()))
        with patch.object(users_api, "get_database", return_value=search_db):
            for _ in range(30):
                await users_api.search_users(
                    q="alice",
                    current_user_id="user_rl_2",
                    request=_make_request(host="198.51.100.10"),
                )
            with self.assertRaises(HTTPException) as ctx:
                await users_api.search_users(
                    q="alice",
                    current_user_id="user_rl_2",
                    request=_make_request(host="198.51.100.11"),
                )
            self.assertEqual(ctx.exception.status_code, 429)

    def test_max_keys_eviction_bounds_memory(self):
        now = [1.0]
        limiter = rl.SlidingWindowRateLimiter(clock=lambda: now[0], max_keys=5)
        for i in range(20):
            now[0] += 1.0
            limiter.check(f"k:{i}", limit=2, window_seconds=100)
        self.assertLessEqual(len(limiter._buckets), 5)


if __name__ == "__main__":
    unittest.main()
