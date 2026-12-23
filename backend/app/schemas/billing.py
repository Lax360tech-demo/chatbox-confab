from typing import Dict, Optional
from pydantic import BaseModel, Field


class PlanCreateRequest(BaseModel):
    plan_id: str = Field(..., min_length=2, max_length=40)
    name: str = Field(..., min_length=2, max_length=80)
    description: Optional[str] = Field("", max_length=300)
    monthly_price_minor: int = Field(0, ge=0)
    currency: str = Field("INR", min_length=3, max_length=3)
    is_active: bool = True
    is_public: bool = True
    limits: Dict[str, int] = Field(default_factory=dict)
    entitlements: Dict[str, bool] = Field(default_factory=dict)


class PlanUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=80)
    description: Optional[str] = Field(None, max_length=300)
    monthly_price_minor: Optional[int] = Field(None, ge=0)
    is_active: Optional[bool] = None
    is_public: Optional[bool] = None
    limits: Optional[Dict[str, int]] = None
    entitlements: Optional[Dict[str, bool]] = None


class AssignPlanRequest(BaseModel):
    plan_id: str = Field(..., min_length=2, max_length=40)
    status: str = Field("active", description="active | trialing | past_due | grace_period | canceled | expired")
    trial_days: Optional[int] = Field(None, ge=1, le=90)
    grace_days: Optional[int] = Field(None, ge=1, le=30)


class CheckoutRequest(BaseModel):
    plan_id: str = Field(..., min_length=2, max_length=40)
    provider: str = Field("razorpay")


class VerifyPaymentRequest(BaseModel):
    order_id: str = Field(..., min_length=4)
    payment_id: str = Field(..., min_length=4)
    signature: str = Field(..., min_length=8)


class RefundPaymentRequest(BaseModel):
    reason: Optional[str] = Field("", max_length=240)
    amount_minor: Optional[int] = Field(None, ge=1)
