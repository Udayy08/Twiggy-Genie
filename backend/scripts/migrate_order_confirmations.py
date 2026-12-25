from datetime import datetime, timezone

from sqlalchemy import Engine, inspect, text

import app.models  # noqa: F401
from app.database import Base, engine


def migrate(target_engine: Engine | None = None) -> None:
    """Safely upgrade an existing order_confirmations table and invalidate legacy tokens.

    Legacy backfill policy for upgraded rows:
    - `delivery_address` is left as NULL.
    - `estimated_delivery_minutes`, `subtotal`, and `delivery_fee` default to 0
      rather than fabricating a monetary breakdown when historical fees are unknown.
    - All unused legacy confirmation tokens (`used_at IS NULL`) are invalidated
      by setting `used_at` to the current UTC timestamp so legacy previews lacking
      persisted delivery/fee snapshots cannot be confirmed.
    """
    db_engine = target_engine or engine
    inspector = inspect(db_engine)
    table_names = inspector.get_table_names()

    if "order_confirmations" not in table_names:
        Base.metadata.create_all(bind=db_engine)
        print("Created missing tables (including order_confirmations).")
        return

    existing_cols = {col["name"] for col in inspector.get_columns("order_confirmations")}
    missing = [
        col
        for col in (
            "delivery_address",
            "estimated_delivery_minutes",
            "subtotal",
            "delivery_fee",
        )
        if col not in existing_cols
    ]
    if not missing:
        print("Migration not needed: order_confirmations is already up to date.")
        return

    now_utc = datetime.now(timezone.utc)
    with db_engine.begin() as conn:
        if "delivery_address" not in existing_cols:
            conn.execute(
                text(
                    "ALTER TABLE order_confirmations "
                    "ADD COLUMN delivery_address VARCHAR(500)"
                )
            )
        if "estimated_delivery_minutes" not in existing_cols:
            conn.execute(
                text(
                    "ALTER TABLE order_confirmations "
                    "ADD COLUMN estimated_delivery_minutes INTEGER NOT NULL DEFAULT 0"
                )
            )
        if "subtotal" not in existing_cols:
            conn.execute(
                text(
                    "ALTER TABLE order_confirmations "
                    "ADD COLUMN subtotal INTEGER NOT NULL DEFAULT 0"
                )
            )
        if "delivery_fee" not in existing_cols:
            conn.execute(
                text(
                    "ALTER TABLE order_confirmations "
                    "ADD COLUMN delivery_fee INTEGER NOT NULL DEFAULT 0"
                )
            )

        conn.execute(
            text("UPDATE order_confirmations SET used_at = :now WHERE used_at IS NULL"),
            {"now": now_utc},
        )

    print(f"Migration applied: added {', '.join(missing)} to order_confirmations.")


if __name__ == "__main__":
    migrate()
