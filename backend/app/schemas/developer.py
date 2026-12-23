from typing import List, Optional
from pydantic import BaseModel, Field


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    description: Optional[str] = Field("", max_length=240)
    environment: str = Field("development", description="One of: development, production")
    scopes: List[str] = Field(..., min_length=1)
    expires_in_days: Optional[int] = Field(90, ge=1, le=365)
    rate_limit_per_minute: Optional[int] = Field(120, ge=1, le=10000)


class WebhookCreateRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=500)
    events: List[str] = Field(..., min_length=1)
    description: Optional[str] = Field("", max_length=240)


class V1UserCreateRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)
    username: str = Field(..., min_length=3, max_length=30)
    phone_number: str = Field(..., min_length=7, max_length=20)
    password: Optional[str] = Field(None, min_length=8, max_length=100)
    about: Optional[str] = Field("Hey there! I am using Confab.", max_length=240)
    signature_emoji: Optional[str] = Field("🚀", max_length=8)
    profile_picture: Optional[str] = Field("", max_length=500)


class V1UserUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(None, min_length=2, max_length=100)
    about: Optional[str] = Field(None, max_length=240)
    signature_emoji: Optional[str] = Field(None, max_length=8)
    profile_picture: Optional[str] = Field(None, max_length=500)


class V1ConversationCreateRequest(BaseModel):
    participant_ids: List[str] = Field(..., min_length=2, max_length=2)


class V1MessageCreateRequest(BaseModel):
    sender_id: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1, max_length=10000)
    message_type: str = Field("text", description="One of: text, image, video, document, voice")


class V1ContactCreateRequest(BaseModel):
    contact_name: str = Field(..., min_length=1, max_length=100)
    country_code: str = Field("+91", min_length=1, max_length=8)
    mobile_number: str = Field(..., min_length=6, max_length=20)
    contact_emoji: Optional[str] = Field("", max_length=8)


class V1RealtimeTokenRequest(BaseModel):
    user_id: str = Field(..., min_length=1)
    ttl_seconds: Optional[int] = Field(300, ge=60, le=900, description="Short-lived socket token TTL (60-900s)")


class V1MessageEditRequest(BaseModel):
    sender_id: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1, max_length=10000)


class V1MessageDeleteRequest(BaseModel):
    sender_id: str = Field(..., min_length=1)


class V1ReceiptRequest(BaseModel):
    user_id: str = Field(..., min_length=1)


class V1GroupCreateRequest(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=100)
    creator_id: str = Field(..., min_length=1)
    member_ids: List[str] = Field(..., min_length=1, max_length=100)
    description: Optional[str] = Field("", max_length=500)


class V1MeetingCreateRequest(BaseModel):
    host_id: str = Field(..., min_length=1)
    title: str = Field("Confab Meeting", min_length=1, max_length=120)
    invited_user_ids: Optional[List[str]] = Field(default_factory=list, max_length=100)
