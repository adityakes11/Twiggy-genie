from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app.database import Base, resolve_database_url
from app.models import (
    GenieConversation,
    OrderConfirmation,
    OrderSessionConstraints,
    User,
    UserOrderConstraints,
)


@pytest.mark.parametrize(
    ("configured_url", "expected_url"),
    [
        (
            "postgres://user:password@host/db?sslmode=require",
            "postgresql+psycopg://user:password@host/db?sslmode=require",
        ),
        (
            "postgresql://user:password@host/db?sslmode=require",
            "postgresql+psycopg://user:password@host/db?sslmode=require",
        ),
    ],
)
def test_postgres_urls_use_installed_psycopg_driver(
    configured_url: str,
    expected_url: str,
) -> None:
    assert resolve_database_url(configured_url) == expected_url


def test_production_requires_a_postgres_database() -> None:
    with pytest.raises(RuntimeError, match="DATABASE_URL must be set"):
        resolve_database_url(None, "production")

    with pytest.raises(RuntimeError, match="must use PostgreSQL"):
        resolve_database_url("sqlite:///./twiggy.db", "production")


def test_genie_and_order_state_survive_database_engine_restart(tmp_path) -> None:
    database_url = URL.create(
        "sqlite",
        database=str(tmp_path / "restart-persistence.db"),
    )
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        user = User(
            email="restart@example.test",
            password_hash="test-hash",
            city="Bengaluru",
            diet="veg",
            allergens=["peanut"],
            default_budget=500,
        )
        session.add(user)
        session.flush()
        user_id = user.id
        confirmation_id = "persisted-preview"
        order_session_id = "persisted-order-session"
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        session.add_all(
            [
                UserOrderConstraints(user_id=user_id, allergens=["peanut", "shellfish"]),
                OrderSessionConstraints(
                    user_id=user_id,
                    session_id=order_session_id,
                    diet="veg",
                    max_price=300,
                    max_eta_minutes=30,
                    expires_at=expires_at,
                ),
                OrderConfirmation(
                    id=confirmation_id,
                    user_id=user_id,
                    cart_hash="persisted-cart-hash",
                    total=250,
                    expires_at=expires_at,
                ),
                GenieConversation(
                    id="persisted-conversation",
                    user_id=user_id,
                    order_session_id=order_session_id,
                    messages=[{"role": "user", "content": "under 300"}],
                    pending_confirmation_id=confirmation_id,
                    pending_preview={"total": 250},
                ),
            ]
        )
        session.commit()

    engine.dispose()
    restarted_engine = create_engine(database_url)
    try:
        with Session(restarted_engine) as session:
            conversation = session.get(GenieConversation, "persisted-conversation")
            assert conversation is not None
            assert conversation.pending_confirmation_id == confirmation_id
            assert conversation.pending_preview == {"total": 250}
            assert session.get(OrderConfirmation, confirmation_id) is not None

            order_constraints = session.get(
                OrderSessionConstraints,
                (user_id, order_session_id),
            )
            assert order_constraints is not None
            assert order_constraints.max_price == 300
            assert order_constraints.max_eta_minutes == 30
            assert session.get(UserOrderConstraints, user_id).allergens == [
                "peanut",
                "shellfish",
            ]
    finally:
        restarted_engine.dispose()


def test_authenticated_api_responses_are_not_cacheable(live_client) -> None:
    response = live_client.get("/api/profile")

    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store"
