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


class TestMCPCancelOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_cancel_order.db"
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

    def _advance_order(self, token: str, order_id: str) -> dict:
        resp = self.client.post(
            f"/api/orders/{order_id}/advance",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_tools_list_exposes_cancel_order_schema(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("cancel_order", by_name)
            schema = by_name["cancel_order"].input_schema
            props = schema.get("properties", {})
            self.assertEqual(list(props.keys()), ["order_id", "reason"])
            self.assertEqual(schema.get("required", []), ["order_id"])
            self.assertNotIn("user_id", props)
            self.assertNotIn("token", props)

        self._run_with_client(token, _check)

    def test_cancel_from_placed_and_accepted_and_reject_repeat(self):
        token = self._create_token(diet="veg")
        order_placed_id = self._place_sample_order(token)
        order_accepted_id = self._place_sample_order(token)
        self._advance_order(token, order_accepted_id)

        async def _check(session: ClientSession):
            # Cancel from PLACED with reason (whitespace trimmed)
            c1 = await session.call_tool(
                "cancel_order",
                {"order_id": f"  {order_placed_id}  ", "reason": "  Ordered by mistake  "},
            )
            self.assertFalse(c1.is_error)
            d1 = self._parse_data(c1)
            self.assertEqual(d1["id"], order_placed_id)
            self.assertEqual(d1["status"], "CANCELLED")
            self.assertEqual(d1["cancellation_reason"], "Ordered by mistake")
            self.assertIsNotNone(d1["cancelled_at"])
            self.assertIsNotNone(d1["created_at"])
            self.assertIsNone(d1["accepted_at"])
            by_dish = {item["dish_id"]: item for item in d1["items"]}
            self.assertEqual(by_dish["D1"]["quantity"], 2)
            self.assertEqual(by_dish["D1"]["line_total"], 500)

            # Repeated cancellation of already cancelled order rejected and unchanged
            repeat = await session.call_tool(
                "cancel_order",
                {"order_id": order_placed_id, "reason": "Second attempt"},
            )
            self.assertTrue(repeat.is_error)

            tracked = self._parse_data(
                await session.call_tool("track_order", {"order_id": order_placed_id})
            )
            self.assertEqual(tracked["status"], "CANCELLED")
            self.assertEqual(tracked["cancellation_reason"], "Ordered by mistake")

            # Cancel from ACCEPTED without reason
            c2 = await session.call_tool(
                "cancel_order",
                {"order_id": order_accepted_id},
            )
            self.assertFalse(c2.is_error)
            d2 = self._parse_data(c2)
            self.assertEqual(d2["status"], "CANCELLED")
            self.assertIsNone(d2["cancellation_reason"])
            self.assertIsNotNone(d2["accepted_at"])
            self.assertIsNotNone(d2["cancelled_at"])

        self._run_with_client(token, _check)

    def test_reject_cancellation_in_preparing_out_for_delivery_and_delivered(self):
        token = self._create_token(diet="veg")
        order_id = self._place_sample_order(token)

        # Advance PLACED -> ACCEPTED -> PREPARING
        self._advance_order(token, order_id)
        self._advance_order(token, order_id)

        for expected_status in ("PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"):
            async def _check_rejected(session: ClientSession):
                res = await session.call_tool(
                    "cancel_order",
                    {"order_id": order_id, "reason": "Too late"},
                )
                self.assertTrue(res.is_error)

                tracked = self._parse_data(
                    await session.call_tool("track_order", {"order_id": order_id})
                )
                self.assertEqual(tracked["status"], expected_status)
                self.assertIsNone(tracked["cancelled_at"])
                self.assertIsNone(tracked["cancellation_reason"])

            self._run_with_client(token, _check_rejected)
            if expected_status != "DELIVERED":
                self._advance_order(token, order_id)

    def test_validation_cross_user_isolation_and_unauthenticated_rejected(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")
        order_id_a = self._place_sample_order(token_a)

        async def _check_b(session: ClientSession):
            # Empty / whitespace order IDs rejected
            for bad_id in ("", "   "):
                res = await session.call_tool("cancel_order", {"order_id": bad_id})
                self.assertTrue(res.is_error)

            # Reason > 255 chars rejected
            long_reason = await session.call_tool(
                "cancel_order",
                {"order_id": order_id_a, "reason": "x" * 256},
            )
            self.assertTrue(long_reason.is_error)

            # Cross-user cancellation returns same not-found error as missing order
            other_res = await session.call_tool("cancel_order", {"order_id": order_id_a})
            self.assertTrue(other_res.is_error)
            missing_res = await session.call_tool("cancel_order", {"order_id": "missing-id"})
            self.assertTrue(missing_res.is_error)
            self.assertIn("not found", other_res.content[0].text.lower())
            self.assertIn("not found", missing_res.content[0].text.lower())

        self._run_with_client(token_b, _check_b)

        # User A's order remains PLACED and untouched
        async def _verify_a(session: ClientSession):
            tracked = self._parse_data(
                await session.call_tool("track_order", {"order_id": order_id_a})
            )
            self.assertEqual(tracked["status"], "PLACED")
            self.assertIsNone(tracked["cancelled_at"])

        self._run_with_client(token_a, _verify_a)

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
                    "params": {"name": "cancel_order", "arguments": {"order_id": order_id_a}},
                },
            )
            self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
