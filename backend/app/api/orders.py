from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.cart import CartItemResponse
from app.schemas.order import OrderPreviewRequest, OrderPreviewResponse
from app.services.order_service import OrderValidationError, preview_order

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("/preview", response_model=OrderPreviewResponse)
def preview_user_order(
    payload: OrderPreviewRequest = Body(default_factory=OrderPreviewRequest),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderPreviewResponse:
    """Preview the authenticated user's active cart and issue a one-time confirmation token."""
    try:
        result = preview_order(
            db,
            current_user,
            delivery_address=payload.delivery_address,
        )
    except OrderValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    cart = result.cart
    assert cart.restaurant is not None
    items = [
        CartItemResponse(
            id=item.id,
            dish_id=item.dish_id,
            dish_name=item.dish.name,
            quantity=item.quantity,
            unit_price=item.unit_price,
            line_total=item.unit_price * item.quantity,
            diner_type=item.diner_type,  # type: ignore[arg-type]
            diner_name=item.diner_name,
            diet=item.diet,  # type: ignore[arg-type]
            allergens=list(item.allergens or []),
            max_spice_level=item.max_spice_level,
        )
        for item in cart.items
    ]

    return OrderPreviewResponse(
        confirmation_token=result.raw_confirmation_token,
        expires_at=result.confirmation.expires_at,
        restaurant_id=cart.restaurant.id,
        restaurant_name=cart.restaurant.name,
        delivery_address=result.confirmation.delivery_address,
        estimated_delivery_minutes=result.confirmation.estimated_delivery_minutes,
        items=items,
        total_items=result.total_items,
        subtotal=result.confirmation.subtotal,
        delivery_fee=result.confirmation.delivery_fee,
        total_amount=result.confirmation.total_amount,
        requires_high_value_ack=result.confirmation.requires_high_value_ack,
    )
