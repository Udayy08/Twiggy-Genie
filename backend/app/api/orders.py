from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.order import Order
from app.models.user import User
from app.schemas.cart import CartItemResponse
from app.schemas.order import (
    CancelOrderRequest,
    OrderItemResponse,
    OrderPreviewRequest,
    OrderPreviewResponse,
    OrderResponse,
    OrderSimulatorResponse,
    PlaceOrderRequest,
)
from app.services.order_service import (
    OrderConflictError,
    OrderNotFoundError,
    OrderValidationError,
    advance_order_status,
    cancel_order,
    get_order_for_user,
    list_orders_for_user,
    place_order,
    preview_order,
    simulate_user_orders,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


def _to_order_response(order: Order) -> OrderResponse:
    return OrderResponse(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        city=order.city,
        status=order.status,
        delivery_address=order.delivery_address,
        estimated_delivery_minutes=order.estimated_delivery_minutes,
        items=[
            OrderItemResponse(
                id=item.id,
                dish_id=item.dish_id,
                dish_name=item.dish_name,
                dish_veg_type=item.dish_veg_type,
                dish_spice_level=item.dish_spice_level,
                dish_allergens=list(item.dish_allergens or []),
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.line_total,
                diner_name=item.diner_name,
                diner_type=item.diner_type,  # type: ignore[arg-type]
                diet=item.diet,  # type: ignore[arg-type]
                allergens=list(item.allergens or []),
                max_spice_level=item.max_spice_level,
            )
            for item in order.items
        ],
        total_items=order.total_items,
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        total_amount=order.total_amount,
        created_at=order.created_at,
        accepted_at=order.accepted_at,
        preparing_at=order.preparing_at,
        out_for_delivery_at=order.out_for_delivery_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        cancellation_reason=order.cancellation_reason,
        updated_at=order.updated_at,
    )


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


@router.post("/place", response_model=OrderResponse)
def place_user_order(
    payload: PlaceOrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderResponse:
    """Confirm and place an order from a valid, unused OrderConfirmation token."""
    try:
        order = place_order(
            db,
            current_user,
            confirmation_token=payload.confirmation_token,
            acknowledge_high_value=payload.acknowledge_high_value,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except OrderValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return _to_order_response(order)


@router.get("", response_model=list[OrderResponse])
def list_user_orders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[OrderResponse]:
    """List all orders owned by the authenticated user."""
    orders = list_orders_for_user(db, current_user)
    return [_to_order_response(order) for order in orders]


@router.post("/simulate", response_model=OrderSimulatorResponse)
def simulate_orders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderSimulatorResponse:
    """Advance every eligible order owned by the authenticated user by one lifecycle step."""
    try:
        advanced_count, orders = simulate_user_orders(db, current_user)
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return OrderSimulatorResponse(
        advanced_count=advanced_count,
        orders=[_to_order_response(order) for order in orders],
    )


@router.get("/{order_id}", response_model=OrderResponse)
def track_order(
    order_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderResponse:
    """Retrieve and track a single order owned by the authenticated user."""
    try:
        order = get_order_for_user(db, current_user, order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return _to_order_response(order)


@router.post("/{order_id}/advance", response_model=OrderResponse)
def advance_order(
    order_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderResponse:
    """Advance an owned order by exactly one valid forward lifecycle step."""
    try:
        order = advance_order_status(db, current_user, order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return _to_order_response(order)


@router.post("/{order_id}/cancel", response_model=OrderResponse)
def cancel_user_order(
    order_id: str,
    payload: CancelOrderRequest = Body(default_factory=CancelOrderRequest),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrderResponse:
    """Cancel an owned order if it is in PLACED or ACCEPTED status."""
    try:
        order = cancel_order(db, current_user, order_id, reason=payload.reason)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return _to_order_response(order)
