from typing import Optional, List
from pydantic import BaseModel, Field


class MeetingCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = Field(default="", max_length=500)
    is_instant: bool = False
    scheduled_at: Optional[str] = None
    duration_minutes: int = Field(default=30, ge=5, le=480)
    invited_user_ids: List[str] = Field(default_factory=list)
    notify_all_members: bool = False
    allow_chat: bool = True
    allow_screen_share: bool = True
    mute_on_entry: bool = False


class MeetingUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)
    scheduled_at: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, ge=5, le=480)
    invited_user_ids: Optional[List[str]] = None
    allow_chat: Optional[bool] = None
    allow_screen_share: Optional[bool] = None
    mute_on_entry: Optional[bool] = None
    is_locked: Optional[bool] = None


class MeetingMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)


class MeetingResponse(BaseModel):
    id: str
    code: str
    title: str
    description: str = ""
    host_id: str
    host_name: str = ""
    host_avatar: str = ""
    host_emoji: str = "🚀"
    status: str = "scheduled"  # "scheduled" | "live" | "ended"
    is_instant: bool = False
    scheduled_at: Optional[str] = None
    duration_minutes: int = 30
    invited_user_ids: List[str] = Field(default_factory=list)
    invited_users: List[dict] = Field(default_factory=list)
    notify_all_members: bool = False
    notified_count: int = 0
    allow_chat: bool = True
    allow_screen_share: bool = True
    mute_on_entry: bool = False
    is_locked: bool = False
    active_participants: int = 0
    created_at: str = ""
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
