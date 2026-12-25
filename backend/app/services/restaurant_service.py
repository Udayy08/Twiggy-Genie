from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.orm import Session

from app.models.catalog import Dish, Restaurant
from app.models.user import User
from app.schemas.restaurant import (
    RestaurantResponse,
    RestaurantSearchParams,
    RestaurantSearchResponse,
)
from app.services.eta_service import calculate_delivery_eta_minutes, get_city_centroid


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


def get_restaurant_menu(
    db: Session,
    user: User,
    restaurant_id: str,
    max_price: int | None = None,
    diet: str | None = None,
    allergens: list[str] | None = None,
) -> tuple[Restaurant, list[Dish]] | None:
    """Fetch a restaurant and its eligible dishes filtered by diner diet, allergens, and max_price."""
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        return None

    effective_diet = diet if diet is not None else user.diet
    effective_allergens = allergens if allergens is not None else (user.allergens or [])

    conditions: list[ColumnElement[bool]] = [
        Dish.restaurant_id == restaurant_id,
    ]

    diet_filter = _diet_condition(effective_diet)
    if diet_filter is not None:
        conditions.append(diet_filter)

    allergen_filter = _allergen_exclusion_condition(effective_allergens)
    if allergen_filter is not None:
        conditions.append(allergen_filter)

    if max_price is not None:
        conditions.append(Dish.price <= max_price)

    stmt = (
        select(Dish)
        .where(*conditions)
        .order_by(Dish.rating.desc(), Dish.id.asc())
    )
    dishes = list(db.scalars(stmt).all())
    return restaurant, dishes


def search_restaurants_with_eta(
    db: Session,
    user: User,
    params: RestaurantSearchParams,
) -> RestaurantSearchResponse:
    """Search open restaurants and compute delivery ETA and max_delivery_minutes filtering."""
    matches = search_restaurants(db=db, user=user, params=params)
    if not matches:
        return RestaurantSearchResponse(restaurants=[], total=0)

    user_lat, user_lng = get_city_centroid(db, params.city)

    restaurants: list[RestaurantResponse] = []
    for match in matches:
        eta_minutes = calculate_delivery_eta_minutes(
            min_prep_minutes=match.min_prep_minutes,
            user_lat=user_lat,
            user_lng=user_lng,
            restaurant_lat=match.restaurant.lat,
            restaurant_lng=match.restaurant.lng,
        )
        if (
            params.max_delivery_minutes is not None
            and eta_minutes > params.max_delivery_minutes
        ):
            continue

        restaurants.append(
            RestaurantResponse(
                id=match.restaurant.id,
                name=match.restaurant.name,
                city=match.restaurant.city,
                cuisine=match.restaurant.cuisine,
                rating=match.restaurant.rating,
                price_band=match.restaurant.price_band,
                estimated_delivery_minutes=eta_minutes,
            )
        )

    return RestaurantSearchResponse(
        restaurants=restaurants,
        total=len(restaurants),
    )
