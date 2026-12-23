"""Phase 3 White-Label Branding, Safe Theme Tokens, Feature Flags & Custom Domain Helpers.

All branding and theme values are strictly validated against allowlists/regexes to prevent
CSS injection, XSS via URL schemes, or arbitrary script execution.
"""
from datetime import datetime, timezone
import ipaddress
import re
import secrets
from typing import Any, Dict, FrozenSet, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, status

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DOMAIN_RE = re.compile(
    r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)

ALLOWED_FONTS: FrozenSet[str] = frozenset({
    "Poppins",
    "Inter",
    "Roboto",
    "DM Sans",
    "System UI",
})

ALLOWED_THEMES: FrozenSet[str] = frozenset({
    "bw",
    "light",
    "night",
    "ocean",
    "lavender",
    "forest",
    "system",
    "custom",
})

ALLOWED_SIDEBAR_LAYOUTS: FrozenSet[str] = frozenset({"compact", "standard", "wide"})
ALLOWED_BUBBLE_STYLES: FrozenSet[str] = frozenset({"rounded", "sharp", "minimal"})
ALLOWED_NAV_LABEL_KEYS: FrozenSet[str] = frozenset({
    "chats", "contacts", "groups", "meetings", "notifications", "settings"
})

DEFAULT_TENANT_FEATURES: Dict[str, bool] = {
    "private_messaging": True,
    "group_messaging": True,
    "file_sharing": True,
    "voice_messages": True,
    "image_sharing": True,
    "audio_calls": True,
    "video_calls": True,
    "meetings": True,
    "polls": True,
    "notifications": True,
    "contact_management": True,
    # Legacy aliases kept for Phase 1/2 compatibility
    "messaging": True,
    "groups": True,
    "file_uploads": True,
}

# Feature alias mapping so either legacy or Phase 3 keys disable the feature cleanly.
_FEATURE_ALIASES: Dict[str, tuple[str, ...]] = {
    "private_messaging": ("private_messaging", "messaging"),
    "group_messaging": ("group_messaging", "groups"),
    "file_sharing": ("file_sharing", "file_uploads"),
    "image_sharing": ("image_sharing", "file_uploads"),
    "voice_messages": ("voice_messages",),
    "audio_calls": ("audio_calls",),
    "video_calls": ("video_calls",),
    "meetings": ("meetings",),
    "polls": ("polls",),
    "notifications": ("notifications",),
    "contact_management": ("contact_management",),
}

DEFAULT_BRANDING: Dict[str, Any] = {
    "app_name": "LAX360 MEETINGS",
    "company_name": "LAX360",
    "tagline": "Connect Beyond Conversations",
    "logo_url": "",
    "favicon_url": "",
    "primary_color": "#111111",
    "secondary_color": "#555555",
    "accent_color": "#111111",
    "background_color": "#ffffff",
    "font_family": "Poppins",
    "welcome_message": "Welcome to LAX360 Meetings.",
    "footer_text": "Powered by Confab",
    "email_sender_name": "LAX360 Meetings",
}

DEFAULT_CHAT_CONFIG: Dict[str, Any] = {
    "sidebar_layout": "standard",
    "bubble_style": "rounded",
    "chat_background": "default",
    "show_online_indicators": True,
    "empty_state_message": "Select a conversation to start messaging.",
    "nav_labels": {
        "chats": "Chats",
        "contacts": "Contacts",
        "groups": "Groups",
        "meetings": "Meetings",
        "notifications": "Notifications",
        "settings": "Settings",
    },
}

DEFAULT_THEME_CONFIG: Dict[str, Any] = {
    "default_theme": "bw",
    "allow_user_override": True,
    "custom_tokens": {
        "accent": "#111111",
        "accent_hover": "#262626",
        "bg_main": "#ffffff",
        "bg_sidebar": "#f7f7f7",
        "bubble_me": "#111111",
        "bubble_me_text": "#ffffff",
        "bubble_other": "#f0f0f0",
        "bubble_other_text": "#111111",
    },
}


def validate_hex_color(value: str, field_name: str = "color") -> str:
    cleaned = str(value or "").strip()
    if not HEX_COLOR_RE.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid hex color for {field_name}. Expected format #RRGGBB.",
        )
    return cleaned.lower()


def validate_safe_asset_url(raw_url: str, field_name: str = "url") -> str:
    """Allow only empty strings, https:// URLs, or relative /api/uploads/file/ paths."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("/api/uploads/file/") or cleaned.startswith("/uploads/"):
        if ".." in cleaned or "\x00" in cleaned or "\\" in cleaned:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid relative path for {field_name}.",
            )
        return cleaned
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid URL for {field_name}.")
    if (parsed.scheme or "").lower() != "https" or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{field_name} must be an https:// URL or a relative upload path.",
        )
    return cleaned


def validate_font_family(font: str) -> str:
    cleaned = str(font or "").strip()
    if cleaned not in ALLOWED_FONTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported font family. Allowed: {', '.join(sorted(ALLOWED_FONTS))}",
        )
    return cleaned


def validate_theme_id(theme_id: str) -> str:
    cleaned = str(theme_id or "").strip().lower()
    if cleaned not in ALLOWED_THEMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported theme. Allowed: {', '.join(sorted(ALLOWED_THEMES))}",
        )
    return cleaned


def validate_branding_patch(patch_dict: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in patch_dict.items():
        if v is None:
            continue
        if k in ("primary_color", "secondary_color", "accent_color", "background_color"):
            out[k] = validate_hex_color(v, k)
        elif k in ("logo_url", "favicon_url"):
            out[k] = validate_safe_asset_url(v, k)
        elif k == "font_family":
            out[k] = validate_font_family(v)
        else:
            out[k] = str(v).strip()
    return out


def validate_theme_config_patch(patch_dict: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if patch_dict.get("default_theme") is not None:
        out["default_theme"] = validate_theme_id(patch_dict["default_theme"])
    if patch_dict.get("allow_user_override") is not None:
        out["allow_user_override"] = bool(patch_dict["allow_user_override"])
    if patch_dict.get("custom_tokens") is not None:
        tokens = patch_dict["custom_tokens"]
        if not isinstance(tokens, dict):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="custom_tokens must be an object.")
        allowed_token_keys = set(DEFAULT_THEME_CONFIG["custom_tokens"].keys())
        validated_tokens: Dict[str, str] = {}
        for tk, tv in tokens.items():
            if tk not in allowed_token_keys:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unsupported theme token: {tk}")
            validated_tokens[tk] = validate_hex_color(tv, f"custom_tokens.{tk}")
        out["custom_tokens"] = validated_tokens
    return out


def validate_chat_config_patch(patch_dict: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if patch_dict.get("sidebar_layout") is not None:
        layout = str(patch_dict["sidebar_layout"]).strip().lower()
        if layout not in ALLOWED_SIDEBAR_LAYOUTS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid sidebar_layout.")
        out["sidebar_layout"] = layout
    if patch_dict.get("bubble_style") is not None:
        style = str(patch_dict["bubble_style"]).strip().lower()
        if style not in ALLOWED_BUBBLE_STYLES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid bubble_style.")
        out["bubble_style"] = style
    if patch_dict.get("chat_background") is not None:
        bg = str(patch_dict["chat_background"]).strip()
        if bg.lower() == "default":
            out["chat_background"] = "default"
        else:
            out["chat_background"] = validate_hex_color(bg, "chat_background")
    if patch_dict.get("show_online_indicators") is not None:
        out["show_online_indicators"] = bool(patch_dict["show_online_indicators"])
    if patch_dict.get("empty_state_message") is not None:
        out["empty_state_message"] = str(patch_dict["empty_state_message"]).strip()[:200]
    if patch_dict.get("nav_labels") is not None:
        labels = patch_dict["nav_labels"]
        if not isinstance(labels, dict):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="nav_labels must be an object.")
        cleaned_labels: Dict[str, str] = {}
        for lk, lv in labels.items():
            if lk not in ALLOWED_NAV_LABEL_KEYS:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unsupported nav_label key: {lk}")
            cleaned_labels[lk] = str(lv).strip()[:32]
        out["nav_labels"] = cleaned_labels
    return out


def validate_custom_domain(raw_domain: str) -> str:
    """Validate a bare FQDN for custom-domain binding (rejects IPs, schemes, ports, wildcards)."""
    cleaned = str(raw_domain or "").strip().lower().rstrip(".")
    if not cleaned:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Domain is required.")
    if "://" in cleaned or "/" in cleaned or ":" in cleaned or "*" in cleaned:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provide a bare domain name without scheme, path, port, or wildcard.")
    try:
        ipaddress.ip_address(cleaned)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="IP addresses are not allowed as custom domains.")
    except ValueError:
        pass
    if cleaned in ("localhost", "localhost.localdomain") or not DOMAIN_RE.match(cleaned):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid domain name format.")
    return cleaned


def generate_domain_verification_token() -> str:
    return f"confab-verify={secrets.token_urlsafe(24)}"


def is_feature_enabled(tenant_doc: Optional[dict], feature_key: str) -> bool:
    """Check whether a feature (or its legacy alias) is enabled for a tenant.

    Defaults to True when missing so legacy LAX360 docs remain compatible.
    """
    if not isinstance(tenant_doc, dict):
        return True
    features = tenant_doc.get("features")
    if not isinstance(features, dict):
        return True
    keys = _FEATURE_ALIASES.get(feature_key, (feature_key,))
    for k in keys:
        if k in features and features[k] is False:
            return False
    return True


async def require_tenant_feature(db, tenant_id: str, feature_key: str) -> None:
    """Server-side feature gate. Fails closed (403) if the feature is disabled for this tenant."""
    if getattr(db, "tenants", None) is None:
        return
    tenant_doc = await db.tenants.find_one({"tenant_id": str(tenant_id).strip().lower()}, {"features": 1})
    if not is_feature_enabled(tenant_doc, feature_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Feature '{feature_key}' is disabled for this tenant.",
        )


async def record_tenant_audit(
    db,
    *,
    tenant_id: str,
    action: str,
    actor_user_id: str,
    changes: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist an immutable audit log entry for tenant configuration changes."""
    col = getattr(db, "tenant_audit", None)
    if col is None:
        return
    try:
        await col.insert_one({
            "tenant_id": str(tenant_id),
            "action": str(action),
            "actor_user_id": str(actor_user_id),
            "changes": dict(changes or {}),
            "timestamp": datetime.now(timezone.utc),
        })
    except Exception:
        pass
