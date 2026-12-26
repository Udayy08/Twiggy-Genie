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


class TestMCPTrackOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_track_order.db"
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
            db.add(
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
                )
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

    def _place_sample_order(self, token: str) -> str:
        async def _place(session: ClientSession) -> str:
            self.assertFalse(
                (await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 2})).is_error
            )
            preview = self._parse_data(
                await session.call_tool("preview_order", {"delivery_address": "MG Road"})
            )
            placed = self._parse_data(
                await session.call_tool(
                    "place_order",
                    {"confirmation_token": preview["confirmation_token"]},
                )
            )
            return placed["id"]

        return self._run_with_client(token, _place)

    def test_tools_list_exposes_track_order_with_only_order_id(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("track_order", by_name)
            schema = by_name["track_order"].input_schema
            props = schema.get("properties", {})
            self.assertEqual(list(props.keys()), ["order_id"])
            self.assertEqual(schema.get("required", []), ["order_id"])
            self.assertNotIn("user_id", props)
            self.assertNotIn("token", props)

        self._run_with_client(token, _check)

    def test_track_own_order_with_lifecycle_timestamps_and_whitespace_trim(self):
        token = self._create_token(diet="veg")
        order_id = self._place_sample_order(token)

        # Advance PLACED -> ACCEPTED via REST lifecycle endpoint
        adv_resp = self.client.post(
            f"/api/orders/{order_id}/advance",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(adv_resp.status_code, 200)

        async def _track(session: ClientSession):
            res = await session.call_tool("track_order", {"order_id": f"  {order_id}  "})
            self.assertFalse(res.is_error)
            data = self._parse_data(res)
            self.assertEqual(data["id"], order_id)
            self.assertEqual(data["status"], "ACCEPTED")
            self.assertEqual(data["restaurant_id"], "R1")
            self.assertEqual(data["delivery_address"], "MG Road")
            self.assertEqual(data["total_items"], 2)
            self.assertEqual(data["subtotal"], 500)
            self.assertEqual(data["total_amount"], 500)
            self.assertIsNotNone(data["created_at"])
            self.assertIsNotNone(data["accepted_at"])
            self.assertIsNone(data["preparing_at"])
            self.assertIsNone(data["cancelled_at"])
            by_dish = {item["dish_id"]: item for item in data["items"]}
            self.assertEqual(by_dish["D1"]["quantity"], 2)
            self.assertEqual(by_dish["D1"]["line_total"], 500)

        self._run_with_client(token, _track)

    def test_cross_user_isolation_missing_and_blank_order_ids(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")
        order_id_a = self._place_sample_order(token_a)

        async def _check_b(session: ClientSession):
            # Another user's order -> safe not-found error
            other_res = await session.call_tool("track_order", {"order_id": order_id_a})
            self.assertTrue(other_res.is_error)
            other_msg = other_res.content[0].text

            # Nonexistent order -> identical not-found behavior
            missing_res = await session.call_tool("track_order", {"order_id": "missing-id"})
            self.assertTrue(missing_res.is_error)
            self.assertIn("not found", other_msg.lower())
            self.assertIn("not found", missing_res.content[0].text.lower())

            # Empty and whitespace-only order IDs -> rejected
            for bad_id in ("", "   "):
                blank_res = await session.call_tool("track_order", {"order_id": bad_id})
                self.assertTrue(blank_res.is_error)

        self._run_with_client(token_b, _check_b)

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
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "track_order", "arguments": {"order_id": "O1"}},
                },
            )
            self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
