from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.orm import Session

from app.models.catalog import Dish, Restaurant
from app.models.user import User
from app.schemas.restaurant import RestaurantSearchParams


@dataclass(frozen=True, slots=True)
class RestaurantSearchResult:
    """Matching restaurant paired with the minimum prep time of its suitable dishes."""

    restaurant: Restaurant
    min_prep_minutes: int


def _diet_condition(diet: str) -> ColumnElement[bool] | None:
    """Return the SQLAlchemy dish filter for a given diet, or None for unrestricted."""
    normalized = diet.strip().lower()
    if normalized == "veg":
        return Dish.veg_type == "veg"
    if normalized == "jain":
        return and_(Dish.jain_friendly.is_(True), Dish.veg_type == "veg")
    if normalized == "eggetarian":
        return Dish.veg_type.in_(("veg", "egg"))
    if normalized == "nonveg":
        return None
    raise ValueError(f"Unsupported diet value: {diet}")


def _allergen_exclusion_condition(allergens: list[str]) -> ColumnElement[bool] | None:
    """Return a SQL NOT EXISTS predicate excluding dishes with any listed allergen."""
    normalized = [item.strip().lower() for item in allergens if item and item.strip()]
    if not normalized:
        return None

    allergen_elements = (
        func.json_each(Dish.allergens)
        .table_valued("value")
        .alias("dish_allergen")
    )
    return ~exists(
        select(1)
        .select_from(allergen_elements)
        .where(func.lower(allergen_elements.c.value).in_(normalized))
    )


def search_restaurants(
    db: Session,
    user: User,
    params: RestaurantSearchParams,
) -> list[RestaurantSearchResult]:
    """Search open restaurants matching query filters, user diet, and allergen rules."""
    conditions: list[ColumnElement[bool]] = [
        Restaurant.is_open.is_(True),
        func.lower(Restaurant.city) == params.city.strip().lower(),
    ]

    if params.cuisine is not None and params.cuisine.strip():
        conditions.append(
            func.lower(Restaurant.cuisine) == params.cuisine.strip().lower()
        )

    if params.min_rating is not None:
        conditions.append(Restaurant.rating >= params.min_rating)

    if params.max_price is not None:
        conditions.append(Dish.price <= params.max_price)

    user_diet_filter = _diet_condition(user.diet)
    if user_diet_filter is not None:
        conditions.append(user_diet_filter)

    if params.diet is not None:
        requested_diet_filter = _diet_condition(params.diet)
        if requested_diet_filter is not None:
            conditions.append(requested_diet_filter)

    allergen_filter = _allergen_exclusion_condition(user.allergens or [])
    if allergen_filter is not None:
        conditions.append(allergen_filter)

    stmt = (
        select(Restaurant, func.min(Dish.prep_minutes).label("min_prep_minutes"))
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .where(*conditions)
        .group_by(Restaurant.id)
        .order_by(Restaurant.rating.desc(), Restaurant.id.asc())
    )

    rows = db.execute(stmt).all()
    return [
        RestaurantSearchResult(
            restaurant=restaurant,
            min_prep_minutes=min_prep_minutes,
        )
        for restaurant, min_prep_minutes in rows
    ]
