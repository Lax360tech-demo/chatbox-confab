import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from app.database.mongodb import get_database
from app.core.config import settings
from app.core.tenant import DEFAULT_TENANT_ID, tenant_query

logger = logging.getLogger("lax360.otp")


class OTPService:
    @staticmethod
    def generate_otp() -> str:
        if not settings.IS_PRODUCTION and settings.SMS_PROVIDER == "mock" and settings.DEMO_OTP:
            return settings.DEMO_OTP
        return f"{secrets.randbelow(900000) + 100000}"

    @staticmethod
    async def send_otp(phone_number: str, *, tenant_id: str = DEFAULT_TENANT_ID) -> dict:
        if settings.IS_PRODUCTION and settings.SMS_PROVIDER == "mock":
            raise RuntimeError("SMS_PROVIDER='mock' is not allowed in production.")
        db = get_database()
        tid = str(tenant_id or DEFAULT_TENANT_ID).strip().lower()
        otp_code = OTPService.generate_otp()
        now = datetime.now(timezone.utc)
        ttl_minutes = max(1, int(getattr(settings, "OTP_TTL_MINUTES", 10)))
        expires_at = now + timedelta(minutes=ttl_minutes)

        # Store or reset OTP record atomically scoped to tenant
        await db.otps.update_one(
            {"phone_number": phone_number, "tenant_id": tid},
            {
                "$set": {
                    "tenant_id": tid,
                    "otp_code": otp_code,
                    "created_at": now,
                    "expires_at": expires_at,
                    "verified": False,
                    "verified_at": None,
                    "used": False,
                    "used_at": None,
                    "attempts": 0,
                }
            },
            upsert=True,
        )

        # Never log plaintext OTP codes.
        logger.info("OTP generated and stored (expires in %d minutes)", ttl_minutes)

        expose_debug = (
            not settings.IS_PRODUCTION
            and settings.SMS_PROVIDER == "mock"
            and bool(getattr(settings, "ALLOW_DEBUG_OTP", False))
        )
        return {
            "success": True,
            "message": f"Verification code sent to {phone_number}",
            "expires_in_seconds": ttl_minutes * 60,
            "debug_otp": otp_code if expose_debug else None,
        }

    @staticmethod
    async def verify_otp(phone_number: str, otp_code: str, *, tenant_id: str = DEFAULT_TENANT_ID) -> bool:
        if not isinstance(otp_code, str) or not otp_code.strip():
            return False
        candidate = otp_code.strip()
        tid = str(tenant_id or DEFAULT_TENANT_ID).strip().lower()
        max_attempts = max(1, int(getattr(settings, "OTP_MAX_ATTEMPTS", 5)))
        db = get_database()
        record = await db.otps.find_one(tenant_query(tid, {"phone_number": phone_number}))
        if not isinstance(record, dict):
            return False
        if record.get("used") is True or record.get("verified") is True:
            return False

        now = datetime.now(timezone.utc)
        record_expiry = record.get("expires_at")
        if not isinstance(record_expiry, datetime):
            return False
        if record_expiry.tzinfo is None:
            record_expiry = record_expiry.replace(tzinfo=timezone.utc)
        if now >= record_expiry:
            return False

        attempts = record.get("attempts", 0)
        if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts >= max_attempts:
            return False

        stored_code = str(record.get("otp_code") or "")
        if not stored_code or not hmac.compare_digest(stored_code, candidate):
            # Bounded atomic increment prevents concurrent guesses from bypassing the cap.
            await db.otps.update_one(
                tenant_query(
                    tid,
                    {
                        "phone_number": phone_number,
                        "used": {"$ne": True},
                        "verified": {"$ne": True},
                        "attempts": {"$lt": max_attempts},
                    },
                ),
                {"$inc": {"attempts": 1}},
            )
            return False

        # Conditional atomic mark-verified ensures only one concurrent request succeeds.
        updated = await db.otps.find_one_and_update(
            tenant_query(
                tid,
                {
                    "phone_number": phone_number,
                    "otp_code": stored_code,
                    "used": {"$ne": True},
                    "verified": {"$ne": True},
                    "attempts": {"$lt": max_attempts},
                    "expires_at": {"$gt": now},
                },
            ),
            {"$set": {"verified": True, "verified_at": now}},
        )
        return updated is not None

    @staticmethod
    async def consume_verified_otp(phone_number: str, *, tenant_id: str = DEFAULT_TENANT_ID) -> bool:
        """Atomically consume a verified, unused, unexpired OTP (single-use, tenant-scoped)."""
        now = datetime.now(timezone.utc)
        tid = str(tenant_id or DEFAULT_TENANT_ID).strip().lower()
        db = get_database()
        updated = await db.otps.find_one_and_update(
            tenant_query(
                tid,
                {
                    "phone_number": phone_number,
                    "verified": True,
                    "used": {"$ne": True},
                    "expires_at": {"$gt": now},
                },
            ),
            {"$set": {"used": True, "used_at": now}},
        )
        return updated is not None
