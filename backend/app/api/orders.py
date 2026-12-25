from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.order import (
    CancelOrderRequest,
    OrderPreviewRequest,
    OrderPreviewResponse,
    OrderResponse,
    OrderSimulatorResponse,
    PlaceOrderRequest,
)
from app.schemas.serializers import serialize_order, serialize_order_preview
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

    return serialize_order_preview(result)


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

    return serialize_order(order)


@router.get("", response_model=list[OrderResponse])
def list_user_orders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[OrderResponse]:
    """List all orders owned by the authenticated user."""
    orders = list_orders_for_user(db, current_user)
    return [serialize_order(order) for order in orders]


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
        orders=[serialize_order(order) for order in orders],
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
    return serialize_order(order)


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
    return serialize_order(order)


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
    return serialize_order(order)
