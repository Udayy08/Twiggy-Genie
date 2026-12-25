from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.security import hash_access_token
from app.database import Base, get_db
from app.main import app
from app.models import Cart, Dish, Order, OrderConfirmation, Restaurant, User


class TestPlaceOrderApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_place_order.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(self.engine, "connect")
        def _enable_fk(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.TestingSessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )
        Base.metadata.create_all(bind=self.engine)
        self._seed_catalog()

        def override_get_db():
            db = self.TestingSessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _seed_catalog(self):
        with self.TestingSessionLocal() as db:
            restaurant = Restaurant(
                id="R1",
                name="Green Leaf",
                city="Bengaluru",
                cuisine="South Indian",
                description="Fresh",
                lat=12.97,
                lng=77.59,
                rating=4.6,
                open_hours="09:00-23:00",
                is_open=True,
                price_band=2,
            )
            dishes = [
                Dish(
                    id="D1",
                    restaurant_id="R1",
                    name="Masala Dosa",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=1,
                    allergens=["dairy"],
                    price=200,
                    prep_minutes=12,
                    rating=4.5,
                ),
                Dish(
                    id="D2",
                    restaurant_id="R1",
                    name="Special Platter",
                    veg_type="nonveg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=[],
                    price=600,
                    prep_minutes=20,
                    rating=4.8,
                ),
            ]
            db.add(restaurant)
            db.add_all(dishes)
            db.commit()

    def _create_token(self, *, diet="veg", allergens=None, city="Bengaluru", budget=1000):
        resp = self.client.post(
            "/api/eval/token",
            json={
                "diet": diet,
                "allergens": allergens or [],
                "city": city,
                "budget": budget,
            },
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["token"]

    def _preview(self, token: str, delivery_address: str | None = "MG Road, Bengaluru"):
        body = {"delivery_address": delivery_address} if delivery_address is not None else {}
        resp = self.client.post(
            "/api/orders/preview",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_successful_place_order_preserves_snapshots_and_eta(self):
        token = self._create_token(diet="veg", allergens=["peanut"])
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 2, "diner_type": "self", "max_spice_level": 2},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D2",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Alex",
                "diet": "nonveg",
                "allergens": ["soy"],
                "max_spice_level": 3,
            },
            headers={"Authorization": f"Bearer {token}"},
        )

        preview = self._preview(token, delivery_address="Indiranagar, Bengaluru")
        place_resp = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(place_resp.status_code, 200)
        order = place_resp.json()

        self.assertEqual(order["status"], "PLACED")
        self.assertEqual(order["restaurant_id"], "R1")
        self.assertEqual(order["restaurant_name"], "Green Leaf")
        self.assertEqual(order["city"], "Bengaluru")
        self.assertEqual(order["delivery_address"], "Indiranagar, Bengaluru")
        self.assertEqual(
            order["estimated_delivery_minutes"],
            preview["estimated_delivery_minutes"],
        )
        self.assertEqual(order["total_items"], 3)
        self.assertEqual(order["subtotal"], 1000)
        self.assertEqual(order["delivery_fee"], 0)
        self.assertEqual(order["total_amount"], 1000)
        self.assertEqual(len(order["items"]), 2)

        d1_item = next(i for i in order["items"] if i["dish_id"] == "D1")
        self.assertEqual(d1_item["dish_name"], "Masala Dosa")
        self.assertEqual(d1_item["dish_veg_type"], "veg")
        self.assertEqual(d1_item["dish_spice_level"], 1)
        self.assertEqual(d1_item["dish_allergens"], ["dairy"])
        self.assertEqual(d1_item["unit_price"], 200)
        self.assertEqual(d1_item["line_total"], 400)
        self.assertEqual(d1_item["diet"], "veg")
        self.assertEqual(d1_item["allergens"], ["peanut"])
        self.assertEqual(d1_item["max_spice_level"], 2)

        with self.TestingSessionLocal() as db:
            conf = db.scalar(
                select(OrderConfirmation).where(
                    OrderConfirmation.token_hash
                    == hash_access_token(preview["confirmation_token"])
                )
            )
            self.assertIsNotNone(conf.used_at)
            self.assertEqual(conf.order_id, order["id"])
            old_cart = db.get(Cart, conf.cart_id)
            self.assertEqual(old_cart.status, "checked_out")

    def test_cart_mutation_after_checkout_rejected_and_new_cart_created(self):
        token = self._create_token(diet="veg")
        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        old_cart_id = add_resp.json()["cart_id"]
        old_item_id = add_resp.json()["items"][0]["id"]

        preview = self._preview(token)
        self.assertEqual(
            self.client.post(
                "/api/orders/place",
                json={"confirmation_token": preview["confirmation_token"]},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            200,
        )

        # Mutating old checked-out cart item is rejected (404)
        self.assertEqual(
            self.client.patch(
                f"/api/cart/items/{old_item_id}",
                json={"quantity": 2},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(
                f"/api/cart/items/{old_item_id}",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            404,
        )

        # Next GET /api/cart creates a fresh active cart
        new_cart = self.client.get(
            "/api/cart",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        self.assertNotEqual(new_cart["cart_id"], old_cart_id)
        self.assertEqual(new_cart["status"], "active")
        self.assertEqual(new_cart["items"], [])

    def test_token_reuse_and_two_tokens_for_same_cart(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview_1 = self._preview(token)
        preview_2 = self._preview(token)

        first_place = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview_1["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(first_place.status_code, 200)

        # Reusing preview_1 token -> 409
        replay = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview_1["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(replay.status_code, 409)

        # Confirming preview_2 token for the already-checked-out cart -> 409
        second_token_place = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview_2["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(second_token_place.status_code, 409)

        with self.TestingSessionLocal() as db:
            self.assertEqual(len(db.scalars(select(Order)).all()), 1)

    def test_expired_confirmation_rejected_and_cart_remains_active(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self._preview(token)

        with self.TestingSessionLocal() as db:
            conf = db.scalar(select(OrderConfirmation))
            conf.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.commit()

        resp = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 400)

        with self.TestingSessionLocal() as db:
            conf = db.scalar(select(OrderConfirmation))
            cart = db.scalar(select(Cart))
            self.assertIsNone(conf.used_at)
            self.assertEqual(cart.status, "active")

    def test_auth_and_ownership_isolation(self):
        self.assertEqual(
            self.client.post(
                "/api/orders/place",
                json={"confirmation_token": "some-token"},
            ).status_code,
            401,
        )

        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        preview_a = self._preview(token_a)

        resp_b = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview_a["confirmation_token"]},
            headers={"Authorization": f"Bearer {token_b}"},
        )
        self.assertEqual(resp_b.status_code, 404)

    def test_cart_or_catalog_mutation_after_preview_rejected_and_rolled_back(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self._preview(token)

        # Mutate cart after preview
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        resp = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 409)

        # New preview, then mutate catalog dish prep_minutes (affects ETA & hash)
        preview_2 = self._preview(token)
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.prep_minutes = 30
            db.commit()

        resp_2 = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview_2["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp_2.status_code, 409)

        with self.TestingSessionLocal() as db:
            conf_2 = db.scalar(
                select(OrderConfirmation).where(
                    OrderConfirmation.token_hash
                    == hash_access_token(preview_2["confirmation_token"])
                )
            )
            cart = db.scalar(select(Cart))
            self.assertIsNone(conf_2.used_at)
            self.assertEqual(cart.status, "active")

    def test_high_value_acknowledgement_enforced(self):
        token = self._create_token(diet="nonveg")
        # 4 * 600 = 2400 (> 2000)
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D2", "quantity": 4},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self._preview(token)
        self.assertTrue(preview["requires_high_value_ack"])

        # Missing acknowledgement -> 400, token unused and cart still active
        rejected = self.client.post(
            "/api/orders/place",
            json={
                "confirmation_token": preview["confirmation_token"],
                "acknowledge_high_value": False,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(rejected.status_code, 400)

        with self.TestingSessionLocal() as db:
            conf = db.scalar(select(OrderConfirmation))
            cart = db.scalar(select(Cart))
            self.assertIsNone(conf.used_at)
            self.assertEqual(cart.status, "active")

        # With explicit acknowledgement -> 200
        accepted = self.client.post(
            "/api/orders/place",
            json={
                "confirmation_token": preview["confirmation_token"],
                "acknowledge_high_value": True,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["total_amount"], 2400)

    def test_historical_order_survives_catalog_and_user_deletion(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self._preview(token)
        placed = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        ).json()

        with self.TestingSessionLocal() as db:
            order = db.get(Order, placed["id"])
            cart = db.get(Cart, order.cart_id)
            user = db.get(User, order.user_id)
            db.delete(cart)
            db.delete(db.get(Dish, "D1"))
            db.delete(db.get(Dish, "D2"))
            db.delete(db.get(Restaurant, "R1"))
            db.delete(user)
            db.commit()

        with self.TestingSessionLocal() as db:
            persisted = db.get(Order, placed["id"])
            self.assertIsNotNone(persisted)
            self.assertEqual(persisted.restaurant_name, "Green Leaf")
            self.assertEqual(persisted.items[0].dish_name, "Masala Dosa")
            self.assertEqual(persisted.items[0].unit_price, 200)

    def test_unrelated_restaurant_change_does_not_invalidate_preview_eta(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self._preview(token)

        # Add an unrelated restaurant in Bengaluru that would shift the city centroid
        with self.TestingSessionLocal() as db:
            db.add(
                Restaurant(
                    id="R_OTHER",
                    name="Far Away Bistro",
                    city="Bengaluru",
                    cuisine="Italian",
                    description="",
                    lat=13.15,
                    lng=77.85,
                    rating=4.0,
                    open_hours="10:00-22:00",
                    is_open=True,
                    price_band=2,
                )
            )
            db.commit()

        place_resp = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(place_resp.status_code, 200)
        self.assertEqual(
            place_resp.json()["estimated_delivery_minutes"],
            preview["estimated_delivery_minutes"],
        )


if __name__ == "__main__":
    unittest.main()
