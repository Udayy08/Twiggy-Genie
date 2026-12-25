from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.cart import CartItemResponse


class OrderPreviewRequest(BaseModel):
    """Optional request payload for previewing an active cart before confirmation."""

    delivery_address: str | None = Field(default=None, max_length=500)

    @field_validator("delivery_address")
    @classmethod
    def normalize_delivery_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderPreviewResponse(BaseModel):
    """Order preview summary paired with a one-time confirmation token."""

    confirmation_token: str
    expires_at: datetime
    restaurant_id: str
    restaurant_name: str
    delivery_address: str | None
    estimated_delivery_minutes: int
    items: list[CartItemResponse]
    total_items: int = Field(..., ge=1)
    subtotal: int = Field(..., ge=0)
    delivery_fee: int = Field(..., ge=0)
    total_amount: int = Field(..., ge=0)
    requires_high_value_ack: bool
