from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.security import generate_access_token, hash_access_token
from app.models.cart import Cart, CartItem
from app.models.order import OrderConfirmation
from app.models.user import User
from app.services.cart_service import (
    CartValidationError,
    normalize_allergens,
    validate_dish_for_diner,
)
from app.services.eta_service import calculate_delivery_eta_minutes, get_city_centroid

DEFAULT_CONFIRMATION_TTL_MINUTES = 10
DEFAULT_DELIVERY_FEE = 0
HIGH_VALUE_THRESHOLD_INR = 2000


class OrderValidationError(Exception):
    """Raised when the cart cannot be previewed due to empty/closed/unsafe state."""


@dataclass(frozen=True, slots=True)
class OrderPreviewResult:
    """In-memory order preview paired with the persisted confirmation record and raw token."""

    confirmation: OrderConfirmation
    raw_confirmation_token: str
    cart: Cart
    delivery_address: str | None
    estimated_delivery_minutes: int
    total_items: int
    subtotal: int
    delivery_fee: int
    total_amount: int


def compute_cart_snapshot_hash(
    *,
    user_id: str,
    cart: Cart,
    delivery_address: str | None,
    subtotal: int,
    delivery_fee: int,
    total_amount: int,
) -> str:
    """Compute a deterministic SHA-256 digest of the cart, diner restrictions, and catalog state."""
    assert cart.restaurant is not None
    payload = {
        "user_id": user_id,
        "cart_id": cart.id,
        "restaurant_id": cart.restaurant_id,
        "restaurant_name": cart.restaurant.name,
        "restaurant_city": cart.restaurant.city,
        "restaurant_lat": cart.restaurant.lat,
        "restaurant_lng": cart.restaurant.lng,
        "restaurant_is_open": cart.restaurant.is_open,
        "delivery_address": delivery_address,
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "total_amount": total_amount,
        "items": [
            {
                "dish_id": item.dish_id,
                "dish_name": item.dish.name,
                "dish_prep_minutes": item.dish.prep_minutes,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "diner_type": item.diner_type,
                "diner_name": item.diner_name,
                "diet": item.diet,
                "allergens": normalize_allergens(item.allergens or []),
                "max_spice_level": item.max_spice_level,
                "dish_price": item.dish.price,
                "dish_veg_type": item.dish.veg_type,
                "dish_jain_friendly": item.dish.jain_friendly,
                "dish_spice_level": item.dish.spice_level,
                "dish_allergens": normalize_allergens(item.dish.allergens or []),
            }
            for item in sorted(cart.items, key=lambda row: row.id)
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def preview_order(
    db: Session,
    user: User,
    *,
    delivery_address: str | None = None,
    user_coordinates: tuple[float, float] | None = None,
    ttl_minutes: int = DEFAULT_CONFIRMATION_TTL_MINUTES,
    delivery_fee: int = DEFAULT_DELIVERY_FEE,
) -> OrderPreviewResult:
    """Validate the active cart, compute totals and ETA, and create an OrderConfirmation.

    Note: When `user_coordinates` is not supplied, `get_city_centroid` is used as a
    deterministic city-centroid fallback rather than an address-specific ETA.
    """
    if ttl_minutes <= 0:
        raise ValueError("ttl_minutes must be positive.")
    if delivery_fee < 0:
        raise ValueError("delivery_fee must be non-negative.")

    cart = db.scalar(
        select(Cart)
        .options(
            selectinload(Cart.restaurant),
            selectinload(Cart.items).selectinload(CartItem.dish),
        )
        .where(Cart.user_id == user.id, Cart.status == "active")
    )
    if cart is None or not cart.items or cart.restaurant is None:
        raise OrderValidationError("Cannot preview an empty cart.")

    if not cart.restaurant.is_open:
        raise OrderValidationError(
            f"Restaurant '{cart.restaurant.name}' is currently closed."
        )

    total_items = 0
    subtotal = 0
    max_prep_minutes = 0

    for item in cart.items:
        try:
            validate_dish_for_diner(
                item.dish,
                item.diet,
                item.allergens or [],
                max_spice_level=item.max_spice_level,
            )
        except CartValidationError as exc:
            raise OrderValidationError(str(exc)) from exc

        total_items += item.quantity
        subtotal += item.unit_price * item.quantity
        if item.dish.prep_minutes > max_prep_minutes:
            max_prep_minutes = item.dish.prep_minutes

    # Fallback to city centroid when explicit user delivery coordinates are unavailable.
    if user_coordinates is not None:
        user_lat, user_lng = user_coordinates
    else:
        user_lat, user_lng = get_city_centroid(db, cart.restaurant.city)
    estimated_delivery_minutes = calculate_delivery_eta_minutes(
        min_prep_minutes=max_prep_minutes,
        user_lat=user_lat,
        user_lng=user_lng,
        restaurant_lat=cart.restaurant.lat,
        restaurant_lng=cart.restaurant.lng,
    )

    total_amount = subtotal + delivery_fee
    resolved_address = delivery_address if delivery_address is not None else user.address
    snapshot_hash = compute_cart_snapshot_hash(
        user_id=user.id,
        cart=cart,
        delivery_address=resolved_address,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        total_amount=total_amount,
    )

    raw_token = generate_access_token()
    token_hash = hash_access_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    requires_high_value_ack = total_amount > HIGH_VALUE_THRESHOLD_INR

    confirmation = OrderConfirmation(
        token_hash=token_hash,
        user_id=user.id,
        cart_id=cart.id,
        cart_snapshot_hash=snapshot_hash,
        delivery_address=resolved_address,
        estimated_delivery_minutes=estimated_delivery_minutes,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        total_amount=total_amount,
        requires_high_value_ack=requires_high_value_ack,
        high_value_acknowledged=False,
        expires_at=expires_at,
    )
    db.add(confirmation)
    db.commit()
    db.refresh(confirmation)

    return OrderPreviewResult(
        confirmation=confirmation,
        raw_confirmation_token=raw_token,
        cart=cart,
        delivery_address=resolved_address,
        estimated_delivery_minutes=estimated_delivery_minutes,
        total_items=total_items,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        total_amount=total_amount,
    )
