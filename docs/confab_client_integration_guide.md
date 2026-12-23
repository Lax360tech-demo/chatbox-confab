# Confab API — Client Integration Guide

Step-by-step guide for external engineering teams integrating Confab chat, meetings, media uploads, Socket.IO real-time messaging, and webhooks.

> **Base URL Placeholder:** `YOUR_CONFAB_BASE_URL` (e.g., `https://api.example.com`)
> **API Key Placeholder:** `YOUR_CONFAB_API_KEY` (prefix `cfb_test_...` for dev, `cfb_live_...` for prod)
> **Interactive OpenAPI Spec:** `YOUR_CONFAB_BASE_URL/docs` · `YOUR_CONFAB_BASE_URL/redoc` · `YOUR_CONFAB_BASE_URL/openapi.json`

---

## 1. Authentication Model

| Surface | Header / Mechanism | Who Calls It |
|---|---|---|
| Versioned REST API (`/api/v1/*`) | `X-Confab-API-Key: YOUR_CONFAB_API_KEY` | Your backend server **only** (never browsers) |
| Developer Portal (`/api/developer/*`) | `Authorization: Bearer <tenant_admin_jwt>` | Tenant admin / platform admin UI |
| Legacy App API (`/api/*`) | `Authorization: Bearer <user_access_jwt>` | End-user clients |
| Socket.IO (`/socket.io`) | `auth: { token: <socket_token> }` | Browser/mobile clients using short-lived token from `POST /api/v1/realtime/tokens` |

> **Security Rule:** Never expose `YOUR_CONFAB_API_KEY` in frontend JavaScript, mobile apps, URLs, or Git repositories.

---

## 2. cURL Examples

### 2.1 Retrieve Users & Conversations
```bash
curl -sS "YOUR_CONFAB_BASE_URL/api/v1/users?limit=25" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY"

curl -sS "YOUR_CONFAB_BASE_URL/api/v1/conversations?limit=25" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY"
```

### 2.2 Create Conversation & Send Message
```bash
curl -sS -X POST "YOUR_CONFAB_BASE_URL/api/v1/conversations" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"participant_ids":["USER_ID_1","USER_ID_2"]}'

curl -sS -X POST "YOUR_CONFAB_BASE_URL/api/v1/conversations/CONVERSATION_ID/messages" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"sender_id":"USER_ID_1","content":"Hello from Confab API","message_type":"text"}'
```

### 2.3 Upload & Download Authorized Media
```bash
# Upload image/video/avatar (scope: messages:write)
curl -sS -X POST "YOUR_CONFAB_BASE_URL/api/v1/uploads" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY" \
  -F "category=media" \
  -F "owner_id=USER_ID_1" \
  -F "file=@./sample.png"

# Download (scope: messages:read; cross-tenant requests return 404)
curl -sS "YOUR_CONFAB_BASE_URL/api/v1/uploads/media/UPLOADED_FILENAME" \
  -H "X-Confab-API-Key: YOUR_CONFAB_API_KEY" \
  --output downloaded.png
```

### 2.4 Register a Webhook (Tenant Admin JWT)
```bash
curl -sS -X POST "YOUR_CONFAB_BASE_URL/api/developer/webhooks" \
  -H "Authorization: Bearer YOUR_TENANT_ADMIN_JWT" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://your-service.example.com/webhooks/confab","events":["message.created","conversation.created"]}'
```

---

## 3. Python Example (`httpx`)

```python
import os
import httpx

BASE_URL = os.environ["YOUR_CONFAB_BASE_URL"].rstrip("/")
API_KEY = os.environ["YOUR_CONFAB_API_KEY"]
HEADERS = {"X-Confab-API-Key": API_KEY}

with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=10.0) as client:
    # 1. List users in tenant YOUR_TENANT_ID (resolved server-side from the API key)
    users = client.get("/api/v1/users", params={"limit": 10})
    users.raise_for_status()
    print("Users:", users.json()["count"])

    # 2. Mint a short-lived Socket.IO token for one end user
    user_id = users.json()["users"][0]["id"]
    tok = client.post("/api/v1/realtime/tokens", json={"user_id": user_id, "ttl_seconds": 300})
    tok.raise_for_status()
    print("Socket token TTL:", tok.json()["expires_in_seconds"])
```

---

## 4. Node.js Example (`fetch`)

```js
const BASE_URL = process.env.YOUR_CONFAB_BASE_URL.replace(/\/$/, "");
const API_KEY = process.env.YOUR_CONFAB_API_KEY;

async function main() {
  const headers = {
    "X-Confab-API-Key": API_KEY,
    "Content-Type": "application/json",
  };

  const res = await fetch(`${BASE_URL}/api/v1/conversations?limit=10`, { headers });
  if (!res.ok) throw new Error(`Confab API error: ${res.status} ${await res.text()}`);
  const data = await res.json();
  console.log("Conversations:", data.count);

  const tokRes = await fetch(`${BASE_URL}/api/v1/realtime/tokens`, {
    method: "POST",
    headers,
    body: JSON.stringify({ user_id: "USER_ID_1", ttl_seconds: 300 }),
  });
  if (!tokRes.ok) throw new Error(`Token error: ${tokRes.status}`);
  const { socket_token, expires_in_seconds } = await tokRes.json();
  console.log("Socket token issued for seconds:", expires_in_seconds);
  return socket_token;
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
```

---

## 5. Socket.IO Real-Time Integration Flow

1. Your **backend** calls `POST /api/v1/realtime/tokens` with `X-Confab-API-Key` and `{"user_id": "<id>", "ttl_seconds": 300}` (60–900s).
2. Return `socket_token` to your **frontend** client over HTTPS.
3. Frontend connects to `/socket.io` with `auth: { token: socket_token }`.
4. Server validates JWT signature, expiration, `token_version` (revocation), and active tenant status, then joins personal room `user:{user_id}`.
5. **Implemented events:**
   - Incoming message: `receive_message`
   - Sidebar/unread update: `conversation_update`
   - Delivery ack: `message_delivered`
   - Presence: `user_status`
   - Outgoing client events: `join_conversation`, `typing_start`, `typing_stop`, `mark_delivered`
   - Meeting/WebRTC signaling: `meeting_join`, `meeting_signal`, `meeting_media_state`, `meeting_host_action`
6. **Reconnection & auth failure:** On `connect_error` (expired/revoked token), request a fresh `socket_token` from your backend and reconnect with exponential backoff.

```js
import { io } from "socket.io-client";

const socket = io("YOUR_CONFAB_BASE_URL", {
  auth: { token: socketToken },
  reconnection: true,
  reconnectionAttempts: 5,
});

socket.on("receive_message", (msg) => console.log("Message:", msg));
socket.on("conversation_update", (evt) => console.log("Update:", evt));
socket.on("connect_error", (err) => {
  console.warn("Socket auth/connection failed; refresh token before retrying:", err.message);
});
```

---

## 6. Webhook Verification (Client Side)

Every delivery includes:
- `X-Confab-Signature: t=<unix_ts>,v1=<hex_digest>`
- `X-Confab-Event: <event_type>` (`message.created`, `conversation.created`, `user.created`, `user.updated`, `contact.created`, `contact.deleted`)
- `X-Confab-Delivery-Id: <idempotency_key>`

### Python Verification Example
```python
import hashlib, hmac, time

def verify_confab_webhook(secret: str, header: str, raw_body: bytes, tolerance_seconds: int = 300) -> bool:
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    ts_str, sig = parts.get("t", ""), parts.get("v1", "")
    if not ts_str.isdigit() or not sig:
        return False
    if abs(int(time.time()) - int(ts_str)) > tolerance_seconds:
        return False
    signed = f"{ts_str}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
```

### Node.js Verification Example
```js
import crypto from "node:crypto";

export function verifyConfabWebhook(secret, header, rawBodyBuffer, toleranceSeconds = 300) {
  const parts = Object.fromEntries(
    (header || "").split(",").filter((s) => s.includes("=")).map((s) => s.split("=", 2))
  );
  const tsStr = parts.t || "";
  const sig = parts.v1 || "";
  if (!/^\d+$/.test(tsStr) || !/^[0-9a-fA-F]{64}$/.test(sig)) return false;
  const ts = Number(tsStr);
  if (Math.abs(Math.floor(Date.now() / 1000) - ts) > toleranceSeconds) return false;
  const payload = Buffer.concat([Buffer.from(`${ts}.`, "utf8"), rawBodyBuffer]);
  const expected = crypto.createHmac("sha256", secret).update(payload).digest("hex");
  const a = Buffer.from(expected, "hex");
  const b = Buffer.from(sig, "hex");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}
```
> **Operational Note:** Deliveries use `follow_redirects=False`, a `5.0s` timeout, atomic 60s worker leases, exponential backoff (`5s→3600s`), and dead-letter after `5` attempts. A narrow DNS-rebinding TOCTOU window exists because `httpx` resolves DNS separately at connect time; use an egress proxy or IP-pinning transport for strict high-security environments.
