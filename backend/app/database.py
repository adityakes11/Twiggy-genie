import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


def resolve_database_url(
    configured_url: str | None,
    app_env: str | None = None,
) -> str:
    is_production = (app_env or "").strip().casefold() in {"prod", "production"}
    database_url = (configured_url or "").strip()
    if not database_url:
        if is_production:
            raise RuntimeError("DATABASE_URL must be set in production")
        return "sqlite:///./twiggy.db"

    if database_url.startswith("postgres://"):
        database_url = "postgresql+psycopg://" + database_url.removeprefix("postgres://")
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url.removeprefix(
            "postgresql://"
        )

    if is_production and not database_url.startswith("postgresql+psycopg://"):
        raise RuntimeError("Production DATABASE_URL must use PostgreSQL with psycopg")
    return database_url


DATABASE_URL = resolve_database_url(
    os.getenv("DATABASE_URL"),
    os.getenv("APP_ENV"),
)
_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def create_schema() -> None:
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
