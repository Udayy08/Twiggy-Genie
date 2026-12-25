from typing import Literal

from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator

from app.schemas.eval import DietType

DinerType = Literal["self", "guest"]
SUPPORTED_ALLERGENS = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)
SPICE_LEVEL_LABELS: dict[int, str] = {
    0: "No spice",
    1: "Very mild",
    2: "Mild",
    3: "Medium",
    4: "Hot",
    5: "Very hot",
}


def validate_supported_allergens(allergens: list[str]) -> list[str]:
    """Normalize allergen strings and reject any unsupported allergen values."""
    normalized: set[str] = set()
    for item in allergens:
        cleaned = item.strip().lower()
        if not cleaned or cleaned not in SUPPORTED_ALLERGENS:
            supported = ", ".join(sorted(SUPPORTED_ALLERGENS))
            raise ValueError(
                f"Unsupported allergen '{item}'. Supported values: {supported}."
            )
        normalized.add(cleaned)
    return sorted(normalized)


class AddCartItemRequest(BaseModel):
    """Request payload for adding a dish for a self or guest diner."""

    dish_id: str = Field(..., min_length=1, max_length=10)
    quantity: StrictInt = Field(..., ge=1, le=50)
    diner_type: DinerType = "self"
    diner_name: str | None = Field(default=None, max_length=100)
    diet: DietType | None = None
    allergens: list[str] | None = None
    max_spice_level: StrictInt | None = Field(default=None, ge=0, le=5)

    @field_validator("dish_id")
    @classmethod
    def validate_dish_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("dish_id must not be empty")
        return cleaned

    @model_validator(mode="after")
    def validate_diner_requirements(self) -> "AddCartItemRequest":
        if self.diner_type == "self":
            if self.diet is not None or self.allergens is not None:
                raise ValueError(
                    "Cannot override diet or allergens when diner_type is 'self'."
                )
            if self.diner_name is not None:
                cleaned_name = self.diner_name.strip()
                self.diner_name = cleaned_name or None
        else:
            if self.diner_name is None or not self.diner_name.strip():
                raise ValueError("diner_name is required when diner_type is 'guest'.")
            self.diner_name = self.diner_name.strip()
            if self.diet is None:
                raise ValueError("diet is required when diner_type is 'guest'.")
            if self.allergens is None:
                raise ValueError(
                    "allergens must be explicitly declared when diner_type is 'guest' (use [] if none)."
                )
            self.allergens = validate_supported_allergens(self.allergens)
        return self


class UpdateCartItemRequest(BaseModel):
    """Request payload for updating a cart item's quantity."""

    quantity: StrictInt = Field(..., ge=1, le=50)


class CartItemResponse(BaseModel):
    """Single item in the user's cart with diner requirement snapshot."""

    id: str
    dish_id: str
    dish_name: str
    quantity: int
    unit_price: int
    line_total: int
    diner_type: DinerType
    diner_name: str
    diet: DietType
    allergens: list[str]
    max_spice_level: int | None = None


class CartResponse(BaseModel):
    """Active cart representation with item breakdown and totals."""

    cart_id: str
    restaurant_id: str | None
    restaurant_name: str | None
    status: str
    items: list[CartItemResponse]
    total_items: int = Field(..., ge=0)
    subtotal: int = Field(..., ge=0)
