from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.security import generate_access_token, hash_access_token
from app.models.cart import Cart, CartItem
from app.models.catalog import Dish, Restaurant
from app.models.order import Order, OrderConfirmation, OrderItem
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

NEXT_ORDER_STATUS: dict[str, str] = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}
STATUS_TIMESTAMP_FIELD: dict[str, str] = {
    "ACCEPTED": "accepted_at",
    "PREPARING": "preparing_at",
    "OUT_FOR_DELIVERY": "out_for_delivery_at",
    "DELIVERED": "delivered_at",
}
CANCELLABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})


class OrderValidationError(Exception):
    """Raised when the cart cannot be previewed or placed due to invalid/unsafe state."""


class OrderNotFoundError(Exception):
    """Raised when an order or confirmation token does not exist or is not owned by the user."""


class OrderConflictError(Exception):
    """Raised when a confirmation token or cart state conflicts with concurrent or prior mutations."""


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite or aware PostgreSQL datetimes to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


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


def place_order(
    db: Session,
    user: User,
    *,
    confirmation_token: str,
    acknowledge_high_value: bool = False,
) -> Order:
    """Atomically validate a confirmation token, consume it, check out the cart, and create an Order.

    Lock ordering: OrderConfirmation -> Cart -> Restaurant -> Dishes (sorted by id).
    Note: PostgreSQL enforces row-level SELECT FOR UPDATE locks; SQLite ignores
    FOR UPDATE and serializes writes at the database level.
    """
    token_hash = hash_access_token(confirmation_token.strip())

    conf_stmt = (
        select(OrderConfirmation)
        .where(
            OrderConfirmation.token_hash == token_hash,
            OrderConfirmation.user_id == user.id,
        )
        .with_for_update()
    )
    confirmation = db.scalar(conf_stmt)
    if confirmation is None:
        raise OrderNotFoundError("Order confirmation token not found.")

    if confirmation.used_at is not None:
        raise OrderConflictError("Order confirmation token has already been used.")

    now_utc = datetime.now(timezone.utc)
    if _as_utc(confirmation.expires_at) <= now_utc:
        raise OrderValidationError("Order confirmation token has expired.")

    cart_stmt = (
        select(Cart)
        .options(selectinload(Cart.items))
        .where(
            Cart.id == confirmation.cart_id,
            Cart.user_id == user.id,
        )
        .with_for_update()
    )
    cart = db.scalar(cart_stmt)
    if cart is None or cart.status != "active":
        raise OrderConflictError("Cart is no longer active.")

    if not cart.items or cart.restaurant_id is None:
        raise OrderValidationError("Cannot place an order for an empty cart.")

    # Lock Restaurant and Dish rows in deterministic order to ensure catalog values
    # used for validation, snapshot verification, and OrderItem creation match.
    restaurant = db.scalar(
        select(Restaurant)
        .where(Restaurant.id == cart.restaurant_id)
        .with_for_update()
    )
    if restaurant is None:
        raise OrderValidationError("Restaurant no longer exists.")

    dish_ids = sorted({item.dish_id for item in cart.items})
    locked_dishes = db.scalars(
        select(Dish)
        .where(Dish.id.in_(dish_ids))
        .order_by(Dish.id.asc())
        .with_for_update()
    ).all()
    dishes_by_id = {dish.id: dish for dish in locked_dishes}
    if len(dishes_by_id) != len(dish_ids):
        raise OrderValidationError("One or more dishes in the cart no longer exist.")

    if not restaurant.is_open:
        raise OrderValidationError(
            f"Restaurant '{restaurant.name}' is currently closed."
        )

    total_items = 0
    subtotal = 0
    for item in cart.items:
        dish = dishes_by_id[item.dish_id]
        try:
            validate_dish_for_diner(
                dish,
                item.diet,
                item.allergens or [],
                max_spice_level=item.max_spice_level,
            )
        except CartValidationError as exc:
            raise OrderValidationError(str(exc)) from exc

        total_items += item.quantity
        subtotal += item.unit_price * item.quantity

    total_amount = subtotal + confirmation.delivery_fee
    current_snapshot_hash = compute_cart_snapshot_hash(
        user_id=user.id,
        cart=cart,
        delivery_address=confirmation.delivery_address,
        subtotal=subtotal,
        delivery_fee=confirmation.delivery_fee,
        total_amount=total_amount,
    )
    if (
        current_snapshot_hash != confirmation.cart_snapshot_hash
        or subtotal != confirmation.subtotal
        or total_amount != confirmation.total_amount
    ):
        raise OrderConflictError(
            "Cart or catalog state changed since preview. Please request a new order preview."
        )

    if confirmation.requires_high_value_ack and not acknowledge_high_value:
        raise OrderValidationError(
            "Explicit high-value acknowledgement is required for orders exceeding ₹2,000."
        )

    try:
        consume_res = db.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.id == confirmation.id,
                OrderConfirmation.user_id == user.id,
                OrderConfirmation.used_at.is_(None),
            )
            .values(
                used_at=now_utc,
                high_value_acknowledged=acknowledge_high_value,
            )
            .execution_options(synchronize_session=False)
        )
        if consume_res.rowcount != 1:
            db.rollback()
            raise OrderConflictError("Order confirmation token has already been used.")

        checkout_res = db.execute(
            update(Cart)
            .where(
                Cart.id == cart.id,
                Cart.user_id == user.id,
                Cart.status == "active",
            )
            .values(status="checked_out")
            .execution_options(synchronize_session=False)
        )
        if checkout_res.rowcount != 1:
            db.rollback()
            raise OrderConflictError("Cart has already been checked out.")

        order = Order(
            user_id=user.id,
            cart_id=cart.id,
            restaurant_id=restaurant.id,
            restaurant_name=restaurant.name,
            city=restaurant.city,
            status="PLACED",
            delivery_address=confirmation.delivery_address,
            estimated_delivery_minutes=confirmation.estimated_delivery_minutes,
            total_items=total_items,
            subtotal=confirmation.subtotal,
            delivery_fee=confirmation.delivery_fee,
            total_amount=confirmation.total_amount,
            items=[
                OrderItem(
                    dish_id=item.dish_id,
                    dish_name=dishes_by_id[item.dish_id].name,
                    dish_veg_type=dishes_by_id[item.dish_id].veg_type,
                    dish_spice_level=dishes_by_id[item.dish_id].spice_level,
                    dish_allergens=normalize_allergens(
                        dishes_by_id[item.dish_id].allergens or []
                    ),
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    line_total=item.unit_price * item.quantity,
                    diner_name=item.diner_name,
                    diner_type=item.diner_type,
                    diet=item.diet,
                    allergens=normalize_allergens(item.allergens or []),
                    max_spice_level=item.max_spice_level,
                )
                for item in cart.items
            ],
        )
        db.add(order)
        db.flush()

        db.execute(
            update(OrderConfirmation)
            .where(OrderConfirmation.id == confirmation.id)
            .values(order_id=order.id)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise OrderConflictError(
            "Order could not be placed due to a concurrent checkout conflict."
        ) from exc
    except Exception:
        db.rollback()
        raise

    db.expire(confirmation)
    db.expire(cart)
    return db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order.id)
    )  # type: ignore[return-value]


def get_order_for_user(db: Session, user: User, order_id: str) -> Order:
    """Return a single order owned by the authenticated user."""
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id, Order.user_id == user.id)
    )
    if order is None:
        raise OrderNotFoundError(f"Order '{order_id}' not found.")
    return order


def list_orders_for_user(db: Session, user: User) -> list[Order]:
    """Return all orders owned by the authenticated user, newest first."""
    return list(
        db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.user_id == user.id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        ).all()
    )


def advance_order_status(db: Session, user: User, order_id: str) -> Order:
    """Advance an owned order by exactly one valid forward lifecycle step."""
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id, Order.user_id == user.id)
        .with_for_update()
    )
    if order is None:
        raise OrderNotFoundError(f"Order '{order_id}' not found.")

    next_status = NEXT_ORDER_STATUS.get(order.status)
    if next_status is None:
        raise OrderConflictError(
            f"Order '{order_id}' is in terminal status '{order.status}' and cannot be advanced."
        )

    now_utc = datetime.now(timezone.utc)
    ts_field = STATUS_TIMESTAMP_FIELD[next_status]
    res = db.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.user_id == user.id,
            Order.status == order.status,
        )
        .values(**{"status": next_status, ts_field: now_utc})
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        raise OrderConflictError(
            f"Order '{order_id}' status changed concurrently; please retry."
        )

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.expire(order)
    return get_order_for_user(db, user, order.id)


def cancel_order(
    db: Session,
    user: User,
    order_id: str,
    *,
    reason: str | None = None,
) -> Order:
    """Cancel an owned order if it is in PLACED or ACCEPTED status."""
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id, Order.user_id == user.id)
        .with_for_update()
    )
    if order is None:
        raise OrderNotFoundError(f"Order '{order_id}' not found.")

    if order.status not in CANCELLABLE_STATUSES:
        raise OrderConflictError(
            f"Order '{order_id}' cannot be cancelled in status '{order.status}'."
        )

    now_utc = datetime.now(timezone.utc)
    res = db.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.user_id == user.id,
            Order.status.in_(CANCELLABLE_STATUSES),
        )
        .values(
            status="CANCELLED",
            cancelled_at=now_utc,
            cancellation_reason=reason,
        )
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        raise OrderConflictError(
            f"Order '{order_id}' is no longer eligible for cancellation."
        )

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.expire(order)
    return get_order_for_user(db, user, order.id)


def simulate_user_orders(db: Session, user: User) -> tuple[int, list[Order]]:
    """Advance every eligible order owned by the user by exactly one lifecycle step."""
    eligible_statuses = tuple(NEXT_ORDER_STATUS.keys())
    orders = list(
        db.scalars(
            select(Order)
            .where(Order.user_id == user.id, Order.status.in_(eligible_statuses))
            .order_by(Order.id.asc())
            .with_for_update()
        ).all()
    )

    if not orders:
        return 0, list_orders_for_user(db, user)

    now_utc = datetime.now(timezone.utc)
    advanced_count = 0
    try:
        for order in orders:
            next_status = NEXT_ORDER_STATUS.get(order.status)
            if next_status is None:
                continue
            ts_field = STATUS_TIMESTAMP_FIELD[next_status]
            res = db.execute(
                update(Order)
                .where(
                    Order.id == order.id,
                    Order.user_id == user.id,
                    Order.status == order.status,
                )
                .values(**{"status": next_status, ts_field: now_utc})
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                db.rollback()
                raise OrderConflictError(
                    f"Order '{order.id}' status changed concurrently during simulation."
                )
            advanced_count += 1
        db.commit()
    except Exception:
        db.rollback()
        raise

    for order in orders:
        db.expire(order)
    return advanced_count, list_orders_for_user(db, user)
