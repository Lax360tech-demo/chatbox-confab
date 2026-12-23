# Confab API — Limitations & Deferred Capabilities Register

This document transparently lists what is currently exposed through the versioned server-to-server API (`/api/v1/*`, `X-Confab-API-Key`) versus what remains on the JWT-authenticated core API (`/api/*`) or is operationally constrained.

---

## 1. Deferred `/api/v1/*` API Capabilities

| Capability | `/api/v1/*` Status | Available on Legacy `/api/*` (End-User JWT)? | Notes |
|---|---|---|---|
| **Voice & document uploads** | Deferred | **Yes** (`POST /api/uploads/voice`, `POST /api/uploads/document`) | `/api/v1/uploads` currently supports `media` (images/video) and `avatars` only. |
| **Message `attachment` field** | Deferred | **Yes** (`POST /api/messages`) | `POST /api/v1/conversations/{id}/messages` currently stores `attachment: None`. |
| **Message reactions** | Deferred | **Yes** (`messages.py`) | Not exposed in `/api/v1/*`. |
| **Message replies (`reply_to`)** | Deferred | **Yes** (`messages.py`) | Not exposed in `/api/v1/*`. |
| **Message pinning** | Deferred | **Yes** (`messages.py`) | Not exposed in `/api/v1/*`. |
| **Polls (create & vote)** | Deferred | **Yes** (`polls.py`) | Not exposed in `/api/v1/*`. |
| **Contact updates & categories** | Deferred | **Yes** (`contacts.py`) | `/api/v1` supports add, list, and delete only. |
| **Advanced group administration** | Deferred | **Yes** (`groups.py`) | `/api/v1` supports create and list groups; add/remove/promote/leave remain on `/api/groups/*`. |
| **Meeting chat REST endpoints** | Deferred | **Yes** (`meetings.py`) | `/api/v1` supports create and get meeting metadata; live chat & signaling run via `/api/meetings/*` and Socket.IO. |

---

## 2. Operational & Architectural Limitations

1. **Legacy MongoDB global unique indexes:** Until `docs/phase1_index_migration_plan.md` is executed in a maintenance window, a second tenant cannot reuse overlapping `username`, `phone_number`, or meeting `code` values.
2. **Single-worker rate limiting & Socket.IO state:** Both `SlidingWindowRateLimiter` (`rate_limit.py`) and Socket.IO room/SID tracking (`socket_manager.py`) are process-local in memory. Horizontal scaling requires Redis.
3. **Webhook DNS-rebinding TOCTOU:** `async_validate_webhook_url` validates DNS non-blockingly before delivery, and `follow_redirects=False` blocks redirects, but `httpx.AsyncClient` performs its own DNS lookup at connect time. Use an egress proxy or IP-pinning transport for strict defense against short-TTL DNS rebinding.
4. **Non-production SSRF setting:** Private/HTTP webhook URLs are allowed when `APP_ENV != production` for local development.
5. **Webhook job index:** `db.webhook_jobs` has `(status, next_attempt_at)` but not yet `(status, lease_expires_at)` for expired-lease recovery scans.
6. **Webhook encryption key coupling:** If `WEBHOOK_ENCRYPTION_KEY` is unset, `secret_ciphertext` derives from `SECRET_KEY`. Rotating `SECRET_KEY` without setting `WEBHOOK_ENCRYPTION_KEY` invalidates stored webhook secrets.
7. **Ephemeral local upload disk:** Unless backed by persistent disk/object storage, local `uploads/` files on stateless hosts are lost on container restart.
8. **Out-of-scope Phase 4 billing code:** Exists in the repository from an earlier session, has minimal coupling (4 external touchpoints), and is preserved untouched. It is not part of this API delivery.
