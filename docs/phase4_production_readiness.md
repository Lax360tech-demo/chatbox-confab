# Confab Phase 4 — Production Readiness & Operations Guide

## 1. Environment Variables
Configure in your deployment platform (Render / Vercel). **Never commit `.env` files or secrets.**

| Variable | Purpose | Production Requirement |
|---|---|---|
| `APP_ENV` | Runtime mode | `production` |
| `SECRET_KEY` | JWT signing key | ≥ 32 random chars (enforced at startup) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access token lifetime | `60` (update from legacy `43200`) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh token lifetime | `30` |
| `SMS_PROVIDER` | OTP delivery provider | Non-`mock` provider required in prod |
| `MONGODB_URI` | MongoDB Atlas connection string | TLS enabled |
| `CORS_ORIGINS` | Exact allowed origins | No `*` wildcard |
| `TRUSTED_PROXY_HEADERS` | Read `X-Forwarded-For` | `false` unless proxy overwrites header |
| `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` | One-time platform admin bootstrap | Empty after bootstrap completes |
| `RAZORPAY_KEY_ID` | Razorpay API key ID | Required for live checkout |
| `RAZORPAY_KEY_SECRET` | Razorpay API key secret | Required for live signature verification |
| `RAZORPAY_WEBHOOK_SECRET` | Razorpay webhook HMAC secret | Required for `/api/billing/webhooks/razorpay` |
| `REDIS_URL` | Optional shared store URL | Required only when scaling > 1 worker |

## 2. Scaling & Distributed Infrastructure Limitations
- **Current rate limiter:** Process-local sliding window (`InMemoryRateLimitBackend`). Multi-worker/replica deployments require wiring a Redis client behind `RateLimitBackend` (`backend/app/core/rate_limit_backend.py`).
- **Socket.IO coordination:** In-memory `connected_users`, `sid_to_user`, `sid_to_tenant`, `meeting_rooms` require a Redis pub/sub adapter (`AsyncRedisManager`) before running > 1 backend replica.
- **Usage counters:** Point-in-time MongoDB aggregations in `get_tenant_quota_snapshot()` are eventually consistent; for high-volume API traffic, mirror monthly request counters in Redis.
- **Webhook delivery:** `backend/app/core/webhook_dispatcher.py` provides durable `db.webhook_jobs`, exponential backoff, dead-lettering, HMAC signing, disabled redirects, and SSRF validation. Run a dedicated background worker process in production to drain `status in ("pending", "retrying")`.

## 3. Payment Provider Setup (Razorpay)
1. Configure `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` in Render.
2. Register webhook endpoint: `https://<api-host>/api/billing/webhooks/razorpay`.
3. Subscribe to `payment.captured` and `payment.failed`.
4. All signatures are verified with constant-time HMAC-SHA256; duplicate events are deduplicated via unique `db.billing_webhook_events.event_id`.
5. Without live keys, checkout operates strictly in **test mode** (`mode: "test_mode"`) and never fabricates live charges.

## 4. Database Indexes & Pending Phase 1 Migration
- All Phase 1–4 indexes are **additive** in `backend/app/database/mongodb.py`.
- **Mandatory before onboarding overlapping multi-tenant identifiers:** Execute [phase1_index_migration_plan.md](file:///c:/Users/Admin/Documents/Projects/Confab/docs/phase1_index_migration_plan.md) during a maintenance window after a full Atlas snapshot and verified dry-run migration.

## 5. Health Check, Monitoring & Incident Response
- **Health endpoint:** `GET /api/health` (verifies MongoDB ping).
- **Backup & Recovery:** Enable MongoDB Atlas automated daily snapshots + point-in-time recovery. Test quarterly restores.
- **Logs:** Structured logs exclude secrets, passwords, OTPs, API keys, and payment signatures.
- **Incident Response:**
  - Compromised API key → `DELETE /api/developer/keys/{key_id}` (immediate revocation).
  - Compromised user session → `POST /api/auth/logout` or reset password (increments `token_version`).
  - Compromised tenant → `PATCH /api/tenants/{tenant_id}/status` with `{"status": "suspended"}` (blocks HTTP/API/Socket.IO and disconnects active SIDs).
  - Compromised webhook secret → Delete and recreate webhook.

## 6. Deployment Checklist (Do NOT Deploy Until Reviewed)
- [ ] Update `ACCESS_TOKEN_EXPIRE_MINUTES=60` and `REFRESH_TOKEN_EXPIRE_DAYS=30` in production env.
- [ ] Complete MongoDB Atlas snapshot & Phase 1 dry-run migration.
- [ ] Execute Phase 1 index migration plan before onboarding non-default tenants with overlapping identifiers.
- [ ] Configure Razorpay live keys & webhook secret (if enabling live billing).
- [ ] Configure Redis & multi-worker Socket.IO adapter (if scaling beyond 1 worker).
- [ ] Confirm `ALLOW_DEBUG_OTP=false`, `SMS_PROVIDER != mock`, `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` cleared after bootstrap.
- [ ] Run full backend regression suite + `vite build`.
