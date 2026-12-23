import asyncio
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.responses import Response
from starlette.datastructures import Headers, UploadFile

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import uploads as uploads_module
from app.main import HardenedUploadsStaticFiles


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
GIF_BYTES = b"GIF89a" + b"\x00" * 32
WEBP_BYTES = b"RIFF" + b"\x24\x00\x00\x00" + b"WEBP" + b"\x00" * 32
MP4_BYTES = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32
M4A_BYTES = b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 32
WEBM_VIDEO_BYTES = b"\x1a\x45\xdf\xa3" + b"\x01\x00\x00\x00webm" + b"\x00" * 32
OGG_BYTES = b"OggS" + b"\x00" * 32
WAV_BYTES = b"RIFF" + b"\x24\x00\x00\x00" + b"WAVE" + b"\x00" * 32
FLAC_BYTES = b"fLaC" + b"\x00" * 32
MP3_ID3_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32
PDF_BYTES = b"%PDF-1.7\n%test content\n"
ZIP_BYTES = b"PK\x03\x04" + b"\x00" * 32
OLE2_BYTES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32
HTML_BYTES = b"<!DOCTYPE html><html><script>alert(1)</script></html>"
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'
JS_BYTES = b"alert('xss');"


def _make_upload(filename: str, content: bytes, content_type: str = "application/octet-stream") -> UploadFile:
    return UploadFile(
        filename=filename,
        file=io.BytesIO(content),
        headers=Headers({"content-type": content_type}),
    )


class TestUploadsSecurity2C(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings_patch = patch.object(uploads_module.settings, "UPLOAD_DIR", self.tmpdir.name)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        for sub in ("avatars", "media", "documents", "voice", "wallpapers"):
            os.makedirs(os.path.join(self.tmpdir.name, sub), exist_ok=True)

    def _all_files(self) -> list[str]:
        found = []
        for root, _, files in os.walk(self.tmpdir.name):
            for name in files:
                found.append(os.path.join(root, name))
        return found

    async def test_valid_profile_pictures(self):
        for fname, data in (
            ("pic.png", PNG_BYTES),
            ("pic.jpg", JPEG_BYTES),
            ("pic.jpeg", JPEG_BYTES),
            ("pic.gif", GIF_BYTES),
            ("pic.webp", WEBP_BYTES),
        ):
            # Even with spoofed/generic client MIME type, magic bytes govern acceptance.
            res = await uploads_module.upload_profile_picture(
                file=_make_upload(fname, data, content_type="application/octet-stream"),
                current_user_id="user123",
            )
            self.assertTrue(res["url"].startswith("/api/uploads/file/avatars/avatar_user123_"))
            saved_path = os.path.join(self.tmpdir.name, "avatars", res["filename"])
            self.assertTrue(os.path.isfile(saved_path))

    async def test_profile_rejects_svg_html_spoofed_mime_and_traversal_user_id(self):
        for fname, data, ctype in (
            ("avatar.svg", SVG_BYTES, "image/svg+xml"),
            ("avatar.png", SVG_BYTES, "image/png"),
            ("avatar.jpg", HTML_BYTES, "image/jpeg"),
            ("avatar.html", HTML_BYTES, "image/png"),
            ("avatar.js", JS_BYTES, "image/png"),
            ("avatar.png", b"", "image/png"),
            ("avatar\x00.png", PNG_BYTES, "image/png"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await uploads_module.upload_profile_picture(
                    file=_make_upload(fname, data, content_type=ctype),
                    current_user_id="user123",
                )
            self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self._all_files(), [])

        # Traversal characters in filename or user_id are contained safely inside avatars/
        res = await uploads_module.upload_profile_picture(
            file=_make_upload("../../evil.png", PNG_BYTES, content_type="image/png"),
            current_user_id="../../attacker",
        )
        self.assertNotIn("..", res["filename"])
        self.assertNotIn("/", res["filename"])
        self.assertNotIn("\\", res["filename"])
        saved_path = os.path.realpath(os.path.join(self.tmpdir.name, "avatars", res["filename"]))
        avatars_dir = os.path.realpath(os.path.join(self.tmpdir.name, "avatars"))
        self.assertEqual(os.path.commonpath([avatars_dir, saved_path]), avatars_dir)

    async def test_valid_and_invalid_media_uploads(self):
        img_res = await uploads_module.upload_media(
            file=_make_upload("photo.png", PNG_BYTES, content_type="text/html"),
            current_user_id="u1",
        )
        self.assertEqual(img_res["media_type"], "image")
        self.assertEqual(img_res["mime_type"], "image/png")

        vid_res = await uploads_module.upload_media(
            file=_make_upload("clip.mp4", MP4_BYTES, content_type="application/octet-stream"),
            current_user_id="u1",
        )
        self.assertEqual(vid_res["media_type"], "video")
        self.assertEqual(vid_res["mime_type"], "video/mp4")

        webm_res = await uploads_module.upload_media(
            file=_make_upload("clip.webm", WEBM_VIDEO_BYTES, content_type="video/webm"),
            current_user_id="u1",
        )
        self.assertEqual(webm_res["media_type"], "video")
        self.assertEqual(webm_res["mime_type"], "video/webm")

        # M4A audio disguised as .mp4 video must be rejected
        with self.assertRaises(HTTPException) as ctx:
            await uploads_module.upload_media(
                file=_make_upload("audio.mp4", M4A_BYTES, content_type="video/mp4"),
                current_user_id="u1",
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # SVG/HTML/JS disguised as media must be rejected
        for fname, data, ctype in (
            ("x.svg", SVG_BYTES, "image/svg+xml"),
            ("x.html", HTML_BYTES, "image/png"),
            ("x.png", HTML_BYTES, "image/png"),
            ("x.mp4", HTML_BYTES, "video/mp4"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await uploads_module.upload_media(
                    file=_make_upload(fname, data, content_type=ctype),
                    current_user_id="u1",
                )
            self.assertEqual(ctx.exception.status_code, 400)

        # Display filename returned in JSON strips traversal path
        trav_res = await uploads_module.upload_media(
            file=_make_upload("../../folder\\shot.png", PNG_BYTES, content_type="image/png"),
            current_user_id="u1",
        )
        self.assertEqual(trav_res["filename"], "shot.png")

    async def test_valid_and_invalid_document_uploads(self):
        for fname, data, expected_mime in (
            ("doc.pdf", PDF_BYTES, "application/pdf"),
            ("sheet.xlsx", ZIP_BYTES, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("legacy.doc", OLE2_BYTES, "application/msword"),
            ("notes.txt", b"Hello Confab\nSafe text\n", "text/plain"),
            ("data.csv", b"name,role\nalice,eng\n", "text/csv"),
        ):
            res = await uploads_module.upload_document(
                file=_make_upload(fname, data, content_type="text/html"),
                current_user_id="u1",
            )
            self.assertEqual(res["mime_type"], expected_mime)
            self.assertTrue(res["url"].startswith("/api/uploads/file/documents/doc_"))

        # Spoofed/dangerous documents must be rejected
        for fname, data in (
            ("bad.pdf", HTML_BYTES),
            ("bad.docx", HTML_BYTES),
            ("bad.doc", PDF_BYTES),
            ("bad.txt", HTML_BYTES),
            ("bad.txt", SVG_BYTES),
            ("bad.txt", b"binary\x00data"),
            ("bad.html", HTML_BYTES),
            ("bad.svg", SVG_BYTES),
            ("bad.js", JS_BYTES),
            ("bad.exe", b"MZ\x90\x00"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await uploads_module.upload_document(
                    file=_make_upload(fname, data, content_type="application/pdf"),
                    current_user_id="u1",
                )
            self.assertEqual(ctx.exception.status_code, 400)

    async def test_valid_and_invalid_voice_uploads(self):
        for fname, data, expected_mime in (
            ("v.webm", WEBM_VIDEO_BYTES, "audio/webm"),
            ("v.ogg", OGG_BYTES, "audio/ogg"),
            ("v.wav", WAV_BYTES, "audio/wav"),
            ("v.flac", FLAC_BYTES, "audio/flac"),
            ("v.m4a", M4A_BYTES, "audio/mp4"),
            ("v.mp3", MP3_ID3_BYTES, "audio/mpeg"),
        ):
            res = await uploads_module.upload_voice(
                file=_make_upload(fname, data, content_type="application/octet-stream"),
                current_user_id="u1",
            )
            self.assertEqual(res["mime_type"], expected_mime)

        for fname, data in (
            ("v.html", HTML_BYTES),
            ("v.svg", SVG_BYTES),
            ("v.webm", HTML_BYTES),
            ("v.mp3", PNG_BYTES),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await uploads_module.upload_voice(
                    file=_make_upload(fname, data, content_type="audio/webm"),
                    current_user_id="u1",
                )
            self.assertEqual(ctx.exception.status_code, 400)

    async def test_oversized_upload_returns_413_and_leaves_no_partial_file(self):
        small_limit = 1024
        oversized = PNG_BYTES + b"\x00" * 5000
        with patch.object(uploads_module, "CHUNK_SIZE", 512), patch.object(
            uploads_module, "MAX_PROFILE_SIZE", small_limit
        ):
            with self.assertRaises(HTTPException) as ctx:
                await uploads_module.upload_profile_picture(
                    file=_make_upload("big.png", oversized, content_type="image/png"),
                    current_user_id="u1",
                )
            self.assertEqual(ctx.exception.status_code, 413)
        self.assertEqual(self._all_files(), [])

    async def test_mid_write_failure_cleans_up_partial_file(self):
        class FailingUpload(UploadFile):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._calls = 0

            async def read(self, size: int = -1) -> bytes:
                self._calls += 1
                if self._calls == 1:
                    return PNG_BYTES
                raise OSError("Simulated stream failure")

        failing = FailingUpload(
            filename="ok.png",
            file=io.BytesIO(PNG_BYTES),
            headers=Headers({"content-type": "image/png"}),
        )
        with self.assertRaises(OSError):
            await uploads_module.upload_profile_picture(file=failing, current_user_id="u1")
        self.assertEqual(self._all_files(), [])

    async def test_hardened_static_uploads_headers(self):
        doc_path = os.path.join(self.tmpdir.name, "documents", "sample.txt")
        svg_path = os.path.join(self.tmpdir.name, "avatars", "legacy.svg")
        png_path = os.path.join(self.tmpdir.name, "avatars", "safe.png")
        for p, data in ((doc_path, b"hello"), (svg_path, SVG_BYTES), (png_path, PNG_BYTES)):
            with open(p, "wb") as f:
                f.write(data)

        static_app = HardenedUploadsStaticFiles(directory=self.tmpdir.name)
        scope = {"type": "http", "method": "GET", "headers": []}

        doc_resp = await static_app.get_response("documents/sample.txt", scope)
        self.assertEqual(doc_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(doc_resp.headers.get("content-security-policy"), "default-src 'none'; sandbox")
        self.assertEqual(doc_resp.headers.get("content-disposition"), "attachment")

        svg_resp = await static_app.get_response("avatars/legacy.svg", scope)
        self.assertEqual(svg_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(svg_resp.headers.get("content-security-policy"), "default-src 'none'; sandbox")
        self.assertEqual(svg_resp.headers.get("content-disposition"), "attachment")
        self.assertEqual(svg_resp.headers.get("content-type"), "application/octet-stream")

        png_resp = await static_app.get_response("avatars/safe.png", scope)
        self.assertEqual(png_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(png_resp.headers.get("content-security-policy"), "default-src 'none'; sandbox")
        self.assertNotEqual(png_resp.headers.get("content-disposition"), "attachment")


if __name__ == "__main__":
    unittest.main()
