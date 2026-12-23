# Confab API v1 — Developer Documentation

Welcome to the **Confab API & Developer Platform**. Confab API provides secure, multi-tenant chat infrastructure over versioned REST APIs (`/api/v1/*`) and Socket.IO real-time messaging.

> **Interactive OpenAPI Docs:** Available at `/docs` (Swagger UI) and `/redoc` on any running Confab backend.

---

## 1. Authentication

Server-to-server requests to `/api/v1/*` authenticate using your tenant API key via the `X-Confab-API-Key` header:

```http
X-Confab-API-Key: cfb_live_xxxxxxxxxxxxxxxx
```

- **Key prefixes:**
  - `cfb_test_...` — Development keys
  - `cfb_live_...` — Production keys
- **Storage:** Only SHA-256 hashes are stored in MongoDB. The plaintext secret is returned **once** upon creation or rotation.
- **Separation:** API keys **cannot** substitute for end-user JWTs on standard app routes (`/api/auth/*`, `/api/conversations/*`, `/api/developer/*`). Never expose server API keys in frontend/browser code.

---

## 2. API Key Lifecycle (`/api/developer/keys`)

Authenticated with a **`tenant_admin`** or **`platform_admin`** user JWT (`Authorization: Bearer <jwt>`):

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/developer/scopes` | List supported API key scopes |
| `POST` | `/api/developer/keys` | Create API key (returns `secret` once) |
| `GET` | `/api/developer/keys` | List tenant API key metadata |
| `GET` | `/api/developer/keys/{key_id}` | Get single API key metadata |
| `POST` | `/api/developer/keys/{key_id}/rotate` | Atomically revoke and issue replacement key |
| `DELETE` | `/api/developer/keys/{key_id}` | Revoke API key immediately |
| `GET` | `/api/developer/keys/{key_id}/audit` | View lifecycle audit log |
| `GET` | `/api/developer/usage?hours=24` | Aggregated API usage statistics |

---

## 3. API Scopes

| Scope | Permission |
|---|---|
| `users:read` | List, search, and retrieve users in the authenticated tenant |
| `users:write` | Provision and update permitted user profiles |
| `conversations:read` | List and retrieve tenant conversations |
| `conversations:write` | Create private conversations between tenant users |
| `messages:read` | Read paginated message history |
| `messages:write` | Send messages on behalf of verified conversation members |
| `contacts:read` | List contacts for tenant users |
| `contacts:write` | Add and remove contacts for tenant users |
| `webhooks:read` | List supported webhook event types |
| `webhooks:write` | Manage webhook subscriptions |
| `realtime:token` | Issue short-lived end-user Socket.IO JWT tokens |
| `usage:read` | Read tenant API usage statistics |

---

## 4. Versioned REST API (`/api/v1`)

### Users
- `POST /api/v1/users` (`users:write`) — Provision a user in the API key's tenant.
- `GET /api/v1/users?q=&limit=25` (`users:read`) — List/search tenant users (`limit` 1–100).
- `GET /api/v1/users/{user_id}` (`users:read`) — Retrieve a user (404 on cross-tenant ID).
- `PATCH /api/v1/users/{user_id}` (`users:write`) — Update `full_name`, `about`, `signature_emoji`, `profile_picture`.

### Conversations
- `POST /api/v1/conversations` (`conversations:write`) — Body: `{"participant_ids": ["<u1>", "<u2>"]}`. Returns `201` when created, `200` when returning an existing private conversation. Respects the `private_messaging` tenant feature flag.
- `GET /api/v1/conversations?participant_id=&limit=25` (`conversations:read`).
- `GET /api/v1/conversations/{conversation_id}` (`conversations:read`).

### Messages & Receipts
- `POST /api/v1/conversations/{conversation_id}/messages` (`messages:write`) — Body: `{"sender_id": "<u1>", "content": "Hello", "message_type": "text"}`. Applies sender avatar privacy filtering, populates online `delivered_to`, un-deletes conversation for participants, emits `receive_message` / `conversation_update` / `message_delivered`, and dispatches `message.created` webhooks. *(Note: `attachment` is currently `None` on `v1_send_message`; use `POST /api/v1/uploads` for API-key media/avatar uploads, or `/api/uploads/*` with end-user JWT for voice/document uploads.)*
- `GET /api/v1/conversations/{conversation_id}/messages?limit=50&before=<ISO8601>&q=` (`messages:read`). Filters out deleted and expired disappearing messages.
- `PATCH /api/v1/conversations/{conversation_id}/messages/{message_id}` (`messages:write`) — Sender-only message edit (`{"sender_id": "<u1>", "content": "..."}`).
- `DELETE /api/v1/conversations/{conversation_id}/messages/{message_id}` (`messages:write`) — Sender-only delete for everyone (`{"sender_id": "<u1>"}`).
- `POST /api/v1/conversations/{conversation_id}/read` (`messages:write`) — Mark messages read (`{"user_id": "<u2>"}`).
- `POST /api/v1/conversations/{conversation_id}/delivered` (`messages:write`) — Mark messages delivered (`{"user_id": "<u2>"}`).

### Groups
- `POST /api/v1/groups` (`conversations:write`) — Create group conversation (`group_name`, `creator_id`, `member_ids`, `description`). Respects `group_messaging` tenant feature flag.
- `GET /api/v1/groups?limit=25` (`conversations:read`) — List groups in the authenticated tenant.

### Uploads (Tenant-Scoped API Key Media/Avatar Uploads)
- `POST /api/v1/uploads` (`messages:write`) — `multipart/form-data` with `file`, `category` (`media` or `avatars`), and `owner_id`. Reuses core magic-byte inspection, extension allowlists, safe server-side filenames, and size limits (`MAX_PROFILE_SIZE`, `MAX_MEDIA_SIZE`).
- `GET /api/v1/uploads/{category}/{filename}` (`messages:read`) — Authenticated, tenant-scoped file download with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. *(Voice/document uploads remain on `/api/uploads/*` with end-user JWT.)*

### Meetings
- `POST /api/v1/meetings` (`conversations:write`) — Create meeting (`host_id`, `title`, `invited_user_ids`). Validates, canonicalizes, and deduplicates every invited user within the authenticated tenant before creation. Respects `meetings` tenant feature flag.
- `GET /api/v1/meetings/{code}` (`conversations:read`) — Retrieve meeting details (`404` on cross-tenant code).

### Contacts
- `POST /api/v1/users/{user_id}/contacts` (`contacts:write`) — Blocks self-add (`400`) and duplicates (`409`).
- `GET /api/v1/users/{user_id}/contacts` (`contacts:read`).
- `DELETE /api/v1/users/{user_id}/contacts/{contact_id}` (`contacts:write`).

### Usage & Webhooks
- `GET /api/v1/usage?hours=24` (`usage:read`).
- `GET /api/v1/webhooks/events` (`webhooks:read`).

---

## 5. Real-Time Socket.IO Integration

Never send a server API key to a browser. Instead, call:

```http
POST /api/v1/realtime/tokens
X-Confab-API-Key: cfb_live_YOUR_KEY
Content-Type: application/json

{ "user_id": "<tenant_user_id>", "ttl_seconds": 300 }
```

Pass the returned `socket_token` (60–900s lifetime) to `socket.io-client`:

```js
import { io } from "socket.io-client";
const socket = io("https://<your-confab-host>", {
  auth: { token: socketToken },
});
```

---

## 6. Webhooks

Supported event types:
`message.created`, `conversation.created`, `user.created`, `user.updated`, `contact.created`, `contact.deleted`.

Manage endpoints via:
- `POST /api/developer/webhooks` (returns `signing_secret` once)
- `GET /api/developer/webhooks`
- `DELETE /api/developer/webhooks/{webhook_id}`
- `GET /api/developer/webhooks/{webhook_id}/deliveries`

Webhook deliveries are queued in `db.webhook_jobs` and claimed atomically (`find_one_and_update` with a 60s lease in `lease_expires_at` / `claimed_by`) by the background worker loop, allowing expired/crashed worker leases to recover automatically. Retries use exponential backoff (`5s→3600s`, `DEFAULT_MAX_RETRIES=5`) before dead-lettering. Signing secrets are stored encrypted (`secret_ciphertext`, Encrypt-then-MAC using `WEBHOOK_ENCRYPTION_KEY` or `SECRET_KEY`) and never exposed after creation.

Outbound HTTP headers:
- `X-Confab-Signature: t=<unix_ts>,v1=<hex_digest>` (HMAC-SHA256; verify with constant-time comparison and a 300s replay window)
- `X-Confab-Event: <event_type>`
- `X-Confab-Delivery-Id: <idempotency_key>`

> **Note:** In non-production environments (`APP_ENV != production`), private/HTTP URLs are allowed for local testing; in production, HTTPS-only and non-blocking async DNS SSRF validation (`asyncio.to_thread`) block private, loopback, link-local, reserved, multicast, unspecified, and IPv4-mapped IPv6 targets. Redirects are disabled (`follow_redirects=False`) with a `5.0s` timeout. Because `httpx.AsyncClient` resolves DNS separately at connect time, a narrow DNS-rebinding TOCTOU window remains without a custom IP-pinning transport or egress proxy.

---

## 7. Rate Limits & Errors

- **Per-key default:** 120 requests/minute (configurable per key).
- **Per-tenant default:** 600 requests/minute.
- Exceeding limits returns `429 Too Many Requests` with `Retry-After`.
- **Architecture Note:** Current rate limiting is process-local in memory. For multi-worker/replica deployments, migrate the backing store to Redis.

| Status | Meaning |
|---|---|
| `400` | Validation or malformed input error |
| `401` | Missing, invalid, expired, or revoked API key |
| `403` | Missing scope, insufficient role, or suspended tenant |
| `404` | Resource not found (also returned on cross-tenant lookups) |
| `409` | Conflict (duplicate phone/username or already-rotated key) |
| `429` | Rate limit exceeded |

---

## 8. Integration Examples

### cURL
```bash
curl -X POST https://<your-confab-host>/api/v1/conversations/<conv_id>/messages \
  -H "X-Confab-API-Key: cfb_test_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"sender_id":"<user_id>","content":"Hello from Confab API!","message_type":"text"}'
```

### Python (`httpx`)
```python
import httpx

headers = {"X-Confab-API-Key": "cfb_test_YOUR_KEY"}
r = httpx.get("https://<your-confab-host>/api/v1/users", headers=headers)
r.raise_for_status()
print(r.json())
```

### JavaScript / Node.js
```js
const res = await fetch("https://<your-confab-host>/api/v1/users", {
  headers: { "X-Confab-API-Key": process.env.CONFAB_API_KEY },
});
const data = await res.json();
console.log(data);
```
