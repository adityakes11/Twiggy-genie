import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal, create_schema
from app.models import Dish, Restaurant


DATA_DIR = Path(__file__).resolve().parents[2] / "data"
RESTAURANT_FIELDS = {
    "id",
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
}
DISH_FIELDS = {
    "id",
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "price",
    "prep_minutes",
    "rating",
}


def _read_records(path: Path, required_fields: set[str]) -> list[dict[str, Any]]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Unable to read dataset file {path}: {error}") from error

    if not isinstance(records, list):
        raise ValueError(f"Dataset file {path} must contain a JSON array")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"Record {index} in {path} must be a JSON object")
        missing = required_fields.difference(record)
        if missing:
            raise ValueError(
                f"Record {index} in {path} is missing required fields: "
                f"{', '.join(sorted(missing))}"
            )
    return records


def seed_database(session: Session, data_dir: Path = DATA_DIR) -> tuple[int, int]:
    restaurants = _read_records(data_dir / "restaurants.json", RESTAURANT_FIELDS)
    dishes = _read_records(data_dir / "dishes.json", DISH_FIELDS)
    restaurant_ids = {row["id"] for row in restaurants}
    unknown_restaurants = sorted(
        {row["restaurant_id"] for row in dishes}.difference(restaurant_ids)
    )
    if unknown_restaurants:
        raise ValueError(
            "Dishes reference restaurants missing from the dataset: "
            + ", ".join(unknown_restaurants)
        )

    existing_restaurants = {
        row.id: row for row in session.scalars(select(Restaurant)).all()
    }
    for record in restaurants:
        restaurant = existing_restaurants.get(record["id"])
        if restaurant is None:
            restaurant = Restaurant(id=record["id"])
            session.add(restaurant)
        for field in RESTAURANT_FIELDS.difference({"id"}):
            setattr(restaurant, field, record[field])

    session.flush()

    existing_dishes = {row.id: row for row in session.scalars(select(Dish)).all()}
    for record in dishes:
        if not isinstance(record["allergens"], list):
            raise ValueError(f"Dish {record['id']} allergens must be a JSON array")
        dish = existing_dishes.get(record["id"])
        if dish is None:
            dish = Dish(id=record["id"])
            session.add(dish)
        for field in DISH_FIELDS.difference({"id"}):
            setattr(dish, field, record[field])

    session.flush()
    return len(restaurants), len(dishes)


def main() -> None:
    create_schema()
    with SessionLocal.begin() as session:
        restaurant_count, dish_count = seed_database(session)
    print(f"Seeded {restaurant_count} restaurants and {dish_count} dishes.")


if __name__ == "__main__":
    main()
