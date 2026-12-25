from sqlalchemy import Engine, inspect, text

import app.models  # noqa: F401
from app.database import Base, engine

LIFECYCLE_TIMESTAMP_COLUMNS = (
    "accepted_at",
    "preparing_at",
    "out_for_delivery_at",
    "delivered_at",
)


def _timestamp_column_type(dialect_name: str) -> str:
    """Return the dialect-appropriate nullable timestamp column type."""
    if dialect_name == "postgresql":
        return "TIMESTAMP WITH TIME ZONE"
    return "DATETIME"


def migrate(target_engine: Engine | None = None) -> None:
    """Safely add lifecycle timestamp columns to an existing orders table."""
    db_engine = target_engine or engine
    inspector = inspect(db_engine)
    table_names = inspector.get_table_names()

    if "orders" not in table_names:
        Base.metadata.create_all(bind=db_engine)
        print("Created missing tables (including orders).")
        return

    existing_cols = {col["name"] for col in inspector.get_columns("orders")}
    missing = [col for col in LIFECYCLE_TIMESTAMP_COLUMNS if col not in existing_cols]
    if not missing:
        print("Migration not needed: orders lifecycle columns are already present.")
        return

    column_type = _timestamp_column_type(db_engine.dialect.name)
    with db_engine.begin() as conn:
        for col in missing:
            conn.execute(text(f"ALTER TABLE orders ADD COLUMN {col} {column_type}"))

    print(f"Migration applied: added {', '.join(missing)} to orders.")


if __name__ == "__main__":
    migrate()
