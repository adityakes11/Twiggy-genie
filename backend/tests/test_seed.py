from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Dish, Restaurant
from app.seed import DATA_DIR, seed_database


def test_seed_loads_dataset_and_can_be_repeated() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        assert seed_database(session, DATA_DIR) == (120, 3000)
        session.commit()

        assert session.scalar(select(func.count()).select_from(Restaurant)) == 120
        assert session.scalar(select(func.count()).select_from(Dish)) == 3000
        assert session.get(Restaurant, "R001") is not None
        dish = session.get(Dish, "D0001")
        assert dish is not None
        assert dish.restaurant_id == "R001"

        assert seed_database(session, DATA_DIR) == (120, 3000)
        session.commit()
        assert session.scalar(select(func.count()).select_from(Restaurant)) == 120
        assert session.scalar(select(func.count()).select_from(Dish)) == 3000

    engine.dispose()


def test_seed_rejects_missing_required_dataset_fields(tmp_path: Path) -> None:
    (tmp_path / "restaurants.json").write_text('[{"id": "R001"}]', encoding="utf-8")
    (tmp_path / "dishes.json").write_text("[]", encoding="utf-8")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        try:
            seed_database(session, tmp_path)
        except ValueError as error:
            assert "missing required fields" in str(error)
        else:
            raise AssertionError("Invalid dataset should be rejected")

    engine.dispose()
