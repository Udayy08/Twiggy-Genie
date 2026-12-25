from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.cart import Cart, CartItem
from app.models.catalog import Dish
from app.models.user import User
from app.schemas.cart import AddCartItemRequest

MAX_ITEM_QUANTITY = 50


class CartNotFoundError(Exception):
    """Raised when a requested cart, item, or dish does not exist or is not owned by the user."""


class CartConflictError(Exception):
    """Raised when adding a dish from a different restaurant than the active cart."""


class CartValidationError(Exception):
    """Raised when a dish or quantity violates safety, availability, or business rules."""


def normalize_allergens(allergens: list[str]) -> list[str]:
    """Return sorted, unique, lowercase allergen strings."""
    cleaned = {item.strip().lower() for item in allergens if item and item.strip()}
    return sorted(cleaned)


def validate_dish_for_diner(
    dish: Dish,
    diet: str,
    allergens: list[str],
    max_spice_level: int | None = None,
) -> None:
    """Validate that a dish satisfies the diner's diet, allergen, and spice restrictions."""
    normalized_diet = diet.strip().lower()
    if normalized_diet == "veg":
        if dish.veg_type != "veg":
            raise CartValidationError(
                f"Dish '{dish.name}' ({dish.veg_type}) is not suitable for a veg diner."
            )
    elif normalized_diet == "jain":
        if dish.veg_type != "veg" or not dish.jain_friendly:
            raise CartValidationError(
                f"Dish '{dish.name}' is not Jain-friendly."
            )
    elif normalized_diet == "eggetarian":
        if dish.veg_type not in ("veg", "egg"):
            raise CartValidationError(
                f"Dish '{dish.name}' ({dish.veg_type}) is not suitable for an eggetarian diner."
            )
    elif normalized_diet == "nonveg":
        pass
    else:
        raise CartValidationError(f"Unsupported diet value: {diet}")

    diner_allergens = set(normalize_allergens(allergens))
    if diner_allergens:
        dish_allergens = set(normalize_allergens(dish.allergens or []))
        overlap = sorted(diner_allergens & dish_allergens)
        if overlap:
            raise CartValidationError(
                f"Dish '{dish.name}' contains declared allergen(s): {', '.join(overlap)}."
            )

    if max_spice_level is not None and dish.spice_level > max_spice_level:
        raise CartValidationError(
            f"Dish '{dish.name}' has spice level {dish.spice_level}, which exceeds the maximum allowed level {max_spice_level}."
        )


def _load_active_cart(
    db: Session,
    user_id: str,
    *,
    for_update: bool = False,
) -> Cart | None:
    """Load the user's active cart, optionally locking the Cart row with FOR UPDATE.

    Note: PostgreSQL enforces row-level SELECT FOR UPDATE locks; SQLite ignores
    FOR UPDATE and relies on database-level write locking.
    """
    stmt = (
        select(Cart)
        .options(
            selectinload(Cart.restaurant),
            selectinload(Cart.items).selectinload(CartItem.dish),
        )
        .where(Cart.user_id == user_id, Cart.status == "active")
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def get_or_create_active_cart(
    db: Session,
    user: User,
    *,
    for_update: bool = False,
) -> Cart:
    """Return the user's active cart, creating an empty one if none exists."""
    cart = _load_active_cart(db, user.id, for_update=for_update)
    if cart is not None:
        return cart

    cart = Cart(user_id=user.id, restaurant_id=None, status="active")
    db.add(cart)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_cart = _load_active_cart(db, user.id, for_update=for_update)
        if existing_cart is not None:
            return existing_cart
        raise
    return _load_active_cart(db, user.id, for_update=for_update)  # type: ignore[return-value]


def add_cart_item(db: Session, user: User, payload: AddCartItemRequest) -> Cart:
    """Validate diner safety and add or merge an item into the user's active cart."""
    cart = get_or_create_active_cart(db, user, for_update=True)
    if cart.status != "active":
        raise CartValidationError("Cart is no longer active.")

    dish = db.scalar(
        select(Dish)
        .options(selectinload(Dish.restaurant))
        .where(Dish.id == payload.dish_id)
    )
    if dish is None:
        raise CartNotFoundError(f"Dish '{payload.dish_id}' not found.")

    if not dish.restaurant.is_open:
        raise CartValidationError(
            f"Restaurant '{dish.restaurant.name}' is currently closed."
        )

    if payload.diner_type == "self":
        diner_name = payload.diner_name or (user.name.strip() if user.name and user.name.strip() else "Self")
        effective_diet = user.diet
        effective_allergens = normalize_allergens(user.allergens or [])
    else:
        assert payload.diner_name is not None and payload.diet is not None and payload.allergens is not None
        diner_name = payload.diner_name
        effective_diet = payload.diet
        effective_allergens = normalize_allergens(payload.allergens)

    validate_dish_for_diner(
        dish,
        effective_diet,
        effective_allergens,
        max_spice_level=payload.max_spice_level,
    )

    if cart.restaurant_id is not None and cart.restaurant_id != dish.restaurant_id:
        raise CartConflictError(
            "Cart already contains items from another restaurant. Clear the cart before ordering from a different restaurant."
        )

    if cart.restaurant_id is None:
        cart.restaurant_id = dish.restaurant_id

    existing_item = next(
        (
            item
            for item in cart.items
            if item.dish_id == dish.id
            and item.diner_type == payload.diner_type
            and item.diner_name == diner_name
            and item.diet == effective_diet
            and normalize_allergens(item.allergens or []) == effective_allergens
            and item.max_spice_level == payload.max_spice_level
        ),
        None,
    )

    if existing_item is not None:
        new_quantity = existing_item.quantity + payload.quantity
        if new_quantity > MAX_ITEM_QUANTITY:
            raise CartValidationError(
                f"Total quantity for an item cannot exceed {MAX_ITEM_QUANTITY}."
            )
        existing_item.quantity = new_quantity
    else:
        db.add(
            CartItem(
                cart_id=cart.id,
                dish_id=dish.id,
                quantity=payload.quantity,
                diner_name=diner_name,
                diner_type=payload.diner_type,
                diet=effective_diet,
                allergens=effective_allergens,
                max_spice_level=payload.max_spice_level,
                unit_price=dish.price,
            )
        )

    db.commit()
    return _load_active_cart(db, user.id)  # type: ignore[return-value]


def update_cart_item_quantity(
    db: Session,
    user: User,
    item_id: str,
    quantity: int,
) -> Cart:
    """Update quantity for an owned active-cart item after locking Cart and revalidating."""
    cart = _load_active_cart(db, user.id, for_update=True)
    if cart is None or cart.status != "active":
        raise CartNotFoundError(f"Cart item '{item_id}' not found.")

    item = next((row for row in cart.items if row.id == item_id), None)
    if item is None:
        raise CartNotFoundError(f"Cart item '{item_id}' not found.")

    if not item.dish.restaurant.is_open:
        raise CartValidationError(
            f"Restaurant '{item.dish.restaurant.name}' is currently closed."
        )

    validate_dish_for_diner(
        item.dish,
        item.diet,
        item.allergens or [],
        max_spice_level=item.max_spice_level,
    )
    item.quantity = quantity
    db.commit()
    return _load_active_cart(db, user.id)  # type: ignore[return-value]


def remove_cart_item(db: Session, user: User, item_id: str) -> Cart:
    """Remove an owned item from the locked active cart and reset restaurant_id if empty."""
    cart = _load_active_cart(db, user.id, for_update=True)
    if cart is None or cart.status != "active":
        raise CartNotFoundError(f"Cart item '{item_id}' not found.")

    item = next((row for row in cart.items if row.id == item_id), None)
    if item is None:
        raise CartNotFoundError(f"Cart item '{item_id}' not found.")

    db.delete(item)
    db.flush()

    remaining_count = db.scalar(
        select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
    )
    if remaining_count is None:
        cart.restaurant_id = None

    db.commit()
    return _load_active_cart(db, user.id)  # type: ignore[return-value]


def clear_cart(db: Session, user: User) -> Cart:
    """Remove all items from the user's locked active cart and reset restaurant_id."""
    cart = get_or_create_active_cart(db, user, for_update=True)
    if cart.status != "active":
        raise CartValidationError("Cart is no longer active.")
    for item in list(cart.items):
        db.delete(item)
    cart.restaurant_id = None
    db.commit()
    return _load_active_cart(db, user.id)  # type: ignore[return-value]
