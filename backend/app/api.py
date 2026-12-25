from typing import Iterator

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.commerce import (
    CommerceError,
    add_to_cart,
    cancel_order,
    confirm_high_value_order,
    get_order_constraints,
    get_menu,
    list_orders,
    place_order,
    preview_order,
    remove_from_cart,
    search_restaurants,
    track_order,
    update_order_constraints,
    update_cart_quantity,
    view_cart,
)
from app.database import SessionLocal
from app.models import User
from app.security import user_for_token


def get_db() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_current_user(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_db),
) -> User:
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A bearer token is required")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(status_code=401, detail="A bearer token is required")

    user = user_for_token(session, token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired bearer token")
    return user


def register_commerce_routes(app: FastAPI) -> None:
    from app.schemas import (
        AddCartItemInput,
        CartOutput,
        HighValueApprovalOutput,
        MenuOutput,
        OrderOutput,
        OrderPreviewOutput,
        OrderConstraintsInput,
        OrderConstraintsOutput,
        PlaceOrderInput,
        RestaurantSearchOutput,
        UpdateCartItemInput,
    )

    router = APIRouter(prefix="/api")

    @router.get(
        "/restaurants",
        response_model=list[RestaurantSearchOutput],
        summary="Search open restaurants and profile-safe dishes",
    )
    def restaurants(
        city: str | None = None,
        cuisine: str | None = None,
        dish_name: str | None = Query(default=None, min_length=1, max_length=200),
        vegetarian_only: bool = False,
        veg_type: str | None = Query(default=None, pattern="^(veg|egg|nonveg)$"),
        jain_friendly: bool = False,
        min_price: int | None = Query(default=None, ge=0),
        max_price: int | None = Query(default=None, ge=0),
        min_rating: float | None = Query(default=None, ge=0, le=5),
        max_eta_minutes: int | None = Query(default=None, ge=0),
        limit: int = Query(default=20, ge=1, le=100),
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return search_restaurants(
                session,
                user,
                city=city,
                cuisine=cuisine,
                dish_name=dish_name,
                vegetarian_only=vegetarian_only,
                veg_type=veg_type,
                jain_friendly=jain_friendly,
                min_price=min_price,
                max_price=max_price,
                min_rating=min_rating,
                max_eta_minutes=max_eta_minutes,
                limit=limit,
                order_session_id=order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get(
        "/restaurants/{restaurant_id}/menu",
        response_model=MenuOutput,
        summary="Get a restaurant menu safe for the user's profile",
    )
    def menu(
        restaurant_id: str,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return get_menu(session, user, restaurant_id, order_session_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get("/cart", response_model=CartOutput)
    def cart(
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        return view_cart(session, user)

    @router.post("/cart/items", response_model=CartOutput)
    def cart_add(
        body: AddCartItemInput,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return add_to_cart(
                session,
                user,
                body.dish_id,
                body.quantity,
                order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.put("/cart/items/{dish_id}", response_model=CartOutput)
    def cart_update(
        dish_id: str,
        body: UpdateCartItemInput,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return update_cart_quantity(
                session,
                user,
                dish_id,
                body.quantity,
                order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.delete("/cart/items/{dish_id}", response_model=CartOutput)
    def cart_remove(
        dish_id: str,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return remove_from_cart(session, user, dish_id, order_session_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post("/orders/preview", response_model=OrderPreviewOutput)
    def order_preview(
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return preview_order(session, user, order_session_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post(
        "/orders/preview/{confirmation_id}/approve-high-value",
        response_model=HighValueApprovalOutput,
    )
    def approve_high_value_order(
        confirmation_id: str,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return confirm_high_value_order(
                session,
                user,
                confirmation_id,
                order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get("/order-constraints", response_model=OrderConstraintsOutput)
    def read_order_constraints(
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return get_order_constraints(session, user, order_session_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.put("/order-constraints", response_model=OrderConstraintsOutput)
    def tighten_order_constraints(
        body: OrderConstraintsInput,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return update_order_constraints(
                session,
                user,
                allergens=body.allergens,
                max_price=body.max_price,
                max_eta_minutes=body.max_eta_minutes,
                diet=body.diet,
                order_session_id=order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post("/orders", response_model=OrderOutput, status_code=201)
    def order_place(
        body: PlaceOrderInput,
        order_session_id: str | None = Header(default=None, alias="X-Order-Session-ID"),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return place_order(
                session,
                user,
                body.confirmation_id,
                order_session_id,
            )
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get("/orders", response_model=list[OrderOutput])
    def orders(
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        return list_orders(session, user)

    @router.get("/orders/{order_id}", response_model=OrderOutput)
    def order_track(
        order_id: int,
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return track_order(session, user, order_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post("/orders/{order_id}/cancel", response_model=OrderOutput)
    def order_cancel(
        order_id: int,
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return cancel_order(session, user, order_id)
        except CommerceError as error:
            raise HTTPException(error.status_code, error.detail) from error

    app.include_router(router)
