from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base
from app.models import (
    Cart,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
)
from app.models.order import ORDER_STATUSES


class TestOrderModels(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_order_models.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(self.engine, "connect")
        def _enable_fk(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )
        Base.metadata.create_all(bind=self.engine)
        self._seed_base_records()

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _seed_base_records(self):
        with self.SessionLocal() as db:
            user = User(
                id="u1",
                city="Bengaluru",
                diet="veg",
                allergens=[],
                budget=1000,
                token_hash="user-token-hash-1",
                is_active=True,
            )
            restaurant = Restaurant(
                id="R1",
                name="Green Leaf",
                city="Bengaluru",
                cuisine="South Indian",
                description="",
                lat=12.97,
                lng=77.59,
                rating=4.5,
                open_hours="09:00-22:00",
                is_open=True,
                price_band=2,
            )
            dish = Dish(
                id="D1",
                restaurant_id="R1",
                name="Masala Dosa",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                allergens=["dairy"],
                price=180,
                prep_minutes=12,
                rating=4.6,
            )
            cart = Cart(
                id="c1",
                user_id="u1",
                restaurant_id="R1",
                status="checked_out",
            )
            db.add_all([user, restaurant, dish, cart])
            db.commit()

    def test_valid_order_statuses_and_invalid_status_rejected(self):
        for idx, valid_status in enumerate(ORDER_STATUSES):
            with self.subTest(status=valid_status):
                with self.SessionLocal() as db:
                    order = Order(
                        user_id="u1",
                        cart_id=None,
                        restaurant_id="R1",
                        restaurant_name="Green Leaf",
                        city="Bengaluru",
                        status=valid_status,
                        estimated_delivery_minutes=25,
                        total_items=1,
                        subtotal=180,
                        delivery_fee=20,
                        total_amount=200,
                    )
                    db.add(order)
                    db.commit()
                    self.assertEqual(order.status, valid_status)

        with self.SessionLocal() as db:
            bad_order = Order(
                user_id="u1",
                cart_id=None,
                restaurant_id="R1",
                restaurant_name="Green Leaf",
                city="Bengaluru",
                status="INVALID_STATUS",
                estimated_delivery_minutes=25,
                total_items=1,
                subtotal=180,
                delivery_fee=20,
                total_amount=200,
            )
            db.add(bad_order)
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()

    def test_quantity_price_and_spice_constraints(self):
        with self.SessionLocal() as db:
            order = Order(
                id="o1",
                user_id="u1",
                cart_id="c1",
                restaurant_id="R1",
                restaurant_name="Green Leaf",
                city="Bengaluru",
                estimated_delivery_minutes=25,
                total_items=1,
                subtotal=180,
                delivery_fee=0,
                total_amount=180,
            )
            db.add(order)
            db.commit()

            # Invalid quantity (0, 51), negative unit_price, negative line_total, invalid max_spice_level (-1, 6)
            invalid_variants = [
                {"quantity": 0},
                {"quantity": 51},
                {"unit_price": -1},
                {"line_total": -10},
                {"max_spice_level": -1},
                {"max_spice_level": 6},
            ]
            for overrides in invalid_variants:
                with self.subTest(overrides=overrides):
                    kwargs = {
                        "order_id": "o1",
                        "dish_id": "D1",
                        "dish_name": "Masala Dosa",
                        "dish_veg_type": "veg",
                        "dish_spice_level": 2,
                        "dish_allergens": ["dairy"],
                        "quantity": 1,
                        "unit_price": 180,
                        "line_total": 180,
                        "diner_name": None,
                        "diner_type": "self",
                        "diet": "veg",
                        "allergens": [],
                        "max_spice_level": 3,
                    }
                    kwargs.update(overrides)
                    db.add(OrderItem(**kwargs))
                    with self.assertRaises(IntegrityError):
                        db.commit()
                    db.rollback()

    def test_confirmation_token_hash_uniqueness_and_relationships(self):
        expires = datetime.now(timezone.utc) + timedelta(minutes=10)
        with self.SessionLocal() as db:
            c1 = OrderConfirmation(
                token_hash="dup-hash-123",
                user_id="u1",
                cart_id="c1",
                cart_snapshot_hash="snap-hash-1",
                delivery_address="MG Road",
                estimated_delivery_minutes=25,
                subtotal=2500,
                delivery_fee=0,
                total_amount=2500,
                requires_high_value_ack=True,
                expires_at=expires,
            )
            db.add(c1)
            db.commit()
            self.assertEqual(c1.user.id, "u1")
            self.assertEqual(c1.cart.id, "c1")

            c2 = OrderConfirmation(
                token_hash="dup-hash-123",
                user_id="u1",
                cart_id="c1",
                cart_snapshot_hash="snap-hash-1",
                delivery_address="MG Road",
                estimated_delivery_minutes=25,
                subtotal=2500,
                delivery_fee=0,
                total_amount=2500,
                requires_high_value_ack=True,
                expires_at=expires,
            )
            db.add(c2)
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()

    def test_historical_snapshots_survive_catalog_and_user_deletion(self):
        with self.SessionLocal() as db:
            order = Order(
                id="o-hist",
                user_id="u1",
                cart_id="c1",
                restaurant_id="R1",
                restaurant_name="Green Leaf",
                city="Bengaluru",
                estimated_delivery_minutes=25,
                total_items=2,
                subtotal=360,
                delivery_fee=20,
                total_amount=380,
            )
            item = OrderItem(
                id="oi-hist",
                order_id="o-hist",
                dish_id="D1",
                dish_name="Masala Dosa",
                dish_veg_type="veg",
                dish_spice_level=2,
                dish_allergens=["dairy"],
                quantity=2,
                unit_price=180,
                line_total=360,
                diner_name=None,
                diner_type="self",
                diet="veg",
                allergens=["gluten"],
                max_spice_level=2,
            )
            db.add_all([order, item])
            db.commit()

            # Mutate & delete catalog Dish and Restaurant, and delete User
            db.delete(db.get(Cart, "c1"))
            db.delete(db.get(Dish, "D1"))
            db.delete(db.get(Restaurant, "R1"))
            db.delete(db.get(User, "u1"))
            db.commit()

        with self.SessionLocal() as db:
            persisted_order = db.get(Order, "o-hist")
            self.assertIsNotNone(persisted_order)
            self.assertIsNone(persisted_order.user_id)
            self.assertIsNone(persisted_order.restaurant_id)
            self.assertEqual(persisted_order.restaurant_name, "Green Leaf")
            self.assertEqual(persisted_order.total_amount, 380)
            self.assertEqual(len(persisted_order.items), 1)
            persisted_item = persisted_order.items[0]
            self.assertIsNone(persisted_item.dish_id)
            self.assertEqual(persisted_item.dish_name, "Masala Dosa")
            self.assertEqual(persisted_item.dish_allergens, ["dairy"])
            self.assertEqual(persisted_item.unit_price, 180)
            self.assertEqual(persisted_item.line_total, 360)
            self.assertEqual(persisted_item.allergens, ["gluten"])
            self.assertEqual(persisted_item.max_spice_level, 2)


if __name__ == "__main__":
    unittest.main()
