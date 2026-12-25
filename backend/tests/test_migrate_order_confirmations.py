import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text

from scripts.migrate_order_confirmations import migrate


class TestMigrateOrderConfirmations(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_order_conf_migration.db"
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
        self.assertIn("order_confirmations", inspector.get_table_names())
        cols = {c["name"] for c in inspector.get_columns("order_confirmations")}
        self.assertTrue(
            {
                "delivery_address",
                "estimated_delivery_minutes",
                "subtotal",
                "delivery_fee",
            }.issubset(cols)
        )

    def test_migrate_upgrades_existing_order_confirmations_and_is_idempotent(self):
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE users (
                        id VARCHAR(36) PRIMARY KEY,
                        city VARCHAR(60) NOT NULL,
                        diet VARCHAR(20) NOT NULL,
                        allergens JSON NOT NULL,
                        budget INTEGER NOT NULL,
                        token_hash VARCHAR(64) NOT NULL UNIQUE,
                        is_active BOOLEAN NOT NULL,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE carts (
                        id VARCHAR(36) PRIMARY KEY,
                        user_id VARCHAR(36) NOT NULL REFERENCES users(id),
                        restaurant_id VARCHAR(10),
                        status VARCHAR(20) NOT NULL,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE order_confirmations (
                        id VARCHAR(36) PRIMARY KEY,
                        token_hash VARCHAR(64) NOT NULL UNIQUE,
                        user_id VARCHAR(36) NOT NULL REFERENCES users(id),
                        cart_id VARCHAR(36) NOT NULL REFERENCES carts(id),
                        cart_snapshot_hash VARCHAR(64) NOT NULL,
                        total_amount INTEGER NOT NULL,
                        requires_high_value_ack BOOLEAN NOT NULL,
                        high_value_acknowledged BOOLEAN NOT NULL,
                        expires_at DATETIME NOT NULL,
                        used_at DATETIME,
                        order_id VARCHAR(36),
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, city, diet, allergens, budget, token_hash, is_active) "
                    "VALUES ('u1', 'Bengaluru', 'veg', '[]', 500, 'uhash1', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO carts (id, user_id, restaurant_id, status) "
                    "VALUES ('c1', 'u1', NULL, 'active')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO order_confirmations "
                    "(id, token_hash, user_id, cart_id, cart_snapshot_hash, total_amount, requires_high_value_ack, high_value_acknowledged, expires_at, used_at) "
                    "VALUES ('oc1', 'thash1', 'u1', 'c1', 'shash1', 900, 0, 0, '2026-12-25 15:00:00', NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO order_confirmations "
                    "(id, token_hash, user_id, cart_id, cart_snapshot_hash, total_amount, requires_high_value_ack, high_value_acknowledged, expires_at, used_at) "
                    "VALUES ('oc2', 'thash2', 'u1', 'c1', 'shash2', 1200, 0, 0, '2026-12-25 15:00:00', '2026-12-25 14:05:00')"
                )
            )

        # Upgrade existing table, then re-run to verify idempotency
        migrate(self.engine)

        with self.engine.connect() as conn:
            oc1_first = conn.execute(
                text(
                    "SELECT id, total_amount, delivery_address, estimated_delivery_minutes, subtotal, delivery_fee, used_at "
                    "FROM order_confirmations WHERE id = 'oc1'"
                )
            ).one()
            oc2_first = conn.execute(
                text(
                    "SELECT id, total_amount, delivery_address, estimated_delivery_minutes, subtotal, delivery_fee, used_at "
                    "FROM order_confirmations WHERE id = 'oc2'"
                )
            ).one()

        # Unused legacy token was invalidated and no monetary breakdown was fabricated
        self.assertEqual(oc1_first[:6], ("oc1", 900, None, 0, 0, 0))
        self.assertIsNotNone(oc1_first[6])

        # Already-used confirmation kept its original used_at timestamp
        self.assertEqual(oc2_first, ("oc2", 1200, None, 0, 0, 0, "2026-12-25 14:05:00"))

        # Re-running migration does not change results or add duplicate columns
        migrate(self.engine)

        inspector = inspect(self.engine)
        cols = [c["name"] for c in inspector.get_columns("order_confirmations")]
        for col in (
            "delivery_address",
            "estimated_delivery_minutes",
            "subtotal",
            "delivery_fee",
        ):
            self.assertEqual(cols.count(col), 1)

        with self.engine.connect() as conn:
            oc1_second = conn.execute(
                text(
                    "SELECT id, total_amount, delivery_address, estimated_delivery_minutes, subtotal, delivery_fee, used_at "
                    "FROM order_confirmations WHERE id = 'oc1'"
                )
            ).one()
            oc2_second = conn.execute(
                text(
                    "SELECT id, total_amount, delivery_address, estimated_delivery_minutes, subtotal, delivery_fee, used_at "
                    "FROM order_confirmations WHERE id = 'oc2'"
                )
            ).one()
            self.assertEqual(oc1_second, oc1_first)
            self.assertEqual(oc2_second, oc2_first)


if __name__ == "__main__":
    unittest.main()
