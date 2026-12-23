# Confab API — Deployment Preparation Checklist (Vercel & Render)

> **Preparation Only:** This checklist does **not** authorize or perform a production deployment, database migration, or secret modification.

---

## 1. Backend Deployment Preparation (Render)
- **Root Directory:** `backend`
- **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (wraps FastAPI + Socket.IO via `combined_asgi_app`)
- **Health Check Path:** `/api/health` (returns `status: "ok"` when MongoDB Atlas ping succeeds, `status: "degraded"` otherwise)
- **Worker Count:** Run **1 worker** until Redis is added for distributed rate limiting and Socket.IO room state.
- **Persistent Disk / Storage:** Local `UPLOAD_DIR` is ephemeral on Render restarts; configure persistent storage or object storage for production file persistence.

## 2. Frontend Deployment Preparation (Vercel)
- **Root Directory:** `frontend`
- **Build Command:** `npm run build`
- **Output Directory:** `dist`
- **API Base URL:** Configure frontend API base URL to point to the Render backend HTTPS URL.
- **CORS:** Ensure the exact Vercel production origin is included in `CORS_ORIGINS` (never use `*` with `allow_credentials=True`).

## 3. Environment-Variable Checklist (Names Only — No Values)

| Variable | Platform | Required | Purpose |
|---|---|---|---|
| `APP_ENV` | Render | **Yes** | Set to `production` to enforce secret, SMS, and SSRF guards |
| `SECRET_KEY` | Render | **Yes** (≥32 chars) | JWT signing & fallback key derivation; startup fails if short/missing |
| `ALGORITHM` | Render | No | JWT algorithm (default `HS256`) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Render | **Yes** | Set to `60` (verify not overridden to `43200`) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Render | No | Default `30` |
| `MONGODB_URI` | Render | **Yes** | MongoDB Atlas connection string |
| `MONGODB_DB_NAME` | Render | No | Default `confab_db` |
| `CORS_ORIGINS` | Render | **Yes** | Comma-separated allowed frontend origins |
| `UPLOAD_DIR` | Render | No | Local upload storage path (default `uploads`) |
| `SMS_PROVIDER` | Render | **Yes** (non-`mock`) | `mock` rejected when `APP_ENV=production` |
| `ALLOW_DEBUG_OTP` | Render | No | Forced `False` in production |
| `DEMO_OTP` | Render | No | Forced empty in production |
| `OTP_MAX_ATTEMPTS` | Render | No | Default `5` |
| `OTP_TTL_MINUTES` | Render | No | Default `10` |
| `STUN_SERVERS` | Render | No | Comma-separated STUN URLs for WebRTC |
| `TRUSTED_PROXY_HEADERS` | Render | No | Enable `True` only behind trusted reverse proxy |
| `WEBHOOK_ENCRYPTION_KEY` | Render | Recommended | Dedicated key for webhook `secret_ciphertext` (avoids coupling to `SECRET_KEY`) |
| `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` | Render | Optional | Initial platform admin bootstrap only |
| `MEETING_ALLOW_NOTIFY_ALL` | Render | No | Default `False` |
| `MEETING_NOTIFY_FANOUT_LIMIT` | Render | No | Default `100` |

## 4. Production Prerequisites & Known Follow-Ups

1. **Phase 1 MongoDB Index Migration ([phase1_index_migration_plan.md](file:///c:/Users/Admin/Documents/Projects/Confab/docs/phase1_index_migration_plan.md)):**
   - Complete a MongoDB Atlas snapshot backup.
   - Run `POST /api/tenants/migration/dry-run` and verify `truncated == false` and `total_skipped_ambiguous == 0`.
   - Execute data migration and verify a second dry-run returns `total_candidates == 0`.
   - During a maintenance window, drop the 5 legacy single-tenant unique indexes (`users.phone_number_1`, `users.username_1`, `contacts.owner_id_1_phone_number_1`, `meetings.code_1`, `categories.user_id_1_category_name_1`).
2. **Redis (before multi-worker scaling):** Required to replace process-local rate limiting (`rate_limit.py`, `api_keys.py`) and Socket.IO room state.
3. **Webhook hardening:** Add a MongoDB index on `webhook_jobs (status, lease_expires_at)` for fast expired-lease recovery; set `WEBHOOK_ENCRYPTION_KEY`; consider an egress proxy or IP-pinning transport for strict DNS-rebinding elimination.
4. **Token expiry:** Confirm `ACCESS_TOKEN_EXPIRE_MINUTES=60` in production (local `.env` override noted earlier; untouched).
5. **Monitoring & Logging:** Alert on `/api/health` non-`ok` responses, elevated `401`/`403`/`429`/`5xx` rates, and `dead_letter` webhook jobs. Never log JWTs, API keys, OTPs, or webhook secrets.
6. **Rollback Preparation:**
   - Retain the previous Render & Vercel deployments for instant rollback.
   - Keep the MongoDB Atlas snapshot from before any index/data migration.
   - Do not drop compound tenant-scoped indexes after multi-tenant records exist.
