from typing import Literal

from pydantic import BaseModel, Field, field_validator

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]


class EvalTokenRequest(BaseModel):
    diet: DietType
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(..., min_length=1, max_length=60)
    budget: int = Field(..., gt=0)

    @field_validator("city")
    @classmethod
    def validate_city(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("city must not be empty")
        return cleaned


class EvalTokenResponse(BaseModel):
    token: str
