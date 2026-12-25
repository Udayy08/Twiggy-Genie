import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from scripts.migrate_cart_spice import migrate


class TestMigrateCartSpice(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_migration.db"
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

    def test_migrate_creates_tables_when_missing(self):
        migrate(self.engine)
        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        self.assertIn("carts", tables)
        self.assertIn("cart_items", tables)
        cols = {c["name"] for c in inspector.get_columns("cart_items")}
        self.assertIn("max_spice_level", cols)

    def test_migrate_existing_table_preserves_data_is_idempotent_and_enforces_check(self):
        # Create pre-migration schema without max_spice_level on cart_items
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
                    CREATE TABLE restaurants (
                        id VARCHAR(10) PRIMARY KEY,
                        name VARCHAR(160) NOT NULL,
                        city VARCHAR(60) NOT NULL,
                        cuisine VARCHAR(80) NOT NULL,
                        description VARCHAR(1000) NOT NULL,
                        lat FLOAT NOT NULL,
                        lng FLOAT NOT NULL,
                        rating FLOAT NOT NULL,
                        open_hours VARCHAR(40) NOT NULL,
                        is_open BOOLEAN NOT NULL,
                        price_band INTEGER NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE dishes (
                        id VARCHAR(10) PRIMARY KEY,
                        restaurant_id VARCHAR(10) NOT NULL REFERENCES restaurants(id),
                        name VARCHAR(160) NOT NULL,
                        veg_type VARCHAR(20) NOT NULL,
                        jain_friendly BOOLEAN NOT NULL,
                        spice_level INTEGER NOT NULL,
                        allergens JSON NOT NULL,
                        price INTEGER NOT NULL,
                        prep_minutes INTEGER NOT NULL,
                        rating FLOAT NOT NULL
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
                        restaurant_id VARCHAR(10) REFERENCES restaurants(id),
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
                    CREATE TABLE cart_items (
                        id VARCHAR(36) PRIMARY KEY,
                        cart_id VARCHAR(36) NOT NULL REFERENCES carts(id),
                        dish_id VARCHAR(10) NOT NULL REFERENCES dishes(id),
                        quantity INTEGER NOT NULL,
                        diner_name VARCHAR(100) NOT NULL,
                        diner_type VARCHAR(10) NOT NULL,
                        diet VARCHAR(20) NOT NULL,
                        allergens JSON NOT NULL,
                        unit_price INTEGER NOT NULL,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, city, diet, allergens, budget, token_hash, is_active) "
                    "VALUES ('u1', 'Bengaluru', 'veg', '[]', 500, 'hash1', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO restaurants (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band) "
                    "VALUES ('R1', 'Test Rest', 'Bengaluru', 'Indian', '', 12.9, 77.6, 4.5, '09:00-22:00', 1, 2)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO dishes (id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, price, prep_minutes, rating) "
                    "VALUES ('D1', 'R1', 'Dal', 'veg', 1, 1, '[]', 180, 10, 4.5)"
                )
            )
            conn.execute(
                text("INSERT INTO carts (id, user_id, restaurant_id, status) VALUES ('c1', 'u1', 'R1', 'active')")
            )
            conn.execute(
                text(
                    "INSERT INTO cart_items (id, cart_id, dish_id, quantity, diner_name, diner_type, diet, allergens, unit_price) "
                    "VALUES ('i1', 'c1', 'D1', 2, 'Self', 'self', 'veg', '[]', 180)"
                )
            )

        # First migration run adds column and preserves existing record
        migrate(self.engine)
        # Second migration run is idempotent
        migrate(self.engine)

        inspector = inspect(self.engine)
        cols = [c["name"] for c in inspector.get_columns("cart_items")]
        self.assertEqual(cols.count("max_spice_level"), 1)

        with self.engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, quantity, diner_name, unit_price, max_spice_level FROM cart_items WHERE id = 'i1'")
            ).one()
            self.assertEqual(row, ("i1", 2, "Self", 180, None))

        # Named CHECK constraint rejects -1 and 6, accepts 0 and 5
        for bad_spice in (-1, 6):
            with self.subTest(bad_spice=bad_spice):
                with self.assertRaises(IntegrityError):
                    with self.engine.begin() as conn:
                        conn.execute(
                            text(
                                "INSERT INTO cart_items "
                                "(id, cart_id, dish_id, quantity, diner_name, diner_type, diet, allergens, unit_price, max_spice_level) "
                                "VALUES (:id, 'c1', 'D1', 1, 'Guest', 'guest', 'veg', '[]', 180, :spice)"
                            ),
                            {"id": f"bad_{bad_spice}", "spice": bad_spice},
                        )

        for good_spice in (0, 5):
            with self.subTest(good_spice=good_spice):
                with self.engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO cart_items "
                            "(id, cart_id, dish_id, quantity, diner_name, diner_type, diet, allergens, unit_price, max_spice_level) "
                            "VALUES (:id, 'c1', 'D1', 1, 'Guest', 'guest', 'veg', '[]', 180, :spice)"
                        ),
                        {"id": f"good_{good_spice}", "spice": good_spice},
                    )


if __name__ == "__main__":
    unittest.main()
