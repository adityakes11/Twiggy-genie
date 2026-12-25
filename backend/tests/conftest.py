import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


os.environ["TWIGGY_DISABLE_DOTENV"] = "1"
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["LLM_API_KEY"] = ""


@pytest.fixture(scope="session")
def live_client():
    from app.main import app

    with TestClient(app) as client:
        yield client


@pytest.fixture
def commerce_client(live_client):
    from app import mcp_server
    from app.api import get_db
    from app.database import Base
    from app.main import app
    from app.mcp_server import token_verifier
    from app.models import Restaurant, User, UserToken
    from app.seed import DATA_DIR, seed_database

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, DATA_DIR)
        location = session.get(Restaurant, "R001")
        assert location is not None
        users = [
            User(
                email="first@example.test",
                password_hash="not-used-by-commerce-tests",
                city="Bengaluru",
                latitude=location.lat + 0.1,
                longitude=location.lng,
                diet="veg",
                allergens=["peanut"],
                default_budget=500,
            ),
            User(
                email="second@example.test",
                password_hash="not-used-by-commerce-tests",
                city="Bengaluru",
                latitude=location.lat + 0.1,
                longitude=location.lng,
                diet="veg",
                allergens=[],
                default_budget=500,
            ),
        ]
        session.add_all(users)
        session.flush()
        raw_tokens = ["first-test-token", "second-test-token"]
        session.add_all(
            [
                UserToken(
                    user_id=user.id,
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
                )
                for user, token in zip(users, raw_tokens)
            ]
        )
        session.commit()
        user_ids = [user.id for user in users]

    def override_get_db():
        db = Session(engine, expire_on_commit=False)
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    test_session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    original_session_factory = mcp_server.session_factory
    original_verifier_factory = token_verifier.session_factory
    mcp_server.session_factory = test_session_factory
    token_verifier.session_factory = test_session_factory
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield live_client, raw_tokens, user_ids, engine
    finally:
        app.dependency_overrides.clear()
        mcp_server.session_factory = original_session_factory
        token_verifier.session_factory = original_verifier_factory
        engine.dispose()
