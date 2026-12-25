import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text

from scripts.migrate_order_lifecycle import (
    LIFECYCLE_TIMESTAMP_COLUMNS,
    _timestamp_column_type,
    migrate,
)


class TestMigrateOrderLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_order_lifecycle_migration.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(self.engine, "connect")
        def _enable_fk(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_migrate_creates_tables_on_fresh_database(self):
        migrate(self.engine)
        inspector = inspect(self.engine)
        self.assertIn("orders", inspector.get_table_names())
        cols = {c["name"] for c in inspector.get_columns("orders")}
        self.assertTrue(set(LIFECYCLE_TIMESTAMP_COLUMNS).issubset(cols))

    def test_migrate_upgrades_existing_orders_and_is_idempotent(self):
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE orders (
                        id VARCHAR(36) PRIMARY KEY,
                        user_id VARCHAR(36),
                        cart_id VARCHAR(36) UNIQUE,
                        restaurant_id VARCHAR(10),
                        restaurant_name VARCHAR(160) NOT NULL,
                        city VARCHAR(60) NOT NULL,
                        status VARCHAR(30) NOT NULL,
                        delivery_address VARCHAR(500),
                        estimated_delivery_minutes INTEGER NOT NULL,
                        total_items INTEGER NOT NULL,
                        subtotal INTEGER NOT NULL,
                        delivery_fee INTEGER NOT NULL,
                        total_amount INTEGER NOT NULL,
                        cancelled_at DATETIME,
                        cancellation_reason VARCHAR(255),
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO orders "
                    "(id, restaurant_name, city, status, estimated_delivery_minutes, total_items, subtotal, delivery_fee, total_amount) "
                    "VALUES ('o1', 'Green Leaf', 'Bengaluru', 'PLACED', 25, 1, 200, 0, 200)"
                )
            )

        migrate(self.engine)
        migrate(self.engine)

        inspector = inspect(self.engine)
        cols = [c["name"] for c in inspector.get_columns("orders")]
        for col in LIFECYCLE_TIMESTAMP_COLUMNS:
            self.assertEqual(cols.count(col), 1)

        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id, status, total_amount, accepted_at, preparing_at, out_for_delivery_at, delivered_at "
                    "FROM orders WHERE id = 'o1'"
                )
            ).one()
            self.assertEqual(row, ("o1", "PLACED", 200, None, None, None, None))

    def test_timestamp_column_type_is_dialect_aware(self):
        self.assertEqual(_timestamp_column_type("sqlite"), "DATETIME")
        self.assertEqual(_timestamp_column_type("postgresql"), "TIMESTAMP WITH TIME ZONE")


if __name__ == "__main__":
    unittest.main()
