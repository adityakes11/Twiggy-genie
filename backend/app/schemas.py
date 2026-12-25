from datetime import datetime
from typing import Literal

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DishOutput(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class RestaurantOutput(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    price_band: int
    dishes: list[DishOutput]


class RestaurantSearchOutput(RestaurantOutput):
    estimated_delivery_minutes: int


class MenuOutput(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    price_band: int
    dishes: list[DishOutput]


class CartItemOutput(BaseModel):
    dish: DishOutput
    quantity: int
    line_total: int


class CartOutput(BaseModel):
    id: int | None
    restaurant_id: str | None
    restaurant_name: str | None
    status: str
    items: list[CartItemOutput]
    total: int


class AddCartItemInput(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=99)


class UpdateCartItemInput(BaseModel):
    quantity: int = Field(ge=1, le=99)


class OrderPreviewOutput(BaseModel):
    confirmation_id: str
    expires_at: datetime
    requires_additional_confirmation: bool
    cart: CartOutput


class PlaceOrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str


class HighValueApprovalOutput(BaseModel):
    confirmation_id: str
    confirmed: bool
    confirmed_at: datetime


class OrderConstraintsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allergens: list[str] | None = None
    max_price: int | None = Field(default=None, ge=0)
    max_eta_minutes: int | None = Field(default=None, ge=0)
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None

    @field_validator("allergens")
    @classmethod
    def clean_allergens(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip().casefold() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("Allergen names cannot be empty")
        return cleaned

    @model_validator(mode="after")
    def require_a_constraint(self):
        if not any(
            getattr(self, field) is not None
            for field in ("allergens", "max_price", "max_eta_minutes", "diet")
        ):
            raise ValueError("At least one constraint must be provided")
        return self


class OrderConstraintsOutput(BaseModel):
    additional_allergens: list[str]
    max_price: int | None
    max_eta_minutes: int | None
    diet_restriction: Literal["veg", "jain", "eggetarian", "nonveg"] | None


class OrderItemOutput(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int


class OrderOutput(BaseModel):
    id: int
    restaurant_id: str
    status: str
    total: int
    created_at: datetime
    items: list[OrderItemOutput]


class GenieChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = Field(default=None, min_length=16, max_length=64)
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def clean_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty")
        return cleaned


class GenieSessionOutput(BaseModel):
    conversation_id: str


class ProfileFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str | None = Field(default=None, min_length=3, max_length=500)
    city: str = Field(min_length=1, max_length=100)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, ge=0)

    @field_validator("city")
    @classmethod
    def clean_city(cls, value: str) -> str:
        return value.strip()

    @field_validator("allergens")
    @classmethod
    def clean_allergens(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().casefold() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("Allergen names cannot be empty")
        return cleaned

    @model_validator(mode="after")
    def coordinates_are_a_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must be supplied together")
        return self


class SignupInput(ProfileFields):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    address: str = Field(min_length=3, max_length=500)

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("A valid email address is required")
        return normalized

    @field_validator("address")
    @classmethod
    def clean_address(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Address must contain at least three characters")
        return cleaned


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("A valid email address is required")
        return normalized


class EvalTokenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(min_length=1, max_length=100)
    budget: int = Field(default=500, ge=0)

    @field_validator("allergens")
    @classmethod
    def clean_allergens(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().casefold() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("Allergen names cannot be empty")
        return cleaned

    @field_validator("city")
    @classmethod
    def clean_city(cls, value: str) -> str:
        return value.strip()


class ProfileUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str | None = Field(default=None, min_length=3, max_length=500)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, ge=0)

    @field_validator("allergens")
    @classmethod
    def clean_allergens(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip().casefold() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("Allergen names cannot be empty")
        return cleaned

    @model_validator(mode="after")
    def coordinates_are_updated_together(self):
        coordinates = {"latitude", "longitude"}.intersection(self.model_fields_set)
        if coordinates and coordinates != {"latitude", "longitude"}:
            raise ValueError("Update latitude and longitude together")
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must both be null or both be set")
        return self


class ProfileOutput(BaseModel):
    id: int
    email: str
    address: str | None
    city: str
    latitude: float | None
    longitude: float | None
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str]
    default_budget: int


class AuthTokenOutput(BaseModel):
    token: str
    profile: ProfileOutput


class EvalTokenOutput(BaseModel):
    token: str


