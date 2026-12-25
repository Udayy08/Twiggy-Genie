from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.cart import CartItemResponse, DinerType
from app.schemas.eval import DietType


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


class PlaceOrderRequest(BaseModel):
    """Request payload for confirming a previewed order."""

    confirmation_token: str = Field(..., min_length=1)
    acknowledge_high_value: bool = False

    @field_validator("confirmation_token")
    @classmethod
    def validate_confirmation_token(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("confirmation_token must not be empty")
        return cleaned


class OrderItemResponse(BaseModel):
    """Placed order item with frozen catalog and diner restriction snapshots."""

    id: str
    dish_id: str | None
    dish_name: str
    dish_veg_type: str
    dish_spice_level: int
    dish_allergens: list[str]
    quantity: int
    unit_price: int
    line_total: int
    diner_name: str | None
    diner_type: DinerType
    diet: DietType
    allergens: list[str]
    max_spice_level: int | None = None


class OrderResponse(BaseModel):
    """Placed order response with frozen totals, ETA, lifecycle timestamps, and items."""

    id: str
    restaurant_id: str | None
    restaurant_name: str
    city: str
    status: str
    delivery_address: str | None
    estimated_delivery_minutes: int
    items: list[OrderItemResponse]
    total_items: int = Field(..., ge=1)
    subtotal: int = Field(..., ge=0)
    delivery_fee: int = Field(..., ge=0)
    total_amount: int = Field(..., ge=0)
    created_at: datetime
    accepted_at: datetime | None = None
    preparing_at: datetime | None = None
    out_for_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    updated_at: datetime | None = None


class CancelOrderRequest(BaseModel):
    """Optional request payload for cancelling an eligible order."""

    reason: str | None = Field(default=None, max_length=255)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderSimulatorResponse(BaseModel):
    """Summary of orders advanced by one lifecycle step."""

    advanced_count: int = Field(..., ge=0)
    orders: list[OrderResponse]
