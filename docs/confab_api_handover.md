# Confab API — Technical Handover & Integration Guide

**Repository:** `Lax360tech-demo/chatbox-confab`
**Branch:** `phase-0-security-hardening`
**Validation Verdict:** `APPROVED WITH FOLLOW-UPS`
**Date:** 2026-12-23

> This document is the technical handover package for the Confab Web-Application-to-API conversion. It reflects the **actual implemented behavior** verified during the final read-only review and regression testing. No deployment, commit, or production migration has been performed.

---

## 1. Architecture Overview

Confab runs as a **single FastAPI + Socket.IO ASGI application** (`backend/app/main.py`) backed by MongoDB Atlas (`motor` async driver).

```text
Clients / Third-Party Backends
  ├── Server-to-Server API  ──► X-Confab-API-Key ──► /api/v1/*          (tenant API keys)
  ├── Web App / Mobile App  ──► Bearer JWT       ──► /api/*             (end-user sessions)
  ├── Developer Portal      ──► Bearer JWT       ──► /api/developer/*   (tenant_admin / platform_admin)
  └── Browser Real-Time     ──► Socket JWT       ──► /socket.io         (access or short-lived socket token)
                                                         │
                                                         ▼
                                                MongoDB Atlas (shared DB, tenant_id-scoped)
```

Key design principles:
- **Dual authentication layers:** Server API keys (`X-Confab-API-Key`) are strictly separated from end-user JWTs (`Authorization: Bearer <jwt>`). API keys cannot call `/api/*` or `/api/developer/*`.
- **Short-lived Socket.IO tokens:** Browsers never hold permanent server API keys. Server backends call `POST /api/v1/realtime/tokens` to mint a 60–900s `type: "socket"` JWT (with no `role` claim).
- **Logical multi-tenant isolation:** Every core and `/api/v1/*` resource query is scoped via `tenant_query(tenant_id, ...)`. The legacy `lax360` tenant remains backward-compatible.
- **Authenticated uploads:** Legacy unauthenticated `/uploads/{category}/{filename}` static serving is replaced by an authenticated, tenant-scoped download handler (`backend/app/main.py:121-127`).

---

## 2. API Endpoint Catalogue

### 2.1 Versioned Developer REST API (`/api/v1/*` — `X-Confab-API-Key`)

| Method | Endpoint | Scope | Notes |
|---|---|---|---|
| `POST` | `/api/v1/users` | `users:write` | Provision user in API key's tenant (returns 201) |
| `GET` | `/api/v1/users` | `users:read` | List/search users (`q`, `limit` 1–100) |
| `GET` | `/api/v1/users/{user_id}` | `users:read` | Get user profile (404 on cross-tenant ID) |
| `PATCH` | `/api/v1/users/{user_id}` | `users:write` | Update `full_name`, `about`, `signature_emoji`, `profile_picture` |
| `POST` | `/api/v1/conversations` | `conversations:write` | Create (`201`) or retrieve existing (`200`) 1:1 conversation; enforces `private_messaging` feature flag |
| `GET` | `/api/v1/conversations` | `conversations:read` | List conversations (`participant_id`, `limit` 1–100) |
| `GET` | `/api/v1/conversations/{conversation_id}` | `conversations:read` | Get single conversation |
| `POST` | `/api/v1/conversations/{conversation_id}/messages` | `messages:write` | Send message (avatar privacy filtering, online `delivered_to`, `conversation_update`, `message_delivered`, `message.created` webhook). `attachment` is currently `None`. |
| `GET` | `/api/v1/conversations/{conversation_id}/messages` | `messages:read` | Paginated history (`limit` 1–100, `before`, `q` search); filters deleted & expired disappearing messages |
| `PATCH` | `/api/v1/conversations/{conversation_id}/messages/{message_id}` | `messages:write` | Sender-only edit |
| `DELETE` | `/api/v1/conversations/{conversation_id}/messages/{message_id}` | `messages:write` | Sender-only delete for everyone |
| `POST` | `/api/v1/conversations/{conversation_id}/read` | `messages:write` | Mark conversation messages read |
| `POST` | `/api/v1/conversations/{conversation_id}/delivered` | `messages:write` | Mark conversation messages delivered (never downgrades `read`) |
| `POST` | `/api/v1/groups` | `conversations:write` | Create group conversation (enforces `group_messaging` feature flag) |
| `GET` | `/api/v1/groups` | `conversations:read` | List tenant groups |
| `POST` | `/api/v1/users/{user_id}/contacts` | `contacts:write` | Add contact (blocks self-add `400` and duplicates `409`) |
| `GET` | `/api/v1/users/{user_id}/contacts` | `contacts:read` | List contacts for user |
| `DELETE` | `/api/v1/users/{user_id}/contacts/{contact_id}` | `contacts:write` | Delete contact |
| `POST` | `/api/v1/uploads` | `messages:write` | Hardened `media`/`avatars` upload (magic-byte + size limits, tenant-scoped) |
| `GET` | `/api/v1/uploads/{category}/{filename}` | `messages:read` | Tenant-scoped download (`nosniff`, sandbox CSP) |
| `POST` | `/api/v1/meetings` | `conversations:write` | Create meeting (validates/canonicalizes `invited_user_ids` in tenant) |
| `GET` | `/api/v1/meetings/{code}` | `conversations:read` | Get meeting details |
| `POST` | `/api/v1/realtime/tokens` | `realtime:token` | Issue short-lived end-user Socket.IO JWT (60–900s) |
| `GET` | `/api/v1/webhooks/events` | `webhooks:read` | List supported webhook event names |
| `GET` | `/api/v1/usage` | `usage:read` | Aggregated API usage stats (`hours` 1–720) |

### 2.2 Developer Portal API (`/api/developer/*` — `tenant_admin` / `platform_admin` JWT)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/developer/scopes` | List supported API key scopes |
| `POST` | `/api/developer/keys` | Create API key (`secret` returned **once**) |
| `GET` | `/api/developer/keys` | List tenant API key metadata |
| `GET` | `/api/developer/keys/{key_id}` | Retrieve single key metadata |
| `POST` | `/api/developer/keys/{key_id}/rotate` | Atomically revoke active key and issue replacement |
| `DELETE` | `/api/developer/keys/{key_id}` | Revoke key immediately |
| `GET` | `/api/developer/keys/{key_id}/audit` | Key lifecycle audit events |
| `GET` | `/api/developer/usage` | Aggregated usage stats (`hours`, `key_id`) |
| `POST` | `/api/developer/webhooks` | Register webhook endpoint (`signing_secret` returned **once**) |
| `GET` | `/api/developer/webhooks` | List webhooks and supported events |
| `DELETE` | `/api/developer/webhooks/{webhook_id}` | Delete webhook |
| `GET` | `/api/developer/webhooks/{webhook_id}/deliveries` | View delivery log |

> **Webhook Delivery Status:** Wired end-to-end. Signing secrets are stored encrypted (`secret_ciphertext`, Encrypt-then-MAC `v1:`), events enqueue durable jobs in `db.webhook_jobs`, and `_webhook_worker_loop()` in `main.py` claims jobs atomically with a 60s lease, exponential backoff (`5s→3600s`, `DEFAULT_MAX_RETRIES=5`), dead-lettering, and non-blocking async SSRF validation.

### 2.3 Core Web-App API (`/api/*` — End-User JWT)

All original web-app features are preserved under the following routers registered in `backend/app/main.py`:
- `/api/auth/*` (`auth.py`) — OTP send/verify, register, login, refresh, logout, forgot/reset password
- `/api/users/*` (`users.py`) — profile, privacy settings, search, status
- `/api/contacts/*` (`contacts.py`) — contact CRUD, categories, registration check
- `/api/conversations/*` (`conversations.py`) — 1:1 & group conversations, settings, unread counts
- `/api/messages/*` (`messages.py`) — send, paginate, search, edit, delete, react, pin, read/delivered receipts
- `/api/groups/*` (`groups.py`) — group CRUD, member management, leave
- `/api/polls/*` (`polls.py`) — create, retrieve, vote
- `/api/meetings/*` (`meetings.py`) — create, join/list, end, meeting chat messages
- `/api/notifications/*` (`notifications.py`) — list, read notifications
- `/api/uploads/*` (`uploads.py`) — hardened upload & tenant-scoped download (`GET /uploads/{category}/{filename}` compat route also authenticated)
- `/api/tenants/*` (`tenants.py`) — tenant context, configuration, branding, admin endpoints
- `/api/health` — service & MongoDB connectivity probe

*(Out-of-scope note: `/api/billing/*` is present from Phase 4; see Section 9.)*

---

## 3. Authentication Guide

1. **API Keys (`X-Confab-API-Key`)** — For server-to-server calls to `/api/v1/*`:
   - Prefixes: `cfb_test_...` (development), `cfb_live_...` (production).
   - Stored as SHA-256 hashes only; plaintext returned once on creation/rotation.
   - Enforces tenant active status, revocation, expiration, exact scope, and per-key/per-tenant rate limits.
2. **End-User JWT (`Authorization: Bearer <access_token>`)** — For `/api/*` and `/api/developer/*`:
   - Access tokens carry `sub`, `tenant_id`, `role`, `tv` (token version), `type: "access"`, and `exp`.
   - Refresh tokens are stored hashed (`token_hash`) with rotation and reuse detection.
   - Logout/password reset increments `token_version` to revoke existing access and Socket.IO sessions.
3. **Socket.IO Token (`type: "socket"`)** — Short-lived (60–900s) token minted via `POST /api/v1/realtime/tokens` for browser clients. Carries no `role` claim.

---

## 4. API Key Usage Examples

### cURL
```bash
# 1. Send a message
curl -X POST https://<confab-host>/api/v1/conversations/<conversation_id>/messages \
  -H "X-Confab-API-Key: cfb_test_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"sender_id":"<user_id>","content":"Hello from Confab API","message_type":"text"}'

# 2. Mint a short-lived Socket.IO token for a browser user
curl -X POST https://<confab-host>/api/v1/realtime/tokens \
  -H "X-Confab-API-Key: cfb_test_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"user_id":"<user_id>","ttl_seconds":300}'
```

### Python (`httpx`)
```python
import os, httpx

headers = {"X-Confab-API-Key": os.environ["CONFAB_API_KEY"]}
resp = httpx.get("https://<confab-host>/api/v1/users", headers=headers, params={"limit": 25})
resp.raise_for_status()
print(resp.json())
```

### Node.js (`fetch`)
```js
const res = await fetch("https://<confab-host>/api/v1/conversations", {
  headers: { "X-Confab-API-Key": process.env.CONFAB_API_KEY },
});
if (!res.ok) throw new Error(`HTTP ${res.status}`);
console.log(await res.json());
```

---

## 5. Realtime Socket.IO Integration Guide

- **Endpoint:** `/socket.io` (wrapped around FastAPI via `socketio.ASGIApp` in `backend/app/main.py:179-184`).
- **Connection auth:** Pass `auth: { token }` using either a user `access` JWT or a short-lived `socket` JWT from `POST /api/v1/realtime/tokens`.
- **Personal room format:** Each authenticated socket joins `user:{user_id}`.
- **Key events:**
  - Messaging: `join_conversation`, `typing_start`, `typing_stop`, `mark_delivered`, `receive_message`, `conversation_update`
  - Presence: `user_status` (privacy- and tenant-scoped to related peers)
  - Revocation: Checked against `token_version` and active tenant status on connect.

```js
import { io } from "socket.io-client";

const socket = io("https://<confab-host>", {
  auth: { token: shortLivedSocketToken },
});

socket.on("receive_message", (msg) => {
  console.log("New message:", msg);
});
```

> **Scaling Note:** Socket.IO room state and connection tracking are currently process-local (single worker). Multi-worker deployment requires adding a Redis adapter.

---

## 6. Meeting & WebRTC Integration Guide

- **REST Lifecycle (`/api/meetings/*`, end-user JWT):** Create, retrieve, end meetings, and post/read meeting chat messages.
- **Signaling (Socket.IO, authenticated & tenant-scoped):**
  - `meeting_join` — Verifies meeting membership and tenant ownership before admitting the socket.
  - `meeting_signal` — Relays WebRTC SDP offer/answer and ICE candidates only between authorized participants in the same tenant/meeting.
  - `meeting_media_state` — Broadcasts mute/camera state changes within the authorized meeting room.
  - `meeting_host_action` — Host-only moderation actions (e.g., remove participant).
- **STUN config:** Controlled via `STUN_SERVERS` environment variable (defaults to Google public STUN servers).

---

## 7. Error Response Reference

FastAPI returns JSON errors with `{"detail": "..."}`:

| HTTP Status | Meaning |
|---|---|
| `400` | Validation error, invalid phone/timestamp, unsupported message type |
| `401` | Missing, invalid, expired, or revoked JWT / API key |
| `403` | Missing API scope, insufficient role, disabled tenant feature, or suspended tenant |
| `404` | Resource not found (also returned on cross-tenant lookups to avoid enumeration) |
| `409` | Conflict (duplicate phone/username, already-revoked/rotated key) |
| `413` | Upload exceeds configured maximum size |
| `429` | Rate limit exceeded (`Retry-After` header where applicable) |
| `503` | MongoDB connection unavailable |

---

## 8. Local Setup & Environment Variable Checklist

### Local Backend Startup
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
Interactive OpenAPI docs: `http://127.0.0.1:8000/docs` and `http://127.0.0.1:8000/redoc`.

### Local Frontend Startup
```powershell
cd frontend
npm install
npm run dev
```

### Backend Tests & Frontend Build
```powershell
# Backend regression suite (from repo root)
& "backend\.venv\Scripts\python.exe" -B -m unittest discover -s backend\tests -p "test_*.py" -q

# Frontend production build
cd frontend; npm run build
```

### Environment Variable Checklist (names only — never commit values)

| Variable | Required in Prod | Default / Notes |
|---|---|---|
| `APP_ENV` | Yes | `development`; set to `production` to enforce strict guards |
| `SECRET_KEY` | **Yes** (≥32 chars) | Ephemeral per-process secret in dev; startup fails in prod if short/missing |
| `ALGORITHM` | No | `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Yes | Code default `60` (verify `.env` is not overriding to `43200`) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | No | `30` |
| `MONGODB_URI` | **Yes** | MongoDB Atlas connection string |
| `MONGODB_DB_NAME` | No | `confab_db` |
| `CORS_ORIGINS` | Yes | Comma-separated allowed origins (never `*` with credentials) |
| `UPLOAD_DIR` | No | `uploads` |
| `SMS_PROVIDER` | **Yes** (non-`mock`) | `mock` rejected when `APP_ENV=production` |
| `ALLOW_DEBUG_OTP` | No | Forced `False` in production |
| `DEMO_OTP` | No | Forced empty in production |
| `OTP_MAX_ATTEMPTS` | No | `5` |
| `OTP_TTL_MINUTES` | No | `10` |
| `STUN_SERVERS` | No | Google STUN defaults |
| `MEETING_ALLOW_NOTIFY_ALL` | No | `False` |
| `MEETING_NOTIFY_FANOUT_LIMIT` | No | `100` |
| `TRUSTED_PROXY_HEADERS` | No | `False` (enable only behind a trusted reverse proxy) |
| `WEBHOOK_ENCRYPTION_KEY` | Recommended | Dedicated key for webhook `secret_ciphertext` (falls back to `SECRET_KEY`) |
| `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` | Optional | Required only for initial platform admin bootstrap |

---

## 9. Known Limitations, Out-of-Scope Phase 4 Assessment & Security Follow-Ups

### Remaining Open Follow-Ups
- **Legacy global unique indexes:** Execute `docs/phase1_index_migration_plan.md` during a maintenance window before onboarding tenants with overlapping usernames, phones, or meeting codes.
- **Multi-worker scaling:** Rate limiting (`rate_limit.py`, `api_keys.py`) and Socket.IO room state are process-local in memory; add Redis before running multiple replicas.
- **Webhook hardening:** Add a `("status", 1), ("lease_expires_at", 1)` index for expired-lease recovery; consider an egress proxy or IP-pinning transport for full DNS-rebinding elimination; set `WEBHOOK_ENCRYPTION_KEY` explicitly in production so `SECRET_KEY` rotation does not invalidate stored secrets.
- **Deferred `/api/v1` features:** Voice/document uploads (available on `/api/uploads/*` with end-user JWT), message attachments on `v1_send_message`, reactions/replies/pinning, polls, contact categories, and meeting chat REST endpoints remain on `/api/*`.
- **Minor cleanup:** Unused `HardenedUploadsStaticFiles` class in `backend/app/main.py`; `v1_download_upload` usage logging; non-atomic replacement insert in `rotate_api_key`.

### Out-of-Scope Phase 4 (Billing) Footprint & Coupling
Phase 4 billing (`backend/app/api/billing.py`, `core/billing.py`, `schemas/billing.py`, `frontend/src/pages/TenantBillingPage.jsx`, `PlatformBillingPage.jsx`, `test_phase4_billing_scalability.py`) is **outside the original assignment**.
- **Coupling level: Very Low.** Zero core, developer, `/api/v1`, or Socket.IO modules import billing or call `enforce_quota`.
- **Only 4 touchpoints** exist outside the billing files: `backend/app/main.py:22,138`, `backend/app/database/mongodb.py:101-102,191-202`, and `frontend/src/App.jsx:16-17,91-105`. It can be cleanly removed or disabled later without affecting the core API conversion.
