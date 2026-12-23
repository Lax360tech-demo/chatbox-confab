"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.4C.2.

Verifies exact-origin Socket.IO / Engine.IO CORS enforcement (Option 1):
1. Production origin accepted in Engine.IO CORS headers.
2. All four approved local dev origins accepted (localhost & 127.0.0.1 on 5173 & 3000).
3. Additional valid exact origins from CORS_ORIGINS accepted.
4. Arbitrary external origins rejected (no Access-Control-Allow-Origin header).
5. HTTP/HTTPS scheme mismatch rejected.
6. Unapproved Vercel preview origin rejected (no wildcard or regex allowance).
7. Wildcard entries ("*", "https://*.vercel.app") excluded.
8. Blank, None, and malformed entries (paths, queries, fragments, bad ports, creds) excluded.
9. Trailing-slash and whitespace normalization works without altering scheme/host/port.
10. Duplicate normalized origins are deduplicated preserving order.
11. sio.eio.cors_allowed_origins receives the exact allowlist, never "*".
12. Real Engine.IO _cors_headers enforcement verified for GET polling & OPTIONS preflight.

Uses in-memory checks against the project's actual python-socketio / python-engineio packages.
"""
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.sockets import socket_manager as sm


class TestSocketIOCORSF1_4C4C2(unittest.TestCase):
    def _cors_header_value(self, origin: str, method: str = "GET"):
        environ = {
            "REQUEST_METHOD": method,
            "HTTP_ORIGIN": origin,
        }
        headers = dict(sm.sio.eio._cors_headers(environ))
        return headers.get("Access-Control-Allow-Origin")

    def test_sio_uses_exact_allowlist_never_wildcard(self):
        self.assertIsInstance(sm.sio.eio.cors_allowed_origins, list)
        self.assertNotEqual(sm.sio.eio.cors_allowed_origins, "*")
        self.assertNotIn("*", sm.sio.eio.cors_allowed_origins)
        self.assertEqual(sm.sio.eio.cors_allowed_origins, sm.allowed_socket_origins)

    def test_production_and_four_local_dev_origins_accepted(self):
        expected = [
            "https://chatbox-confab.vercel.app",
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:3000",
        ]
        for origin in expected:
            with self.subTest(origin=origin):
                self.assertIn(origin, sm.allowed_socket_origins)
                self.assertEqual(self._cors_header_value(origin, "GET"), origin)
                self.assertEqual(self._cors_header_value(origin, "OPTIONS"), origin)

    def test_arbitrary_external_scheme_mismatch_and_preview_origins_rejected(self):
        rejected = [
            "https://evil.example",
            "http://chatbox-confab.vercel.app",
            "https://chatbox-confab-preview.vercel.app",
            "https://chatbox-confab-evil.vercel.app",
            "https://localhost:5173",
            "http://localhost:9999",
            "*",
            "",
        ]
        for origin in rejected:
            with self.subTest(origin=origin):
                self.assertIsNone(self._cors_header_value(origin, "GET"))
                self.assertIsNone(self._cors_header_value(origin, "OPTIONS"))

    def test_normalization_deduplication_and_filtering_in_builder(self):
        extra = [
            "  https://extra.example.com/  ",
            "https://extra.example.com",
            "https://chatbox-confab.vercel.app/",
            "http://localhost:5173///",
            "*",
            "https://*.vercel.app",
            "",
            "   ",
            None,
            "ftp://files.example.com",
            "https://bad.example.com/path",
            "https://bad.example.com?q=1",
            "https://bad.example.com#frag",
            "https://user:pass@bad.example.com",
            "https://bad.example.com:notaport",
            "not-a-url",
        ]
        result = sm._build_allowed_socket_origins(extra)
        self.assertEqual(
            result,
            [
                "https://chatbox-confab.vercel.app",
                "http://localhost:5173",
                "http://localhost:3000",
                "http://127.0.0.1:5173",
                "http://127.0.0.1:3000",
                "https://extra.example.com",
            ],
        )


if __name__ == "__main__":
    unittest.main()
