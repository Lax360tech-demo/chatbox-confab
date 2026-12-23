from typing import Dict, Optional
from pydantic import BaseModel, Field


class TenantBrandingSchema(BaseModel):
    app_name: Optional[str] = Field(None, min_length=1, max_length=100)
    company_name: Optional[str] = Field(None, min_length=1, max_length=100)
    tagline: Optional[str] = Field(None, max_length=200)
    logo_url: Optional[str] = Field(None, max_length=500)
    favicon_url: Optional[str] = Field(None, max_length=500)
    primary_color: Optional[str] = Field(None, max_length=16)
    secondary_color: Optional[str] = Field(None, max_length=16)
    accent_color: Optional[str] = Field(None, max_length=16)
    background_color: Optional[str] = Field(None, max_length=16)
    font_family: Optional[str] = Field(None, max_length=40)
    welcome_message: Optional[str] = Field(None, max_length=300)
    footer_text: Optional[str] = Field(None, max_length=200)
    email_sender_name: Optional[str] = Field(None, max_length=100)


class TenantThemeConfigSchema(BaseModel):
    default_theme: Optional[str] = Field(None, max_length=32)
    allow_user_override: Optional[bool] = None
    custom_tokens: Optional[Dict[str, str]] = None


class TenantChatConfigSchema(BaseModel):
    sidebar_layout: Optional[str] = Field(None, max_length=24)
    bubble_style: Optional[str] = Field(None, max_length=24)
    chat_background: Optional[str] = Field(None, max_length=32)
    show_online_indicators: Optional[bool] = None
    empty_state_message: Optional[str] = Field(None, max_length=200)
    nav_labels: Optional[Dict[str, str]] = None


class TenantFeaturesSchema(BaseModel):
    private_messaging: Optional[bool] = None
    group_messaging: Optional[bool] = None
    file_sharing: Optional[bool] = None
    voice_messages: Optional[bool] = None
    image_sharing: Optional[bool] = None
    audio_calls: Optional[bool] = None
    video_calls: Optional[bool] = None
    meetings: Optional[bool] = None
    polls: Optional[bool] = None
    notifications: Optional[bool] = None
    contact_management: Optional[bool] = None
    # Legacy aliases preserved for backward compatibility
    messaging: Optional[bool] = None
    groups: Optional[bool] = None
    file_uploads: Optional[bool] = None


class TenantSettingsSchema(BaseModel):
    allow_public_registration: Optional[bool] = None
    storage_limit_mb: Optional[int] = Field(None, ge=1, le=10_000_000)
    max_upload_size_mb: Optional[int] = Field(None, ge=1, le=500)
    default_theme: Optional[str] = Field(None, max_length=32)


class TenantCustomDomainRequest(BaseModel):
    domain: str = Field(..., min_length=4, max_length=253)


class TenantCreateRequest(BaseModel):
    slug: str = Field(..., min_length=3, max_length=50, description="Immutable URL-safe tenant slug")
    display_name: str = Field(..., min_length=2, max_length=120)
    branding: Optional[TenantBrandingSchema] = None
    theme_config: Optional[TenantThemeConfigSchema] = None
    chat_config: Optional[TenantChatConfigSchema] = None
    features: Optional[TenantFeaturesSchema] = None
    settings: Optional[TenantSettingsSchema] = None


class TenantUpdateRequest(BaseModel):
    display_name: Optional[str] = Field(None, min_length=2, max_length=120)
    branding: Optional[TenantBrandingSchema] = None
    theme_config: Optional[TenantThemeConfigSchema] = None
    chat_config: Optional[TenantChatConfigSchema] = None
    features: Optional[TenantFeaturesSchema] = None
    settings: Optional[TenantSettingsSchema] = None


class TenantStatusUpdateRequest(BaseModel):
    status: str = Field(..., description="One of: active, suspended, disabled")


class TenantBootstrapAdminRequest(BaseModel):
    bootstrap_token: str = Field(..., min_length=16)
    user_id: str = Field(..., min_length=1)
