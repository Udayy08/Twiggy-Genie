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
from app.models import Cart, Dish, Order, OrderConfirmation, Restaurant
from app.services.eta_service import calculate_delivery_eta_minutes, get_city_centroid


class TestOrderPreviewApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_order_preview.db"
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
                    allergens=[],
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
                    price=500,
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

    def test_successful_preview_and_cart_unchanged(self):
        token = self._create_token(diet="veg")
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
                "allergens": [],
                "max_spice_level": 3,
            },
            headers={"Authorization": f"Bearer {token}"},
        )

        before_cart = self.client.get("/api/cart", headers={"Authorization": f"Bearer {token}"}).json()
        preview_resp = self.client.post(
            "/api/orders/preview",
            json={"delivery_address": "MG Road, Bengaluru"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(preview_resp.status_code, 200)
        body = preview_resp.json()

        with self.TestingSessionLocal() as db:
            lat, lng = get_city_centroid(db, "Bengaluru")
            r1 = db.get(Restaurant, "R1")
            expected_eta = calculate_delivery_eta_minutes(20, lat, lng, r1.lat, r1.lng)

        self.assertEqual(body["restaurant_id"], "R1")
        self.assertEqual(body["restaurant_name"], "Green Leaf")
        self.assertEqual(body["delivery_address"], "MG Road, Bengaluru")
        self.assertEqual(body["estimated_delivery_minutes"], expected_eta)
        self.assertEqual(body["total_items"], 3)
        self.assertEqual(body["subtotal"], 900)
        self.assertEqual(body["delivery_fee"], 0)
        self.assertEqual(body["total_amount"], 900)
        self.assertFalse(body["requires_high_value_ack"])
        self.assertEqual(len(body["items"]), 2)
        self.assertTrue(len(body["confirmation_token"]) > 0)

        # Cart remains unchanged and no Order was created
        after_cart = self.client.get("/api/cart", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(before_cart, after_cart)
        with self.TestingSessionLocal() as db:
            self.assertEqual(db.scalars(select(Order)).all(), [])

    def test_empty_cart_rejected(self):
        token = self._create_token(diet="veg")
        resp = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_closed_restaurant_rejected(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        with self.TestingSessionLocal() as db:
            r1 = db.get(Restaurant, "R1")
            r1.is_open = False
            db.commit()

        resp = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_changed_dish_restrictions_rejected(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1, "max_spice_level": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        # Catalog dish becomes spicier than diner's stored max_spice_level
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.spice_level = 4
            db.commit()

        resp = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_totals_use_stored_unit_price_snapshot(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 2},
            headers={"Authorization": f"Bearer {token}"},
        )
        # Change catalog Dish.price after item was added to cart
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.price = 350
            db.commit()

        resp = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["subtotal"], 400)
        self.assertEqual(body["total_amount"], 400)

    def test_confirmation_token_is_hashed_and_has_expiration(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        before = datetime.now(timezone.utc)
        resp = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        raw_confirmation_token = resp.json()["confirmation_token"]

        with self.TestingSessionLocal() as db:
            confirmation = db.scalar(select(OrderConfirmation))
            self.assertIsNotNone(confirmation)
            self.assertNotEqual(confirmation.token_hash, raw_confirmation_token)
            self.assertEqual(confirmation.token_hash, hash_access_token(raw_confirmation_token))
            self.assertIsNone(confirmation.used_at)
            expires = confirmation.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            self.assertGreater(expires, before + timedelta(minutes=9))
            self.assertLessEqual(expires, before + timedelta(minutes=11))

    def test_high_value_acknowledgement_flag_above_2000(self):
        token = self._create_token(diet="nonveg")
        # Exactly 2000 (4 * 500) -> False
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D2", "quantity": 4},
            headers={"Authorization": f"Bearer {token}"},
        )
        resp_2000 = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp_2000.status_code, 200)
        self.assertEqual(resp_2000.json()["total_amount"], 2000)
        self.assertFalse(resp_2000.json()["requires_high_value_ack"])

        # Above 2000 (4 * 500 + 1 * 200 = 2200) -> True
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        resp_2200 = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp_2200.status_code, 200)
        self.assertEqual(resp_2200.json()["total_amount"], 2200)
        self.assertTrue(resp_2200.json()["requires_high_value_ack"])

    def test_user_isolation_and_auth_required(self):
        self.assertEqual(self.client.post("/api/orders/preview").status_code, 401)

        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        # User B has an empty cart, so previewing must fail with 400 (cannot see User A's cart)
        resp_b = self.client.post(
            "/api/orders/preview",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        self.assertEqual(resp_b.status_code, 400)

    def test_confirmation_persists_address_and_eta_and_snapshot_tracks_catalog_changes(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )

        def _preview_hash_and_record():
            resp = self.client.post(
                "/api/orders/preview",
                json={"delivery_address": "Indiranagar, Bengaluru"},
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            with self.TestingSessionLocal() as db:
                conf = db.scalar(
                    select(OrderConfirmation).where(
                        OrderConfirmation.token_hash
                        == hash_access_token(body["confirmation_token"])
                    )
                )
                return conf, body

        conf_base, body_base = _preview_hash_and_record()
        self.assertEqual(conf_base.delivery_address, "Indiranagar, Bengaluru")
        self.assertEqual(
            conf_base.estimated_delivery_minutes,
            body_base["estimated_delivery_minutes"],
        )
        self.assertEqual(conf_base.subtotal, 200)
        self.assertEqual(conf_base.delivery_fee, 0)
        base_hash = conf_base.cart_snapshot_hash

        # Changing dish name changes snapshot hash
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.name = "Renamed Dosa"
            db.commit()
        conf_name, _ = _preview_hash_and_record()
        self.assertNotEqual(conf_name.cart_snapshot_hash, base_hash)

        # Changing dish prep_minutes changes snapshot hash
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.prep_minutes = 25
            db.commit()
        conf_prep, _ = _preview_hash_and_record()
        self.assertNotEqual(conf_prep.cart_snapshot_hash, conf_name.cart_snapshot_hash)

        # Changing restaurant name, city, and coordinates each change snapshot hash
        with self.TestingSessionLocal() as db:
            r1 = db.get(Restaurant, "R1")
            r1.name = "Green Leaf Express"
            db.commit()
        conf_rname, _ = _preview_hash_and_record()
        self.assertNotEqual(conf_rname.cart_snapshot_hash, conf_prep.cart_snapshot_hash)

        with self.TestingSessionLocal() as db:
            r1 = db.get(Restaurant, "R1")
            r1.city = "Mysuru"
            db.commit()
        conf_rcity, _ = _preview_hash_and_record()
        self.assertNotEqual(conf_rcity.cart_snapshot_hash, conf_rname.cart_snapshot_hash)

        with self.TestingSessionLocal() as db:
            r1 = db.get(Restaurant, "R1")
            r1.lat = 12.99
            db.commit()
        conf_rlat, _ = _preview_hash_and_record()
        self.assertNotEqual(conf_rlat.cart_snapshot_hash, conf_rcity.cart_snapshot_hash)


if __name__ == "__main__":
    unittest.main()
