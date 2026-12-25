from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.cart import (
    AddCartItemRequest,
    CartResponse,
    UpdateCartItemRequest,
)
from app.schemas.serializers import serialize_cart
from app.services.cart_service import (
    CartConflictError,
    CartNotFoundError,
    CartValidationError,
    add_cart_item,
    clear_cart,
    get_or_create_active_cart,
    remove_cart_item,
    update_cart_item_quantity,
)

router = APIRouter(prefix="/api/cart", tags=["Cart"])


def _handle_cart_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CartNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, CartConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, CartValidationError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Unexpected cart error.",
    )


@router.get("", response_model=CartResponse)
def view_cart(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CartResponse:
    """Return the authenticated user's active cart."""
    cart = get_or_create_active_cart(db, current_user)
    return serialize_cart(cart)


@router.post("/items", response_model=CartResponse)
def add_item(
    payload: AddCartItemRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CartResponse:
    """Add an item for self or a guest diner to the active cart."""
    try:
        cart = add_cart_item(db, current_user, payload)
    except (CartNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return serialize_cart(cart)


@router.patch("/items/{item_id}", response_model=CartResponse)
def update_item(
    item_id: str,
    payload: UpdateCartItemRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CartResponse:
    """Update the quantity of an item in the user's active cart."""
    try:
        cart = update_cart_item_quantity(db, current_user, item_id, payload.quantity)
    except (CartNotFoundError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return serialize_cart(cart)


@router.delete("/items/{item_id}", response_model=CartResponse)
def delete_item(
    item_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CartResponse:
    """Remove an item from the user's active cart."""
    try:
        cart = remove_cart_item(db, current_user, item_id)
    except CartNotFoundError as exc:
        raise _handle_cart_error(exc) from exc
    return serialize_cart(cart)


@router.delete("", response_model=CartResponse)
def clear_user_cart(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CartResponse:
    """Clear all items from the user's active cart."""
    cart = clear_cart(db, current_user)
    return serialize_cart(cart)
