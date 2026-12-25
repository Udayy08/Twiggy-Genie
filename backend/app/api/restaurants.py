from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.cart import DinerType, validate_supported_allergens
from app.schemas.eval import DietType
from app.schemas.restaurant import (
    DishResponse,
    RestaurantMenuResponse,
    RestaurantSearchParams,
    RestaurantSearchResponse,
)
from app.services.restaurant_service import (
    get_restaurant_menu,
    search_restaurants_with_eta,
)

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("", response_model=RestaurantSearchResponse)
def list_restaurants(
    params: RestaurantSearchParams = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RestaurantSearchResponse:
    """Search open restaurants matching query filters, user diet, allergens, and ETA."""
    return search_restaurants_with_eta(db=db, user=current_user, params=params)


@router.get("/{restaurant_id}/menu", response_model=RestaurantMenuResponse)
def get_menu(
    restaurant_id: str,
    max_price: int | None = Query(default=None, gt=0),
    diner_type: DinerType = Query(default="self"),
    diet: DietType | None = Query(default=None),
    allergens: list[str] | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RestaurantMenuResponse:
    """Return a restaurant's menu filtered for the self user or an explicitly specified guest."""
    if diner_type == "self":
        if diet is not None or allergens is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Cannot override diet or allergens when diner_type is 'self'.",
            )
        effective_diet: str | None = None
        effective_allergens: list[str] | None = None
    else:
        if diet is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="diet is required when diner_type is 'guest'.",
            )
        if allergens is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="allergens must be explicitly declared when diner_type is 'guest' (pass allergens= if none).",
            )
        effective_diet = diet
        try:
            effective_allergens = validate_supported_allergens(allergens)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

    result = get_restaurant_menu(
        db=db,
        user=current_user,
        restaurant_id=restaurant_id,
        max_price=max_price,
        diet=effective_diet,
        allergens=effective_allergens,
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Restaurant '{restaurant_id}' not found.",
        )

    restaurant, dishes = result
    dish_responses = [DishResponse.model_validate(dish) for dish in dishes]
    return RestaurantMenuResponse(
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        is_open=restaurant.is_open,
        dishes=dish_responses,
        total=len(dish_responses),
    )
