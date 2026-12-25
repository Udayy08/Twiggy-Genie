from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.restaurant import (
    RestaurantResponse,
    RestaurantSearchParams,
    RestaurantSearchResponse,
)
from app.services.eta_service import calculate_delivery_eta_minutes, get_city_centroid
from app.services.restaurant_service import search_restaurants

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("", response_model=RestaurantSearchResponse)
def list_restaurants(
    params: RestaurantSearchParams = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RestaurantSearchResponse:
    """Search open restaurants matching query filters, user diet, allergens, and ETA."""
    matches = search_restaurants(db=db, user=current_user, params=params)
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
