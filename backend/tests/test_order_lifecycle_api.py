import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app
from app.models import Dish, Order, Restaurant, User
from app.services.order_service import advance_order_status, cancel_order


class TestOrderLifecycleApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_order_lifecycle.db"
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
            db.add(
                Restaurant(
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
            )
            db.add(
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
                )
            )
            db.commit()

    def _create_token(self, *, diet="veg"):
        resp = self.client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": [], "city": "Bengaluru", "budget": 1000},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["token"]

    def _place_order(self, token: str) -> dict:
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        preview = self.client.post(
            "/api/orders/preview",
            json={"delivery_address": "MG Road, Bengaluru"},
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        placed = self.client.post(
            "/api/orders/place",
            json={"confirmation_token": preview["confirmation_token"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(placed.status_code, 200)
        return placed.json()

    def test_authentication_required_for_lifecycle_endpoints(self):
        self.assertEqual(self.client.get("/api/orders").status_code, 401)
        self.assertEqual(self.client.get("/api/orders/o1").status_code, 401)
        self.assertEqual(self.client.post("/api/orders/o1/advance").status_code, 401)
        self.assertEqual(self.client.post("/api/orders/o1/cancel").status_code, 401)
        self.assertEqual(self.client.post("/api/orders/simulate").status_code, 401)

    def test_ownership_isolation(self):
        token_a = self._create_token()
        token_b = self._create_token()
        order_a = self._place_order(token_a)
        order_id = order_a["id"]

        self.assertEqual(
            self.client.get("/api/orders", headers={"Authorization": f"Bearer {token_b}"}).json(),
            [],
        )
        self.assertEqual(
            self.client.get(
                f"/api/orders/{order_id}",
                headers={"Authorization": f"Bearer {token_b}"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                f"/api/orders/{order_id}/advance",
                headers={"Authorization": f"Bearer {token_b}"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                f"/api/orders/{order_id}/cancel",
                headers={"Authorization": f"Bearer {token_b}"},
            ).status_code,
            404,
        )

    def test_full_valid_lifecycle_and_terminal_rejection(self):
        token = self._create_token()
        order = self._place_order(token)
        order_id = order["id"]
        self.assertEqual(order["status"], "PLACED")
        self.assertIsNone(order["accepted_at"])

        expected_sequence = [
            ("ACCEPTED", "accepted_at"),
            ("PREPARING", "preparing_at"),
            ("OUT_FOR_DELIVERY", "out_for_delivery_at"),
            ("DELIVERED", "delivered_at"),
        ]
        for expected_status, ts_field in expected_sequence:
            resp = self.client.post(
                f"/api/orders/{order_id}/advance",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["status"], expected_status)
            self.assertIsNotNone(body[ts_field])

        # Delivered order cannot transition further
        after_delivered = self.client.post(
            f"/api/orders/{order_id}/advance",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(after_delivered.status_code, 409)

        # Track endpoint reflects final DELIVERED state and all audit timestamps
        tracked = self.client.get(
            f"/api/orders/{order_id}",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        self.assertEqual(tracked["status"], "DELIVERED")
        self.assertIsNotNone(tracked["accepted_at"])
        self.assertIsNotNone(tracked["preparing_at"])
        self.assertIsNotNone(tracked["out_for_delivery_at"])
        self.assertIsNotNone(tracked["delivered_at"])

    def test_cancellation_allowed_in_placed_and_accepted_only(self):
        token = self._create_token()

        # Cancel in PLACED
        o1 = self._place_order(token)
        c1 = self.client.post(
            f"/api/orders/{o1['id']}/cancel",
            json={"reason": "Ordered by mistake"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(c1.status_code, 200)
        self.assertEqual(c1.json()["status"], "CANCELLED")
        self.assertEqual(c1.json()["cancellation_reason"], "Ordered by mistake")
        self.assertIsNotNone(c1.json()["cancelled_at"])

        # Cancelled order cannot be cancelled again or advanced
        self.assertEqual(
            self.client.post(
                f"/api/orders/{o1['id']}/cancel",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                f"/api/orders/{o1['id']}/advance",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            409,
        )

        # Cancel in ACCEPTED
        o2 = self._place_order(token)
        self.client.post(
            f"/api/orders/{o2['id']}/advance",
            headers={"Authorization": f"Bearer {token}"},
        )
        c2 = self.client.post(
            f"/api/orders/{o2['id']}/cancel",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(c2.status_code, 200)
        self.assertEqual(c2.json()["status"], "CANCELLED")

        # Reject cancellation in PREPARING, OUT_FOR_DELIVERY, and DELIVERED
        o3 = self._place_order(token)
        for status_name in ("PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"):
            adv = self.client.post(
                f"/api/orders/{o3['id']}/advance",
                headers={"Authorization": f"Bearer {token}"},
            )
            if status_name == "PREPARING":
                # First advance from PLACED -> ACCEPTED, second -> PREPARING
                self.assertEqual(adv.json()["status"], "ACCEPTED")
                adv = self.client.post(
                    f"/api/orders/{o3['id']}/advance",
                    headers={"Authorization": f"Bearer {token}"},
                )
            self.assertEqual(adv.json()["status"], status_name)
            rej = self.client.post(
                f"/api/orders/{o3['id']}/cancel",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(rej.status_code, 409)

    def test_repeated_simulator_execution(self):
        token = self._create_token()
        o_cancelled = self._place_order(token)
        o_active_1 = self._place_order(token)
        o_active_2 = self._place_order(token)

        # Cancel o_cancelled and advance o_active_2 once to ACCEPTED
        self.client.post(
            f"/api/orders/{o_cancelled['id']}/cancel",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.client.post(
            f"/api/orders/{o_active_2['id']}/advance",
            headers={"Authorization": f"Bearer {token}"},
        )

        # Step 1: o_active_1 PLACED->ACCEPTED, o_active_2 ACCEPTED->PREPARING, o_cancelled stays CANCELLED
        s1 = self.client.post(
            "/api/orders/simulate",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(s1.status_code, 200)
        self.assertEqual(s1.json()["advanced_count"], 2)
        by_id_1 = {o["id"]: o["status"] for o in s1.json()["orders"]}
        self.assertEqual(by_id_1[o_cancelled["id"]], "CANCELLED")
        self.assertEqual(by_id_1[o_active_1["id"]], "ACCEPTED")
        self.assertEqual(by_id_1[o_active_2["id"]], "PREPARING")

        # Step 2, 3, 4: advance until both active orders reach DELIVERED
        s2 = self.client.post("/api/orders/simulate", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(s2["advanced_count"], 2)

        s3 = self.client.post("/api/orders/simulate", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(s3["advanced_count"], 2)
        by_id_3 = {o["id"]: o["status"] for o in s3["orders"]}
        self.assertEqual(by_id_3[o_active_2["id"]], "DELIVERED")
        self.assertEqual(by_id_3[o_active_1["id"]], "OUT_FOR_DELIVERY")

        s4 = self.client.post("/api/orders/simulate", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(s4["advanced_count"], 1)
        by_id_4 = {o["id"]: o["status"] for o in s4["orders"]}
        self.assertEqual(by_id_4[o_active_1["id"]], "DELIVERED")
        self.assertEqual(by_id_4[o_cancelled["id"]], "CANCELLED")

        # Step 5: all orders are terminal -> advanced_count == 0
        s5 = self.client.post("/api/orders/simulate", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(s5["advanced_count"], 0)

    def test_commit_failure_rolls_back_in_advance_and_cancel(self):
        token = self._create_token()
        order = self._place_order(token)

        with self.TestingSessionLocal() as db:
            user = db.get(User, order["user_id"] if "user_id" in order else db.get(Order, order["id"]).user_id)
            with (
                patch.object(db, "commit", side_effect=RuntimeError("commit failed")),
                patch.object(db, "rollback", wraps=db.rollback) as spy_rollback,
            ):
                with self.assertRaises(RuntimeError):
                    advance_order_status(db, user, order["id"])
                self.assertEqual(spy_rollback.call_count, 1)

                with self.assertRaises(RuntimeError):
                    cancel_order(db, user, order["id"], reason="test")
                self.assertEqual(spy_rollback.call_count, 2)

            persisted = db.get(Order, order["id"])
            self.assertEqual(persisted.status, "PLACED")
            self.assertIsNone(persisted.accepted_at)
            self.assertIsNone(persisted.cancelled_at)


if __name__ == "__main__":
    unittest.main()
