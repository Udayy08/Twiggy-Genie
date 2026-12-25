from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.eval import DietType


class RestaurantSearchParams(BaseModel):
    """Query parameters for filtering and searching restaurants."""

    city: str = Field(..., min_length=1, max_length=60)
    cuisine: str | None = Field(default=None, max_length=80)
    diet: DietType | None = None
    max_price: int | None = Field(default=None, gt=0)
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0)
    max_delivery_minutes: int | None = Field(default=None, gt=0)

    @field_validator("city")
    @classmethod
    def validate_city(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("city must not be empty")
        return cleaned


class RestaurantResponse(BaseModel):
    """Public restaurant representation returned in search results."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    estimated_delivery_minutes: int


class RestaurantSearchResponse(BaseModel):
    """Paginated or bounded list of matching restaurants with total count."""

    restaurants: list[RestaurantResponse]
    total: int = Field(..., ge=0)


class DishResponse(BaseModel):
    """Menu dish representation returned for a restaurant."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class RestaurantMenuResponse(BaseModel):
    """Filtered menu response for a specific restaurant."""

    restaurant_id: str
    restaurant_name: str
    city: str
    cuisine: str
    is_open: bool
    dishes: list[DishResponse]
    total: int = Field(..., ge=0)
