import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app as main_app, create_app
from app.models import Dish, Restaurant


class TestMCPViewCart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_view_cart.db"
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
                        price=180,
                        prep_minutes=12,
                        rating=4.5,
                    ),
                    Dish(
                        id="D2",
                        restaurant_id="R1",
                        name="Spicy Chicken",
                        veg_type="nonveg",
                        jain_friendly=False,
                        spice_level=3,
                        allergens=["dairy"],
                        price=320,
                        prep_minutes=20,
                        rating=4.9,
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

    def test_tools_list_exposes_view_cart_with_no_arguments(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("view_cart", by_name)
            schema = by_name["view_cart"].input_schema
            self.assertEqual(schema.get("properties", {}), {})
            self.assertEqual(schema.get("required", []), [])

        self._run_with_client(token, _check)

    def test_empty_cart_and_repeated_calls_same_cart_id(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            first = await session.call_tool("view_cart", {})
            self.assertFalse(first.is_error)
            data1 = self._parse_data(first)

            self.assertTrue(data1["cart_id"])
            self.assertIsNone(data1["restaurant_id"])
            self.assertIsNone(data1["restaurant_name"])
            self.assertEqual(data1["status"], "active")
            self.assertEqual(data1["items"], [])
            self.assertEqual(data1["total_items"], 0)
            self.assertEqual(data1["subtotal"], 0)

            second = await session.call_tool("view_cart", {})
            self.assertFalse(second.is_error)
            data2 = self._parse_data(second)
            self.assertEqual(data2["cart_id"], data1["cart_id"])

        self._run_with_client(token, _check)

    def test_populated_cart_preserves_self_and_guest_snapshots(self):
        token = self._create_token(diet="veg", allergens=["peanut"])

        async def _check(session: ClientSession):
            res1 = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 2, "max_spice_level": 2},
            )
            self.assertFalse(res1.is_error)

            res2 = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D2",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Asha",
                    "diet": "nonveg",
                    "allergens": [],
                    "max_spice_level": 4,
                },
            )
            self.assertFalse(res2.is_error)

            view = await session.call_tool("view_cart", {})
            self.assertFalse(view.is_error)
            data = self._parse_data(view)

            self.assertEqual(data["restaurant_id"], "R1")
            self.assertEqual(data["restaurant_name"], "Fusion Kitchen")
            self.assertEqual(data["status"], "active")
            self.assertEqual(data["total_items"], 3)
            self.assertEqual(data["subtotal"], 680)
            self.assertEqual(len(data["items"]), 2)

            by_dish = {item["dish_id"]: item for item in data["items"]}
            self_item = by_dish["D1"]
            self.assertEqual(self_item["quantity"], 2)
            self.assertEqual(self_item["unit_price"], 180)
            self.assertEqual(self_item["line_total"], 360)
            self.assertEqual(self_item["diner_type"], "self")
            self.assertEqual(self_item["diet"], "veg")
            self.assertEqual(self_item["allergens"], ["peanut"])
            self.assertEqual(self_item["max_spice_level"], 2)

            guest_item = by_dish["D2"]
            self.assertEqual(guest_item["quantity"], 1)
            self.assertEqual(guest_item["unit_price"], 320)
            self.assertEqual(guest_item["line_total"], 320)
            self.assertEqual(guest_item["diner_type"], "guest")
            self.assertEqual(guest_item["diner_name"], "Asha")
            self.assertEqual(guest_item["diet"], "nonveg")
            self.assertEqual(guest_item["allergens"], [])
            self.assertEqual(guest_item["max_spice_level"], 4)

        self._run_with_client(token, _check)

    def test_cross_user_isolation_does_not_leak_or_modify_cart(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="nonveg")

        async def _populate_a(session: ClientSession):
            res = await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 2})
            self.assertFalse(res.is_error)
            return self._parse_data(res)

        async def _view(session: ClientSession):
            res = await session.call_tool("view_cart", {})
            self.assertFalse(res.is_error)
            return self._parse_data(res)

        cart_a_before = self._run_with_client(token_a, _populate_a)
        cart_b = self._run_with_client(token_b, _view)
        cart_a_after = self._run_with_client(token_a, _view)

        self.assertNotEqual(cart_b["cart_id"], cart_a_before["cart_id"])
        self.assertIsNone(cart_b["restaurant_id"])
        self.assertEqual(cart_b["items"], [])
        self.assertEqual(cart_b["total_items"], 0)
        self.assertEqual(cart_b["subtotal"], 0)

        self.assertEqual(cart_a_after, cart_a_before)

    def test_unauthenticated_access_rejected(self):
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
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_cart", "arguments": {}}},
            )
            self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
