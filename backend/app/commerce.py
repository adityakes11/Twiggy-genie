import hashlib
import json
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Cart,
    CartItem,
    Dish,
    FoodOrder,
    HighValueOrderApproval,
    OrderSessionConstraints,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
    UserOrderConstraints,
)

ORDER_SESSION_TTL = timedelta(minutes=30)
DEFAULT_ORDER_SESSION_ID = "external-default"
_ORDER_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DIET_RESTRICTION_RANK = {
    "jain": 0,
    "veg": 1,
    "eggetarian": 2,
    "nonveg": 3,
}


class CommerceError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _allowed_for_profile(
    dish: Dish,
    user: User,
    additional_allergens: frozenset[str] = frozenset(),
    session_diet: str | None = None,
) -> bool:
    allergens = dish.allergens
    profile_allergens = user.allergens
    if (
        not isinstance(allergens, list)
        or not isinstance(profile_allergens, list)
        or not isinstance(dish.veg_type, str)
        or dish.veg_type not in {"veg", "egg", "nonveg"}
        or not isinstance(dish.jain_friendly, bool)
    ):
        return False
    if any(not isinstance(item, str) for item in allergens + profile_allergens):
        return False
    user_allergens = {item.casefold() for item in profile_allergens}
    user_allergens.update(additional_allergens)
    if user_allergens.intersection(item.casefold() for item in allergens):
        return False

    effective_diet = user.diet
    if session_diet is not None:
        if session_diet not in _DIET_RESTRICTION_RANK:
            return False
        if (
            _DIET_RESTRICTION_RANK[session_diet]
            < _DIET_RESTRICTION_RANK.get(user.diet, len(_DIET_RESTRICTION_RANK))
        ):
            effective_diet = session_diet

    if effective_diet in {"veg", "jain"} and dish.veg_type != "veg":
        return False
    if effective_diet == "eggetarian" and dish.veg_type == "nonveg":
        return False
    if effective_diet == "jain" and dish.jain_friendly is not True:
        return False
    return isinstance(user.diet, str) and user.diet in {
        "veg",
        "jain",
        "eggetarian",
        "nonveg",
    }


def _lock_user(session: Session, user: User) -> None:
    session.execute(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def _constraint_state(
    session: Session,
    user_id: int,
    order_session_id: str | None = None,
) -> tuple[frozenset[str], int | None, int | None, str | None]:
    session_id = _validated_order_session_id(order_session_id)
    constraints = session.get(UserOrderConstraints, user_id)
    allergens = constraints.allergens if constraints is not None else []
    if (
        not isinstance(allergens, list)
        or any(not isinstance(allergen, str) or not allergen.strip() for allergen in allergens)
    ):
        raise CommerceError(409, "Stored ordering constraints are invalid")

    session_constraints = session.get(
        OrderSessionConstraints,
        (user_id, session_id),
    )
    max_price: int | None = None
    max_eta_minutes: int | None = None
    diet: str | None = None
    if session_constraints is not None:
        if (
            session_constraints.max_price is not None
            and (
                not isinstance(session_constraints.max_price, int)
                or session_constraints.max_price < 0
            )
            or session_constraints.max_eta_minutes is not None
            and (
                not isinstance(session_constraints.max_eta_minutes, int)
                or session_constraints.max_eta_minutes < 0
            )
            or session_constraints.diet is not None
            and session_constraints.diet not in _DIET_RESTRICTION_RANK
        ):
            raise CommerceError(409, "Stored ordering constraints are invalid")
        now = datetime.now(timezone.utc)
        if _utc_datetime(session_constraints.expires_at) <= now:
            changed = any(
                value is not None
                for value in (
                    session_constraints.max_price,
                    session_constraints.max_eta_minutes,
                    session_constraints.diet,
                )
            )
            session_constraints.max_price = None
            session_constraints.max_eta_minutes = None
            session_constraints.diet = None
            if changed:
                _invalidate_order_confirmations(session, user_id)
        else:
            max_price = session_constraints.max_price
            max_eta_minutes = session_constraints.max_eta_minutes
            diet = session_constraints.diet
        session_constraints.expires_at = now + ORDER_SESSION_TTL

    return (
        frozenset(allergen.strip().casefold() for allergen in allergens),
        max_price,
        max_eta_minutes,
        diet,
    )


def _validated_order_session_id(order_session_id: str | None) -> str:
    session_id = order_session_id or DEFAULT_ORDER_SESSION_ID
    if not _ORDER_SESSION_ID_PATTERN.fullmatch(session_id):
        raise CommerceError(422, "Invalid order session id")
    return session_id


def _invalidate_order_confirmations(session: Session, user_id: int) -> None:
    now = datetime.now(timezone.utc)
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == user_id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.expires_at > now,
        )
        .values(expires_at=now)
    )


def _reset_order_session_constraints(
    session: Session,
    user_id: int,
    order_session_id: str,
) -> None:
    constraints = session.get(
        OrderSessionConstraints,
        (user_id, order_session_id),
    )
    if constraints is not None:
        constraints.max_price = None
        constraints.max_eta_minutes = None
        constraints.diet = None
        constraints.expires_at = datetime.now(timezone.utc) + ORDER_SESSION_TTL


def start_order_session(session: Session, user: User) -> str:
    _lock_user(session, user)
    _invalidate_order_confirmations(session, user.id)
    session_id = secrets.token_urlsafe(32)
    session.add(
        OrderSessionConstraints(
            user_id=user.id,
            session_id=session_id,
            expires_at=datetime.now(timezone.utc) + ORDER_SESSION_TTL,
        )
    )
    session.flush()
    return session_id


def get_order_constraints(
    session: Session,
    user: User,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    allergens, max_price, max_eta_minutes, diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    return {
        "additional_allergens": sorted(allergens),
        "max_price": max_price,
        "max_eta_minutes": max_eta_minutes,
        "diet_restriction": diet,
    }


def update_order_constraints(
    session: Session,
    user: User,
    *,
    allergens: list[str] | None = None,
    max_price: int | None = None,
    max_eta_minutes: int | None = None,
    diet: str | None = None,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    if (
        allergens is None
        and max_price is None
        and max_eta_minutes is None
        and diet is None
    ):
        raise CommerceError(422, "At least one constraint must be provided")
    if allergens is not None and any(
        not isinstance(allergen, str) or not allergen.strip()
        for allergen in allergens
    ):
        raise CommerceError(422, "Allergen names cannot be empty")
    if max_price is not None and max_price < 0:
        raise CommerceError(422, "Maximum price cannot be negative")
    if max_eta_minutes is not None and max_eta_minutes < 0:
        raise CommerceError(422, "Maximum ETA cannot be negative")
    if diet is not None and diet not in _DIET_RESTRICTION_RANK:
        raise CommerceError(422, "Unsupported diet restriction")

    _lock_user(session, user)
    session_id = _validated_order_session_id(order_session_id)
    current_allergens, current_max_price, current_max_eta, current_diet = (
        _constraint_state(session, user.id, session_id)
    )
    user_constraints = session.get(UserOrderConstraints, user.id)
    if user_constraints is None and allergens is not None:
        user_constraints = UserOrderConstraints(user_id=user.id, allergens=[])
        session.add(user_constraints)
    existing_allergens = (
        user_constraints.allergens if user_constraints is not None else []
    )
    if not isinstance(existing_allergens, list) or any(
        not isinstance(allergen, str) or not allergen.strip()
        for allergen in existing_allergens
    ):
        raise CommerceError(409, "Stored ordering constraints are invalid")
    merged_allergens = {allergen.strip().casefold() for allergen in existing_allergens}
    if allergens is not None:
        merged_allergens.update(allergen.strip().casefold() for allergen in allergens)
    if user_constraints is not None:
        user_constraints.allergens = sorted(merged_allergens)

    order_constraints = session.get(
        OrderSessionConstraints,
        (user.id, session_id),
    )
    if order_constraints is None:
        order_constraints = OrderSessionConstraints(
            user_id=user.id,
            session_id=session_id,
            expires_at=datetime.now(timezone.utc) + ORDER_SESSION_TTL,
        )
        session.add(order_constraints)
    if max_price is not None:
        order_constraints.max_price = (
            max_price
            if current_max_price is None
            else min(current_max_price, max_price)
        )
    if max_eta_minutes is not None:
        order_constraints.max_eta_minutes = (
            max_eta_minutes
            if current_max_eta is None
            else min(current_max_eta, max_eta_minutes)
        )
    if diet is not None:
        order_constraints.diet = (
            diet
            if current_diet is None
            else min(
                current_diet,
                diet,
                key=_DIET_RESTRICTION_RANK.__getitem__,
            )
        )
    order_constraints.expires_at = datetime.now(timezone.utc) + ORDER_SESSION_TTL

    if (
        set(merged_allergens) != set(current_allergens)
        or order_constraints.max_price != current_max_price
        or order_constraints.max_eta_minutes != current_max_eta
        or order_constraints.diet != current_diet
    ):
        _invalidate_order_confirmations(session, user.id)

    session.flush()
    return get_order_constraints(session, user, session_id)


def _distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius_km = 6371.0
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lng = math.radians(lng2 - lng1)
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(delta_lng / 2) ** 2
    )
    return 2 * earth_radius_km * math.asin(math.sqrt(min(1.0, haversine)))


def _travel_minutes(
    user_lat: float,
    user_lng: float,
    restaurant: Restaurant,
) -> int:
    distance_km = _distance_km(user_lat, user_lng, restaurant.lat, restaurant.lng)
    return math.ceil(distance_km * 60 / 25)


def _user_coordinates(session: Session, user: User, city: str) -> tuple[float, float]:
    if (
        user.city.casefold() == city.casefold()
        and user.latitude is not None
        and user.longitude is not None
    ):
        return user.latitude, user.longitude

    locations = session.execute(
        select(Restaurant.lat, Restaurant.lng).where(Restaurant.city.ilike(city))
    ).all()
    if not locations:
        raise CommerceError(404, f"No restaurants found in {city}")
    return (
        sum(location.lat for location in locations) / len(locations),
        sum(location.lng for location in locations) / len(locations),
    )


def _cart_eta_minutes(
    session: Session,
    user: User,
    restaurant: Restaurant,
    items: list[tuple[Dish, int]],
) -> int:
    user_lat, user_lng = _user_coordinates(session, user, restaurant.city)
    prep_minutes = sum(dish.prep_minutes * quantity for dish, quantity in items)
    return prep_minutes + _travel_minutes(user_lat, user_lng, restaurant)


def _enforce_cart_constraints(
    session: Session,
    user: User,
    restaurant: Restaurant,
    items: list[tuple[Dish, int]],
    max_price: int | None,
    max_eta_minutes: int | None,
) -> None:
    total = sum(dish.price * quantity for dish, quantity in items)
    if max_price is not None and total > max_price:
        raise CommerceError(422, f"Cart total exceeds the maximum price of ₹{max_price}")
    if (
        max_eta_minutes is not None
        and _cart_eta_minutes(session, user, restaurant, items) > max_eta_minutes
    ):
        raise CommerceError(
            422,
            f"Cart ETA exceeds the maximum of {max_eta_minutes} minutes",
        )


def _dish_data(dish: Dish) -> dict[str, Any]:
    return {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": list(dish.allergens),
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "rating": dish.rating,
    }


def _restaurant_data(
    restaurant: Restaurant,
    dishes: list[Dish],
    user_lat: float,
    user_lng: float,
) -> dict[str, Any]:
    travel_minutes = _travel_minutes(user_lat, user_lng, restaurant)
    eta = min(dish.prep_minutes + travel_minutes for dish in dishes)
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "is_open": restaurant.is_open,
        "price_band": restaurant.price_band,
        "estimated_delivery_minutes": eta,
        "dishes": [_dish_data(dish) for dish in dishes],
    }


def search_restaurants(
    session: Session,
    user: User,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    dish_name: str | None = None,
    vegetarian_only: bool = False,
    veg_type: str | None = None,
    jain_friendly: bool = False,
    min_price: int | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    limit: int = 20,
    order_session_id: str | None = None,
) -> list[dict[str, Any]]:
    search_city = city or user.city
    user_lat, user_lng = _user_coordinates(session, user, search_city)
    additional_allergens, stored_max_price, stored_max_eta, session_diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    if stored_max_price is not None:
        max_price = (
            stored_max_price
            if max_price is None
            else min(max_price, stored_max_price)
        )
    if stored_max_eta is not None:
        max_eta_minutes = (
            stored_max_eta
            if max_eta_minutes is None
            else min(max_eta_minutes, stored_max_eta)
        )
    query = select(Restaurant).where(
        Restaurant.city.ilike(search_city),
        Restaurant.is_open.is_(True),
    )
    if cuisine:
        query = query.where(Restaurant.cuisine.ilike(cuisine))
    normalized_dish_name = dish_name.strip().casefold() if dish_name else None
    if min_rating is not None:
        query = query.where(Restaurant.rating >= min_rating)

    restaurants = session.scalars(query.order_by(Restaurant.rating.desc())).all()
    results: list[dict[str, Any]] = []
    for restaurant in restaurants:
        dishes = session.scalars(
            select(Dish)
            .where(Dish.restaurant_id == restaurant.id)
            .order_by(Dish.rating.desc(), Dish.id)
        ).all()
        matching_dishes = [
            dish
            for dish in dishes
            if _allowed_for_profile(dish, user, additional_allergens, session_diet)
            and (
                normalized_dish_name is None
                or normalized_dish_name in dish.name.casefold()
            )
            and (not vegetarian_only or dish.veg_type == "veg")
            and (veg_type is None or dish.veg_type == veg_type)
            and (not jain_friendly or dish.jain_friendly is True)
            and (min_price is None or dish.price >= min_price)
            and (max_price is None or dish.price <= max_price)
            and (
                max_eta_minutes is None
                or dish.prep_minutes + _travel_minutes(user_lat, user_lng, restaurant)
                <= max_eta_minutes
            )
        ]
        if matching_dishes:
            results.append(
                _restaurant_data(restaurant, matching_dishes, user_lat, user_lng)
            )
        if len(results) >= limit:
            break
    return results


def get_menu(
    session: Session,
    user: User,
    restaurant_id: str,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    restaurant = session.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise CommerceError(404, "Restaurant not found")
    dishes = session.scalars(
        select(Dish)
        .where(Dish.restaurant_id == restaurant_id)
        .order_by(Dish.id)
    ).all()
    additional_allergens, max_price, max_eta_minutes, session_diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    user_lat, user_lng = _user_coordinates(session, user, restaurant.city)
    safe_dishes = [
        dish
        for dish in dishes
        if _allowed_for_profile(dish, user, additional_allergens, session_diet)
        and (max_price is None or dish.price <= max_price)
        and (
            max_eta_minutes is None
            or dish.prep_minutes
            + _travel_minutes(user_lat, user_lng, restaurant)
            <= max_eta_minutes
        )
    ]
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "is_open": restaurant.is_open,
        "price_band": restaurant.price_band,
        "dishes": [_dish_data(dish) for dish in safe_dishes],
    }


def _active_cart(session: Session, user_id: int) -> Cart | None:
    return session.scalar(
        select(Cart)
        .where(Cart.user_id == user_id, Cart.status == "active")
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .order_by(Cart.id.desc())
        .limit(1)
        .with_for_update()
    )


def _cart_data(session: Session, cart: Cart | None) -> dict[str, Any]:
    if cart is None:
        return {
            "id": None,
            "restaurant_id": None,
            "restaurant_name": None,
            "status": "empty",
            "items": [],
            "total": 0,
        }
    restaurant = (
        session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    )
    items = [
        {
            "dish": _dish_data(item.dish),
            "quantity": item.quantity,
            "line_total": item.dish.price * item.quantity,
        }
        for item in cart.items
    ]
    return {
        "id": cart.id,
        "restaurant_id": cart.restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "status": cart.status,
        "items": items,
        "total": sum(item["line_total"] for item in items),
    }


def view_cart(session: Session, user: User) -> dict[str, Any]:
    return _cart_data(session, _active_cart(session, user.id))


def _require_open_restaurant(restaurant: Restaurant | None) -> Restaurant:
    if restaurant is None:
        raise CommerceError(404, "Restaurant not found")
    if not restaurant.is_open:
        raise CommerceError(409, "Restaurant is closed and cannot take orders")
    return restaurant


def add_to_cart(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int = 1,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    if quantity < 1:
        raise CommerceError(422, "Quantity must be at least one")
    dish = session.get(Dish, dish_id)
    if dish is None:
        raise CommerceError(404, "Dish not found")
    restaurant = _require_open_restaurant(session.get(Restaurant, dish.restaurant_id))
    _lock_user(session, user)
    additional_allergens, max_price, max_eta_minutes, session_diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    if not _allowed_for_profile(dish, user, additional_allergens, session_diet):
        raise CommerceError(422, "Dish does not meet the user's diet or allergen profile")

    cart = _active_cart(session, user.id)
    if cart is not None and cart.restaurant_id not in {None, restaurant.id}:
        raise CommerceError(409, "A cart can contain dishes from only one restaurant")

    item = (
        next((entry for entry in cart.items if entry.dish_id == dish.id), None)
        if cart is not None
        else None
    )
    candidate_items = (
        [
            (entry.dish, entry.quantity)
            for entry in cart.items
            if entry.dish_id != dish.id
        ]
        if cart is not None
        else []
    )
    candidate_items.append((dish, quantity + (item.quantity if item is not None else 0)))
    _enforce_cart_constraints(
        session,
        user,
        restaurant,
        candidate_items,
        max_price,
        max_eta_minutes,
    )
    _invalidate_order_confirmations(session, user.id)

    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=restaurant.id, status="active")
        session.add(cart)
        session.flush()
    else:
        cart.restaurant_id = restaurant.id
    item = next((entry for entry in cart.items if entry.dish_id == dish.id), None)
    if item is None:
        cart.items.append(CartItem(dish_id=dish.id, quantity=quantity))
    else:
        item.quantity += quantity
    session.flush()
    return _cart_data(session, _active_cart(session, user.id))


def update_cart_quantity(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    _lock_user(session, user)
    additional_allergens, max_price, max_eta_minutes, session_diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    if quantity < 1:
        raise CommerceError(422, "Quantity must be at least one")
    cart = _active_cart(session, user.id)
    if cart is None:
        raise CommerceError(404, "No active cart")
    item = next((entry for entry in cart.items if entry.dish_id == dish_id), None)
    if item is None:
        raise CommerceError(404, "Dish is not in the active cart")
    if not _allowed_for_profile(item.dish, user, additional_allergens, session_diet):
        raise CommerceError(422, "Dish does not meet the user's diet or allergen profile")
    restaurant = _require_open_restaurant(session.get(Restaurant, cart.restaurant_id))
    candidate_items = [
        (entry.dish, quantity if entry.dish_id == dish_id else entry.quantity)
        for entry in cart.items
    ]
    _enforce_cart_constraints(
        session,
        user,
        restaurant,
        candidate_items,
        max_price,
        max_eta_minutes,
    )
    _invalidate_order_confirmations(session, user.id)
    item.quantity = quantity
    session.flush()
    return _cart_data(session, _active_cart(session, user.id))


def remove_from_cart(
    session: Session,
    user: User,
    dish_id: str,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    _validated_order_session_id(order_session_id)
    cart = _active_cart(session, user.id)
    if cart is None:
        raise CommerceError(404, "No active cart")
    item = next((entry for entry in cart.items if entry.dish_id == dish_id), None)
    if item is None:
        raise CommerceError(404, "Dish is not in the active cart")
    _invalidate_order_confirmations(session, user.id)
    cart.items.remove(item)
    session.delete(item)
    session.flush()
    remaining = _active_cart(session, user.id)
    if remaining is not None and not remaining.items:
        remaining.status = "empty"
        remaining.restaurant_id = None
        session.flush()
    return _cart_data(session, _active_cart(session, user.id))


def _validated_cart(
    session: Session,
    user: User,
    order_session_id: str | None = None,
) -> tuple[Cart, Restaurant, list[CartItem], int]:
    _lock_user(session, user)
    additional_allergens, max_price, max_eta_minutes, session_diet = _constraint_state(
        session,
        user.id,
        order_session_id,
    )
    cart = _active_cart(session, user.id)
    if cart is None or not cart.items:
        raise CommerceError(409, "Cart is empty")
    restaurant = _require_open_restaurant(session.get(Restaurant, cart.restaurant_id))
    for item in cart.items:
        if not _allowed_for_profile(item.dish, user, additional_allergens, session_diet):
            raise CommerceError(
                422,
                f"Dish {item.dish.id} no longer meets the user's diet or allergen profile",
            )
    total = sum(item.dish.price * item.quantity for item in cart.items)
    _enforce_cart_constraints(
        session,
        user,
        restaurant,
        [(item.dish, item.quantity) for item in cart.items],
        max_price,
        max_eta_minutes,
    )
    return cart, restaurant, cart.items, total


def _cart_hash(
    cart: Cart,
    items: list[CartItem],
    total: int,
    order_session_id: str,
) -> str:
    snapshot = {
        "cart_id": cart.id,
        "restaurant_id": cart.restaurant_id,
        "order_session_id": order_session_id,
        "items": sorted(
            [
                {
                    "dish_id": item.dish_id,
                    "quantity": item.quantity,
                    "unit_price": item.dish.price,
                }
                for item in items
            ],
            key=lambda row: row["dish_id"],
        ),
        "total": total,
    }
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def preview_order(
    session: Session,
    user: User,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    session_id = _validated_order_session_id(order_session_id)
    cart, _, items, total = _validated_cart(session, user, session_id)
    confirmation_id = secrets.token_urlsafe(32)
    created_at = datetime.now(timezone.utc)
    expires_at = created_at + timedelta(minutes=10)
    session.add(
        OrderConfirmation(
            id=confirmation_id,
            user_id=user.id,
            cart_hash=_cart_hash(cart, items, total, session_id),
            total=total,
            created_at=created_at,
            expires_at=expires_at,
        )
    )
    session.flush()
    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at,
        "requires_additional_confirmation": total > 2000,
        "cart": _cart_data(session, cart),
    }


def confirm_high_value_order(
    session: Session,
    user: User,
    confirmation_id: str,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    session_id = _validated_order_session_id(order_session_id)
    confirmation = session.scalar(
        select(OrderConfirmation)
        .where(OrderConfirmation.id == confirmation_id)
        .with_for_update()
    )
    if confirmation is None or confirmation.user_id != user.id:
        raise CommerceError(409, "Invalid order confirmation")
    now = datetime.now(timezone.utc)
    if confirmation.used_at is not None:
        raise CommerceError(409, "Order confirmation has already been used")
    if _utc_datetime(confirmation.expires_at) <= now:
        raise CommerceError(409, "Order confirmation has expired")

    cart, _, items, total = _validated_cart(session, user, session_id)
    if total <= 2000:
        raise CommerceError(409, "Separate confirmation is only required above ₹2,000")
    if (
        confirmation.total != total
        or confirmation.cart_hash != _cart_hash(cart, items, total, session_id)
    ):
        raise CommerceError(409, "Cart changed after preview; preview it again")
    if session.get(HighValueOrderApproval, confirmation_id) is not None:
        raise CommerceError(409, "High-value confirmation has already been recorded")

    session.add(
        HighValueOrderApproval(
            confirmation_id=confirmation_id,
            user_id=user.id,
            confirmed_at=now,
        )
    )
    session.flush()
    return {
        "confirmation_id": confirmation_id,
        "confirmed": True,
        "confirmed_at": now,
    }


def _advance_order_status(order: FoodOrder, now: datetime) -> None:
    elapsed_minutes = max(
        0.0, (now - _utc_datetime(order.created_at)).total_seconds() / 60
    )
    prep_minutes = sum(
        item.dish.prep_minutes * item.quantity for item in order.items
    )
    thresholds = [
        (1, "ACCEPTED"),
        (2, "PREPARING"),
        (2 + prep_minutes, "OUT_FOR_DELIVERY"),
        (12 + prep_minutes, "DELIVERED"),
    ]
    desired_status = "PLACED"
    for threshold, status in thresholds:
        if elapsed_minutes >= threshold:
            desired_status = status
    rank = {
        "PLACED": 0,
        "ACCEPTED": 1,
        "PREPARING": 2,
        "OUT_FOR_DELIVERY": 3,
        "DELIVERED": 4,
        "CANCELLED": 5,
    }
    if rank[desired_status] > rank[order.status]:
        order.status = desired_status
        order.status_updated_at = now


def _order_data(order: FoodOrder) -> dict[str, Any]:
    return {
        "id": order.id,
        "restaurant_id": order.restaurant_id,
        "status": order.status,
        "total": order.total,
        "created_at": order.created_at,
        "items": [
            {
                "dish_id": item.dish_id,
                "dish_name": item.dish_name,
                "unit_price": item.unit_price,
                "quantity": item.quantity,
                "line_total": item.unit_price * item.quantity,
            }
            for item in order.items
        ],
    }


def place_order(
    session: Session,
    user: User,
    confirmation_id: str,
    order_session_id: str | None = None,
) -> dict[str, Any]:
    session_id = _validated_order_session_id(order_session_id)
    confirmation = session.scalar(
        select(OrderConfirmation)
        .where(OrderConfirmation.id == confirmation_id)
        .with_for_update()
    )
    if confirmation is None or confirmation.user_id != user.id:
        raise CommerceError(409, "Invalid order confirmation")
    now = datetime.now(timezone.utc)
    if confirmation.used_at is not None:
        raise CommerceError(409, "Order confirmation has already been used")
    if _utc_datetime(confirmation.expires_at) <= now:
        raise CommerceError(409, "Order confirmation has expired")

    cart, restaurant, items, total = _validated_cart(session, user, session_id)
    if (
        confirmation.total != total
        or confirmation.cart_hash != _cart_hash(cart, items, total, session_id)
    ):
        raise CommerceError(409, "Cart changed after preview; preview it again")
    if total > 2000:
        approval = session.get(HighValueOrderApproval, confirmation_id)
        if approval is None or approval.user_id != user.id:
            raise CommerceError(
                409,
                "Orders above ₹2,000 require user approval in Twiggy Genie. "
                "Open the pending order in Twiggy Genie; external MCP clients "
                "cannot approve high-value orders.",
            )

    order = FoodOrder(
        user_id=user.id,
        restaurant_id=restaurant.id,
        status="PLACED",
        total=total,
        created_at=now,
        status_updated_at=now,
    )
    session.add(order)
    session.flush()
    for item in items:
        session.add(
            OrderItem(
                order_id=order.id,
                dish_id=item.dish_id,
                dish_name=item.dish.name,
                unit_price=item.dish.price,
                quantity=item.quantity,
            )
        )
    confirmation.used_at = now
    cart.status = "checked_out"
    _reset_order_session_constraints(session, user.id, session_id)
    session.flush()
    return {
        "id": order.id,
        "restaurant_id": order.restaurant_id,
        "status": order.status,
        "total": order.total,
        "created_at": order.created_at,
        "items": [
            {
                "dish_id": item.dish_id,
                "dish_name": item.dish_name,
                "unit_price": item.unit_price,
                "quantity": item.quantity,
                "line_total": item.unit_price * item.quantity,
            }
            for item in order.items
        ],
    }


def track_order(
    session: Session,
    user: User,
    order_id: int,
) -> dict[str, Any]:
    order = session.scalar(
        select(FoodOrder)
        .where(FoodOrder.id == order_id, FoodOrder.user_id == user.id)
        .options(selectinload(FoodOrder.items).selectinload(OrderItem.dish))
    )
    if order is None:
        raise CommerceError(404, "Order not found")
    if order.status != "CANCELLED":
        _advance_order_status(order, datetime.now(timezone.utc))
        session.flush()
    return _order_data(order)


def cancel_order(
    session: Session,
    user: User,
    order_id: int,
) -> dict[str, Any]:
    order = session.scalar(
        select(FoodOrder)
        .where(FoodOrder.id == order_id, FoodOrder.user_id == user.id)
        .options(selectinload(FoodOrder.items).selectinload(OrderItem.dish))
    )
    if order is None:
        raise CommerceError(404, "Order not found")
    if order.status != "CANCELLED":
        _advance_order_status(order, datetime.now(timezone.utc))
    if order.status in {"OUT_FOR_DELIVERY", "DELIVERED"}:
        raise CommerceError(409, "Order can no longer be cancelled")
    order.status = "CANCELLED"
    order.status_updated_at = datetime.now(timezone.utc)
    session.flush()
    return _order_data(order)


def list_orders(session: Session, user: User) -> list[dict[str, Any]]:
    orders = session.scalars(
        select(FoodOrder)
        .where(FoodOrder.user_id == user.id)
        .options(selectinload(FoodOrder.items).selectinload(OrderItem.dish))
        .order_by(FoodOrder.created_at.desc())
    ).all()
    result = []
    for order in orders:
        if order.status != "CANCELLED":
            _advance_order_status(order, datetime.now(timezone.utc))
        result.append(_order_data(order))
    return result
