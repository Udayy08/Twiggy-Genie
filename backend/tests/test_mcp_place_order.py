from datetime import datetime, timedelta, timezone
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
from app.models import Dish, Order, OrderConfirmation, Restaurant


class TestMCPPlaceOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_place_order.db"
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

    def test_tools_list_exposes_place_order_schema(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("place_order", by_name)
            schema = by_name["place_order"].input_schema
            props = schema.get("properties", {})
            self.assertIn("confirmation_token", props)
            self.assertIn("acknowledge_high_value", props)
            self.assertEqual(schema.get("required", []), ["confirmation_token"])
            self.assertNotIn("user_id", props)
            self.assertNotIn("cart_id", props)
            self.assertNotIn("token", props)

        self._run_with_client(token, _check)

    def test_successful_place_order_and_replay_rejected(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            add_res = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 2, "max_spice_level": 2},
            )
            self.assertFalse(add_res.is_error)

            preview_res = await session.call_tool(
                "preview_order",
                {"delivery_address": "12 Indiranagar, Bengaluru"},
            )
            self.assertFalse(preview_res.is_error)
            preview = self._parse_data(preview_res)
            conf_token = preview["confirmation_token"]

            place_res = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token},
            )
            self.assertFalse(place_res.is_error)
            order = self._parse_data(place_res)

            self.assertTrue(order["id"])
            self.assertEqual(order["restaurant_id"], "R1")
            self.assertEqual(order["restaurant_name"], "Fusion Kitchen")
            self.assertEqual(order["city"], "Bengaluru")
            self.assertEqual(order["status"], "PLACED")
            self.assertEqual(order["delivery_address"], "12 Indiranagar, Bengaluru")
            self.assertEqual(
                order["estimated_delivery_minutes"],
                preview["estimated_delivery_minutes"],
            )
            self.assertEqual(order["total_items"], 2)
            self.assertEqual(order["subtotal"], 500)
            self.assertEqual(order["delivery_fee"], 0)
            self.assertEqual(order["total_amount"], 500)
            self.assertEqual(len(order["items"]), 1)
            self.assertEqual(order["items"][0]["dish_id"], "D1")
            self.assertEqual(order["items"][0]["max_spice_level"], 2)

            # Replay with the same token must fail
            replay_res = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token},
            )
            self.assertTrue(replay_res.is_error)

            # Active cart is now a fresh empty cart
            new_cart = self._parse_data(await session.call_tool("view_cart", {}))
            self.assertEqual(new_cart["items"], [])
            self.assertEqual(new_cart["total_items"], 0)

        self._run_with_client(token, _check)

        with self.TestingSessionLocal() as db:
            orders = db.scalars(select(Order)).all()
            self.assertEqual(len(orders), 1)

    def test_invalid_blank_and_expired_tokens_rejected(self):
        token = self._create_token(diet="veg")

        async def _setup_preview(session: ClientSession) -> str:
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 1})).is_error
            )
            preview_res = await session.call_tool("preview_order", {})
            self.assertFalse(preview_res.is_error)
            return self._parse_data(preview_res)["confirmation_token"]

        conf_token = self._run_with_client(token, _setup_preview)

        # Expire the confirmation in DB
        with self.TestingSessionLocal() as db:
            conf = db.scalar(
                select(OrderConfirmation).where(
                    OrderConfirmation.token_hash == hash_access_token(conf_token)
                )
            )
            conf.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            db.commit()

        async def _check_errors(session: ClientSession):
            for bad_token in ("", "   ", "unknown-confirmation-token", conf_token):
                res = await session.call_tool(
                    "place_order",
                    {"confirmation_token": bad_token},
                )
                self.assertTrue(res.is_error)

        self._run_with_client(token, _check_errors)

        with self.TestingSessionLocal() as db:
            self.assertEqual(db.scalars(select(Order)).all(), [])

    def test_cart_change_after_preview_invalidates_confirmation(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 1})).is_error
            )
            preview_res = await session.call_tool("preview_order", {})
            self.assertFalse(preview_res.is_error)
            conf_token = self._parse_data(preview_res)["confirmation_token"]

            # Modify cart after preview
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 1})).is_error
            )

            place_res = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token},
            )
            self.assertTrue(place_res.is_error)

        self._run_with_client(token, _check)

        with self.TestingSessionLocal() as db:
            self.assertEqual(db.scalars(select(Order)).all(), [])

    def test_high_value_order_requires_explicit_acknowledgement(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D2", "quantity": 2})).is_error
            )
            preview = self._parse_data(await session.call_tool("preview_order", {}))
            self.assertTrue(preview["requires_high_value_ack"])
            conf_token = preview["confirmation_token"]

            # Without acknowledgement -> rejected, token remains unused
            no_ack = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token, "acknowledge_high_value": False},
            )
            self.assertTrue(no_ack.is_error)

            # With explicit acknowledgement -> succeeds
            with_ack = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token, "acknowledge_high_value": True},
            )
            self.assertFalse(with_ack.is_error)
            order = self._parse_data(with_ack)
            self.assertEqual(order["total_amount"], 2200)
            self.assertEqual(order["status"], "PLACED")

        self._run_with_client(token, _check)

    def test_cross_user_token_theft_and_unauthenticated_rejected(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")

        async def _preview_a(session: ClientSession) -> str:
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 1})).is_error
            )
            return self._parse_data(await session.call_tool("preview_order", {}))[
                "confirmation_token"
            ]

        conf_token_a = self._run_with_client(token_a, _preview_a)

        async def _steal_by_b(session: ClientSession):
            res = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token_a},
            )
            self.assertTrue(res.is_error)

        self._run_with_client(token_b, _steal_by_b)

        # User A can still place the order with their own token
        async def _place_by_a(session: ClientSession):
            res = await session.call_tool(
                "place_order",
                {"confirmation_token": conf_token_a},
            )
            self.assertFalse(res.is_error)

        self._run_with_client(token_a, _place_by_a)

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
                    "params": {
                        "name": "place_order",
                        "arguments": {"confirmation_token": conf_token_a},
                    },
                },
            )
            self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
