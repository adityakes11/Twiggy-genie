import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.commerce import CommerceError, add_to_cart, place_order, preview_order
from app.database import Base, resolve_database_url
from app.models import FoodOrder, User
from app.seed import DATA_DIR, seed_database


def test_postgres_confirmation_allows_only_one_simultaneous_order() -> None:
    configured_database_url = os.getenv("TEST_DATABASE_URL")
    if not configured_database_url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated Neon/PostgreSQL test database")
    database_url = resolve_database_url(configured_database_url)
    if make_url(database_url).get_backend_name() != "postgresql":
        pytest.skip("TEST_DATABASE_URL must use PostgreSQL")

    engine = create_engine(
        database_url,
        pool_pre_ping=True,
    )
    user_id: int | None = None
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            seed_database(session, DATA_DIR)
            user = User(
                email=f"phase3-race-{uuid.uuid4().hex}@example.test",
                password_hash="integration-test-only",
                city="Bengaluru",
                diet="veg",
                allergens=[],
                default_budget=500,
            )
            session.add(user)
            session.flush()
            add_to_cart(session, user, "D0001")
            confirmation_id = preview_order(session, user)["confirmation_id"]
            user_id = user.id

        assert user_id is not None
        integration_user_id = user_id
        barrier = threading.Barrier(2)

        def place_once() -> bool:
            with Session(engine) as session:
                user = session.get(User, integration_user_id)
                assert user is not None
                barrier.wait(timeout=20)
                try:
                    place_order(session, user, confirmation_id)
                    session.commit()
                    return True
                except CommerceError:
                    session.rollback()
                    return False

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: place_once(), range(2)))

        assert results.count(True) == 1
        with Session(engine) as session:
            order_count = session.scalar(
                select(func.count())
                .select_from(FoodOrder)
                .where(FoodOrder.user_id == integration_user_id)
            )
        assert order_count == 1
    finally:
        if user_id is not None:
            with Session(engine) as session, session.begin():
                session.execute(delete(User).where(User.id == user_id))
        engine.dispose()
