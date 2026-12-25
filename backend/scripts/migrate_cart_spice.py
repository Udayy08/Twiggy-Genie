from sqlalchemy import Engine, inspect, text

import app.models  # noqa: F401
from app.database import Base, engine


def migrate(target_engine: Engine | None = None) -> None:
    """Safely add cart_items.max_spice_level to an existing SQLite database."""
    db_engine = target_engine or engine
    inspector = inspect(db_engine)
    table_names = inspector.get_table_names()

    if "cart_items" not in table_names:
        Base.metadata.create_all(bind=db_engine)
        print("Created missing tables (including cart_items with max_spice_level).")
        return

    columns = {col["name"] for col in inspector.get_columns("cart_items")}
    if "max_spice_level" in columns:
        print("Migration not needed: cart_items.max_spice_level already exists.")
        return

    with db_engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE cart_items "
                "ADD COLUMN max_spice_level INTEGER "
                "CONSTRAINT ck_cart_items_max_spice_level "
                "CHECK (max_spice_level IS NULL OR (max_spice_level >= 0 AND max_spice_level <= 5))"
            )
        )
    print("Migration applied: added cart_items.max_spice_level.")


if __name__ == "__main__":
    migrate()
