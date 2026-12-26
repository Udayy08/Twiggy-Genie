from datetime import datetime, timezone
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.security import hash_access_token
from app.database import Base, get_db
from app.main import app as main_app, create_app
from app.models import Cart, Dish, Order, OrderConfirmation, Restaurant


class TestMCPPreviewOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_preview_order.db"
        cls.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(cls.engine, "connect")
        def _enable_fk(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        cls.TestingSessionLocal = sessionmaker(
            bind=cls.engine,
            autoflush=False,
            autocommit=False,
        )

        def override_get_db():
            db = cls.TestingSessionLocal()
            try:
                yield db
            finally:
                db.close()

        cls.app = create_app()
        cls.app.dependency_overrides[get_db] = override_get_db
        main_app.dependency_overrides[get_db] = override_get_db
        cls._client_cm = TestClient(cls.app, base_url="http://127.0.0.1:8000")
        cls.client = cls._client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._client_cm.__exit__(None, None, None)
        cls.app.dependency_overrides.clear()
        main_app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self._seed_catalog()

    def _seed_catalog(self):
        with self.TestingSessionLocal() as db:
            db.add(
                Restaurant(
                    id="R1",
                    name="Fusion Kitchen",
                    city="Bengaluru",
                    cuisine="Indian",
                    description="Open",
                    lat=12.97,
                    lng=77.59,
                    rating=4.6,
                    open_hours="09:00-23:00",
                    is_open=True,
                    price_band=2,
                )
            )
            db.add_all(
                [
                    Dish(
                        id="D1",
                        restaurant_id="R1",
                        name="Jain Dal",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
                        allergens=[],
                        price=250,
                        prep_minutes=12,
                        rating=4.5,
                    ),
                    Dish(
                        id="D2",
                        restaurant_id="R1",
                        name="Royal Platter",
                        veg_type="veg",
                        jain_friendly=False,
                        spice_level=2,
                        allergens=[],
                        price=1100,
                        prep_minutes=20,
                        rating=4.8,
                    ),
                ]
            )
            db.commit()

    def _create_token(self, *, diet="veg", allergens=None, city="Bengaluru"):
        resp = self.client.post(
            "/api/eval/token",
            json={
                "diet": diet,
                "allergens": allergens or [],
                "city": city,
                "budget": 500,
            },
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["token"]

    def _run_with_client(self, token: str, coro_fn):
        async def _wrapper():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self.app),
                base_url="http://127.0.0.1:8000",
                headers={"Authorization": f"Bearer {token}"},
            ) as http_client:
                async with streamable_http_client(
                    "http://127.0.0.1:8000/mcp",
                    http_client=http_client,
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        return await coro_fn(session)

        return self.client.portal.call(_wrapper)

    @staticmethod
    def _parse_data(call_res) -> dict:
        return call_res.structured_content or json.loads(call_res.content[0].text)

    def test_tools_list_exposes_preview_order_schema(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("preview_order", by_name)
            schema = by_name["preview_order"].input_schema
            props = schema.get("properties", {})
            self.assertIn("delivery_address", props)
            self.assertEqual(schema.get("required", []), [])
            self.assertNotIn("user_id", props)
            self.assertNotIn("cart_id", props)
            self.assertNotIn("confirmation_token", props)
            self.assertNotIn("token", props)

        self._run_with_client(token, _check)

    def test_successful_preview_hashed_token_expiry_address_and_no_order_created(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            add_res = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 2},
            )
            self.assertFalse(add_res.is_error)
            cart_before = self._parse_data(add_res)

            # Default missing address preserves evaluation-user behavior (None)
            preview_default = await session.call_tool("preview_order", {})
            self.assertFalse(preview_default.is_error)
            data_default = self._parse_data(preview_default)

            self.assertTrue(data_default["confirmation_token"])
            self.assertIsNone(data_default["delivery_address"])
            self.assertEqual(data_default["restaurant_id"], "R1")
            self.assertEqual(data_default["restaurant_name"], "Fusion Kitchen")
            self.assertGreaterEqual(data_default["estimated_delivery_minutes"], 12)
            self.assertEqual(data_default["total_items"], 2)
            self.assertEqual(data_default["subtotal"], 500)
            self.assertEqual(data_default["delivery_fee"], 0)
            self.assertEqual(data_default["total_amount"], 500)
            self.assertFalse(data_default["requires_high_value_ack"])

            expires_at = datetime.fromisoformat(
                data_default["expires_at"].replace("Z", "+00:00")
            )
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            self.assertGreater(expires_at, datetime.now(timezone.utc))

            # Explicit delivery address override (trimmed)
            preview_addr = await session.call_tool(
                "preview_order",
                {"delivery_address": "  42 MG Road, Bengaluru  "},
            )
            self.assertFalse(preview_addr.is_error)
            data_addr = self._parse_data(preview_addr)
            self.assertEqual(data_addr["delivery_address"], "42 MG Road, Bengaluru")

            # Cart remains unchanged
            cart_after = self._parse_data(await session.call_tool("view_cart", {}))
            self.assertEqual(cart_after, cart_before)
            return data_addr

        preview_data = self._run_with_client(token, _check)

        # Only token hash is persisted, no Order created, cart stays active
        with self.TestingSessionLocal() as db:
            orders = db.scalars(select(Order)).all()
            self.assertEqual(orders, [])

            raw_token = preview_data["confirmation_token"]
            conf = db.scalar(
                select(OrderConfirmation).where(
                    OrderConfirmation.token_hash == hash_access_token(raw_token)
                )
            )
            self.assertIsNotNone(conf)
            self.assertNotEqual(conf.token_hash, raw_token)
            self.assertEqual(conf.delivery_address, "42 MG Road, Bengaluru")
            self.assertEqual(
                conf.estimated_delivery_minutes,
                preview_data["estimated_delivery_minutes"],
            )
            cart = db.scalar(select(Cart))
            self.assertEqual(cart.status, "active")

    def test_empty_cart_closed_restaurant_and_revalidation(self):
        token = self._create_token(diet="veg")

        # Empty cart rejected
        async def _preview_empty(session: ClientSession):
            res = await session.call_tool("preview_order", {})
            self.assertTrue(res.is_error)

        self._run_with_client(token, _preview_empty)

        # Add D1 with max_spice_level=1, then mutate catalog dish spice_level -> 3
        async def _add_then_preview(session: ClientSession):
            added = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "max_spice_level": 1},
            )
            self.assertFalse(added.is_error)

        self._run_with_client(token, _add_then_preview)

        with self.TestingSessionLocal() as db:
            dish = db.get(Dish, "D1")
            dish.spice_level = 3
            db.commit()

        async def _preview_err(session: ClientSession):
            res = await session.call_tool("preview_order", {})
            self.assertTrue(res.is_error)

        self._run_with_client(token, _preview_err)

        # Restore spice_level=1, close restaurant -> rejected
        with self.TestingSessionLocal() as db:
            dish = db.get(Dish, "D1")
            dish.spice_level = 1
            rest = db.get(Restaurant, "R1")
            rest.is_open = False
            db.commit()

        self._run_with_client(token, _preview_err)

    def test_price_snapshot_and_high_value_ack_above_2000(self):
        token = self._create_token(diet="veg")

        async def _add_and_preview(session: ClientSession):
            added = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D2", "quantity": 2},
            )
            self.assertFalse(added.is_error)
            return added

        self._run_with_client(token, _add_and_preview)

        # Mutate catalog price after adding to cart; preview must still use snapshot 1100
        with self.TestingSessionLocal() as db:
            dish = db.get(Dish, "D2")
            dish.price = 100
            db.commit()

        async def _preview(session: ClientSession):
            res = await session.call_tool("preview_order", {})
            self.assertFalse(res.is_error)
            data = self._parse_data(res)
            self.assertEqual(data["subtotal"], 2200)
            self.assertEqual(data["total_amount"], 2200)
            self.assertTrue(data["requires_high_value_ack"])

        self._run_with_client(token, _preview)

    def test_cross_user_isolation_and_unauthenticated_rejected(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")

        async def _populate_a(session: ClientSession):
            res = await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 1})
            self.assertFalse(res.is_error)

        async def _preview_b(session: ClientSession):
            # User B has empty cart and cannot preview User A's cart
            res = await session.call_tool("preview_order", {})
            self.assertTrue(res.is_error)

        self._run_with_client(token_a, _populate_a)
        self._run_with_client(token_b, _preview_b)

        for headers in (
            {"Accept": "application/json, text/event-stream"},
            {
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer invalid-token",
            },
        ):
            resp = self.client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "preview_order", "arguments": {}},
                },
            )
            self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
