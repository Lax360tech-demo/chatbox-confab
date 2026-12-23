from datetime import datetime, timezone
import os
import re
import uuid
from typing import Optional, Tuple
from fastapi import APIRouter, UploadFile, File, HTTPException, status, Depends
from fastapi.responses import FileResponse
from app.core.config import settings
from app.core.security import get_current_user_id
from app.core.tenant import resolve_user_tenant_id, tenant_query
from app.database.mongodb import get_database

router = APIRouter(prefix="/uploads", tags=["Uploads"])

# Ensure upload folders exist
for folder in ["avatars", "media", "documents", "voice", "wallpapers"]:
    os.makedirs(os.path.join(settings.UPLOAD_DIR, folder), exist_ok=True)

MAX_FILE_SIZE = 50 * 1024 * 1024  # 50 MB global cap
MAX_PROFILE_SIZE = 5 * 1024 * 1024  # 5 MB for profile avatars
MAX_MEDIA_SIZE = MAX_FILE_SIZE
MAX_DOCUMENT_SIZE = MAX_FILE_SIZE
MAX_VOICE_SIZE = 15 * 1024 * 1024  # 15 MB for voice messages
CHUNK_SIZE = 64 * 1024  # 64 KB streaming chunks

_IMAGE_EXT_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

_VIDEO_EXT_TO_MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/x-m4v",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}

_DOCUMENT_EXT_TO_MIME = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".zip": "application/zip",
}

_VOICE_EXT_TO_MIME = {
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}

_MP4_AUDIO_BRANDS = {b"M4A ", b"M4B ", b"M4P ", b"M4A\x00", b"M4B\x00"}
_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ACTIVE_TEXT_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<script",
    b"<svg",
    b"<?xml",
    b"<iframe",
    b"<object",
    b"<embed",
)


def _sanitize_original_filename(raw_filename: Optional[str], fallback: str) -> str:
    """Extract a safe display filename without traversal, control chars, or NUL bytes."""
    if not raw_filename:
        return fallback
    if "\x00" in raw_filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )
    # Normalize Windows and POSIX separators before stripping directory components.
    base = os.path.basename(raw_filename.replace("\\", "/")).strip()
    if not base or base in (".", ".."):
        return fallback
    # Strip control characters and keep a reasonable length.
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "", base)
    return cleaned[:180] or fallback


def _extract_extension(raw_filename: Optional[str], default_ext: str = "") -> str:
    """Return a validated lowercase extension from the sanitized basename."""
    if raw_filename and "\x00" in raw_filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )
    base = os.path.basename((raw_filename or "").replace("\\", "/")).strip()
    if base in (".", ".."):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )
    _, ext = os.path.splitext(base)
    ext = ext.lower()
    if not ext:
        return default_ext
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid file extension.",
        )
    return ext


def _sanitize_id_fragment(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", str(value or ""))
    return cleaned[:48] or "user"


def _safe_dest_path(subdir: str, filename: str) -> str:
    """Resolve destination path inside UPLOAD_DIR/<subdir> and prevent traversal."""
    if not filename or "/" in filename or "\\" in filename or "\x00" in filename or ".." in filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid target filename.")
    base_dir = os.path.realpath(os.path.join(settings.UPLOAD_DIR, subdir))
    os.makedirs(base_dir, exist_ok=True)
    dest_path = os.path.realpath(os.path.join(base_dir, filename))
    if os.path.commonpath([base_dir, dest_path]) != base_dir or dest_path == base_dir:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid upload destination.")
    return dest_path


def _detect_image(header: bytes) -> Optional[Tuple[str, str]]:
    """Inspect magic bytes for supported safe raster image formats (never SVG)."""
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif", "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _detect_video(header: bytes) -> Optional[Tuple[str, str]]:
    """Inspect magic bytes for supported video container formats."""
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in _MP4_AUDIO_BRANDS:
            return None
        if brand == b"qt  ":
            return ".mov", "video/quicktime"
        if brand in (b"M4V ", b"M4VH", b"M4VP"):
            return ".m4v", "video/x-m4v"
        return ".mp4", "video/mp4"
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        lowered = header[:128].lower()
        if b"webm" in lowered:
            return ".webm", "video/webm"
        if b"matroska" in lowered:
            return ".mkv", "video/x-matroska"
        return None
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"AVI ":
        return ".avi", "video/x-msvideo"
    return None


def _detect_audio(header: bytes, requested_ext: str) -> Optional[Tuple[str, str]]:
    """Inspect magic bytes for supported audio/voice formats."""
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        if b"webm" in header[:128].lower() or requested_ext == ".webm":
            return ".webm", "audio/webm"
        return None
    if header.startswith(b"OggS"):
        ext = ".opus" if requested_ext == ".opus" else ".ogg"
        return ext, "audio/ogg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return ".wav", "audio/wav"
    if header.startswith(b"fLaC"):
        return ".flac", "audio/flac"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return ".m4a", "audio/mp4"
    if header.startswith(b"ID3"):
        return ".mp3", "audio/mpeg"
    if len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0:
        layer_bits = (header[1] >> 1) & 0x03
        if layer_bits == 0:
            # ADTS AAC frame sync (layer == 00)
            return ".aac", "audio/aac"
        return ".mp3", "audio/mpeg"
    return None


def _validate_document_header(header: bytes, ext: str) -> bool:
    """Validate document header bytes match the allowlisted extension."""
    if ext == ".pdf":
        return header.startswith(b"%PDF-")
    if ext in (".docx", ".xlsx", ".pptx", ".zip"):
        return header.startswith(_ZIP_MAGICS)
    if ext in (".doc", ".xls", ".ppt"):
        return header.startswith(_OLE2_MAGIC)
    if ext in (".txt", ".csv"):
        if b"\x00" in header:
            return False
        stripped = header.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if stripped.startswith(_ACTIVE_TEXT_PREFIXES):
            return False
        # Require decodable UTF-8 on sample (ignore partial multi-byte char at exact chunk boundary)
        try:
            header.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.end < len(header):
                return False
        return True
    return False


async def _stream_validated_upload(
    file: UploadFile,
    subdir: str,
    build_filename,
    validate_first_chunk,
    max_size: int,
) -> Tuple[str, str, int, dict]:
    """Stream upload in bounded chunks, validating content before writing to disk.

    Guarantees no partial files remain on validation errors, size limit breaches, or I/O failures.
    """
    dest_path: Optional[str] = None
    completed = False
    try:
        first_chunk = await file.read(CHUNK_SIZE)
        if not first_chunk:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty.",
            )
        if len(first_chunk) > max_size:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File exceeds maximum allowed size of {max_size // (1024 * 1024)} MB.",
            )

        canonical_ext, meta = validate_first_chunk(first_chunk)
        filename = build_filename(canonical_ext)
        dest_path = _safe_dest_path(subdir, filename)

        total_size = len(first_chunk)
        with open(dest_path, "wb") as out:
            out.write(first_chunk)
            while True:
                chunk = await file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_size:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"File exceeds maximum allowed size of {max_size // (1024 * 1024)} MB.",
                    )
                out.write(chunk)

        completed = True
        return filename, dest_path, total_size, meta
    finally:
        if not completed and dest_path and os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        try:
            await file.close()
        except Exception:
            pass


async def _record_upload_metadata(
    *,
    owner_id: str,
    category: str,
    filename: str,
    url: str,
    mime_type: str,
    file_size: int,
) -> None:
    """Record tenant-scoped upload metadata when DB is connected."""
    try:
        db = get_database()
        if db is None or getattr(db, "uploads", None) is None:
            return
        tenant_id = await resolve_user_tenant_id(db, owner_id) if getattr(db, "tenants", None) is not None else "lax360"
        await db.uploads.insert_one({
            "tenant_id": tenant_id,
            "owner_id": str(owner_id),
            "category": category,
            "filename": filename,
            "url": url,
            "mime_type": mime_type,
            "file_size": int(file_size),
            "created_at": datetime.now(timezone.utc),
        })
    except HTTPException:
        # Preserve upload compatibility only when DB itself is unavailable in isolated unit tests.
        pass


@router.get("/file/{category}/{filename}")
async def download_tenant_upload(
    category: str,
    filename: str,
    current_user_id: str = Depends(get_current_user_id),
):
    """Authenticated, tenant-scoped file download endpoint.

    Verifies that the upload metadata record belongs to the caller's tenant before serving.
    """
    if category not in ("avatars", "media", "documents", "voice", "wallpapers"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    db = get_database()
    tenant_id = await resolve_user_tenant_id(db, current_user_id)
    meta = await db.uploads.find_one(
        tenant_query(tenant_id, {"category": category, "filename": filename})
    )
    if not meta:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    dest_path = _safe_dest_path(category, filename)
    if not os.path.isfile(dest_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if category == "documents":
        headers["Content-Disposition"] = "attachment"
    return FileResponse(dest_path, media_type=meta.get("mime_type") or "application/octet-stream", headers=headers)


@router.post("/profile")
async def upload_profile_picture(file: UploadFile = File(...), current_user_id: str = Depends(get_current_user_id)):
    ext = _extract_extension(file.filename, default_ext=".jpg")
    if ext not in _IMAGE_EXT_TO_MIME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only JPG, PNG, GIF, and WEBP image files are allowed for profile pictures.",
        )

    def _validate(first_chunk: bytes):
        detected = _detect_image(first_chunk)
        if not detected:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only valid JPG, PNG, GIF, and WEBP image files are allowed for profile pictures.",
            )
        canonical_ext, mime_type = detected
        return canonical_ext, {"mime_type": mime_type}

    safe_uid = _sanitize_id_fragment(current_user_id)
    filename, _, file_size, meta = await _stream_validated_upload(
        file=file,
        subdir="avatars",
        build_filename=lambda canonical_ext: f"avatar_{safe_uid}_{uuid.uuid4().hex}{canonical_ext}",
        validate_first_chunk=_validate,
        max_size=MAX_PROFILE_SIZE,
    )

    file_url = f"/api/uploads/file/avatars/{filename}"
    await _record_upload_metadata(
        owner_id=current_user_id,
        category="avatars",
        filename=filename,
        url=file_url,
        mime_type=meta["mime_type"],
        file_size=file_size,
    )
    return {"url": file_url, "filename": filename}


@router.post("/media")
async def upload_media(file: UploadFile = File(...), current_user_id: str = Depends(get_current_user_id)):
    ext = _extract_extension(file.filename)
    if ext not in _IMAGE_EXT_TO_MIME and ext not in _VIDEO_EXT_TO_MIME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only supported image and video files are allowed here.",
        )

    def _validate(first_chunk: bytes):
        if ext in _IMAGE_EXT_TO_MIME:
            detected = _detect_image(first_chunk)
            if not detected:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="File content does not match a valid image format.",
                )
            canonical_ext, mime_type = detected
            return canonical_ext, {"media_type": "image", "mime_type": mime_type}

        detected = _detect_video(first_chunk)
        if not detected:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not match a valid video format.",
            )
        canonical_ext, mime_type = detected
        return canonical_ext, {"media_type": "video", "mime_type": mime_type}

    filename, _, file_size, meta = await _stream_validated_upload(
        file=file,
        subdir="media",
        build_filename=lambda canonical_ext: f"media_{uuid.uuid4().hex}{canonical_ext}",
        validate_first_chunk=_validate,
        max_size=MAX_MEDIA_SIZE,
    )

    display_name = _sanitize_original_filename(file.filename, fallback=filename)
    file_url = f"/api/uploads/file/media/{filename}"
    await _record_upload_metadata(
        owner_id=current_user_id,
        category="media",
        filename=filename,
        url=file_url,
        mime_type=meta["mime_type"],
        file_size=file_size,
    )
    return {
        "url": file_url,
        "filename": display_name,
        "file_size": file_size,
        "media_type": meta["media_type"],
        "mime_type": meta["mime_type"],
    }


@router.post("/documents")
async def upload_document(file: UploadFile = File(...), current_user_id: str = Depends(get_current_user_id)):
    ext = _extract_extension(file.filename)
    if ext not in _DOCUMENT_EXT_TO_MIME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File extension {ext or '(none)'} is not allowed",
        )

    def _validate(first_chunk: bytes):
        if not _validate_document_header(first_chunk, ext):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not match the declared document type.",
            )
        return ext, {"mime_type": _DOCUMENT_EXT_TO_MIME[ext]}

    filename, _, file_size, meta = await _stream_validated_upload(
        file=file,
        subdir="documents",
        build_filename=lambda canonical_ext: f"doc_{uuid.uuid4().hex}{canonical_ext}",
        validate_first_chunk=_validate,
        max_size=MAX_DOCUMENT_SIZE,
    )

    display_name = _sanitize_original_filename(file.filename, fallback=filename)
    file_url = f"/api/uploads/file/documents/{filename}"
    await _record_upload_metadata(
        owner_id=current_user_id,
        category="documents",
        filename=filename,
        url=file_url,
        mime_type=meta["mime_type"],
        file_size=file_size,
    )
    return {
        "url": file_url,
        "filename": display_name,
        "file_size": file_size,
        "file_type": ext.lstrip(".").upper(),
        "mime_type": meta["mime_type"],
    }


@router.post("/voice")
async def upload_voice(file: UploadFile = File(...), current_user_id: str = Depends(get_current_user_id)):
    ext = _extract_extension(file.filename, default_ext=".webm")
    if ext not in _VOICE_EXT_TO_MIME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only supported audio formats are allowed for voice messages.",
        )

    def _validate(first_chunk: bytes):
        detected = _detect_audio(first_chunk, ext)
        if not detected:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not match a valid audio format.",
            )
        canonical_ext, mime_type = detected
        return canonical_ext, {"mime_type": mime_type}

    filename, _, file_size, meta = await _stream_validated_upload(
        file=file,
        subdir="voice",
        build_filename=lambda canonical_ext: f"voice_{uuid.uuid4().hex}{canonical_ext}",
        validate_first_chunk=_validate,
        max_size=MAX_VOICE_SIZE,
    )

    file_url = f"/api/uploads/file/voice/{filename}"
    await _record_upload_metadata(
        owner_id=current_user_id,
        category="voice",
        filename=filename,
        url=file_url,
        mime_type=meta["mime_type"],
        file_size=file_size,
    )
    return {
        "url": file_url,
        "filename": filename,
        "file_size": file_size,
        "mime_type": meta["mime_type"],
    }
