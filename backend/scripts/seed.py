import json
from pathlib import Path

from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.models import Dish, Restaurant, User  # noqa: F401

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def load_json(filename: str):
    path = DATA_DIR / filename
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def seed_restaurants(db, records):
    for item in records:
        existing = db.get(Restaurant, item["id"])
        if existing is None:
            db.add(Restaurant(**item))
        else:
            for key, value in item.items():
                setattr(existing, key, value)
    db.commit()


def seed_dishes(db, records):
    for item in records:
        existing = db.get(Dish, item["id"])
        if existing is None:
            db.add(Dish(**item))
        else:
            for key, value in item.items():
                setattr(existing, key, value)
    db.commit()


def main():
    restaurants = load_json("restaurants.json")
    dishes = load_json("dishes.json")

    Base.metadata.create_all(bind=engine)

    with SessionLocal() as db:
        seed_restaurants(db, restaurants)
        seed_dishes(db, dishes)

        restaurant_count = len(db.scalars(select(Restaurant.id)).all())
        dish_count = len(db.scalars(select(Dish.id)).all())
        missing_restaurants = db.scalars(
            select(Dish.id).where(~Dish.restaurant_id.in_(select(Restaurant.id)))
        ).all()

        print("Dataset seeding completed.")
        print(f"Restaurants in database: {restaurant_count}")
        print(f"Dishes in database: {dish_count}")
        print(f"Dishes with missing restaurant: {len(missing_restaurants)}")

        if restaurant_count != len(restaurants) or dish_count != len(dishes):
            raise SystemExit("Seed verification failed: record counts do not match source files.")
        if missing_restaurants:
            raise SystemExit("Seed verification failed: some dishes reference missing restaurants.")


if __name__ == "__main__":
    main()
