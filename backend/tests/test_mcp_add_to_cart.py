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


class TestMCPAddToCart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_add_to_cart.db"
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
            db.add_all(
                [
                    Restaurant(
                        id="R1",
                        name="Fusion Kitchen",
                        city="Bengaluru",
                        cuisine="Indian",
                        description="Open 1",
                        lat=12.97,
                        lng=77.59,
                        rating=4.6,
                        open_hours="09:00-23:00",
                        is_open=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="R2",
                        name="Spice Garden",
                        city="Bengaluru",
                        cuisine="Chinese",
                        description="Open 2",
                        lat=12.98,
                        lng=77.60,
                        rating=4.4,
                        open_hours="09:00-23:00",
                        is_open=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="R3",
                        name="Closed Bistro",
                        city="Bengaluru",
                        cuisine="South Indian",
                        description="Closed",
                        lat=12.99,
                        lng=77.61,
                        rating=4.2,
                        open_hours="09:00-21:00",
                        is_open=False,
                        price_band=1,
                    ),
                ]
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
                        name="Veg Paneer",
                        veg_type="veg",
                        jain_friendly=False,
                        spice_level=2,
                        allergens=["dairy"],
                        price=240,
                        prep_minutes=15,
                        rating=4.8,
                    ),
                    Dish(
                        id="D3",
                        restaurant_id="R1",
                        name="Peanut Salad",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=0,
                        allergens=["peanut"],
                        price=120,
                        prep_minutes=8,
                        rating=4.5,
                    ),
                    Dish(
                        id="D4",
                        restaurant_id="R1",
                        name="Spicy Chicken",
                        veg_type="nonveg",
                        jain_friendly=False,
                        spice_level=4,
                        allergens=[],
                        price=320,
                        prep_minutes=20,
                        rating=4.9,
                    ),
                    Dish(
                        id="D5",
                        restaurant_id="R2",
                        name="Hakka Noodles",
                        veg_type="veg",
                        jain_friendly=False,
                        spice_level=2,
                        allergens=["gluten"],
                        price=200,
                        prep_minutes=14,
                        rating=4.3,
                    ),
                    Dish(
                        id="D6",
                        restaurant_id="R3",
                        name="Closed Idli",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=0,
                        allergens=[],
                        price=90,
                        prep_minutes=10,
                        rating=4.4,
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

    def test_tools_list_includes_add_to_cart_without_user_id(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("add_to_cart", by_name)
            props = by_name["add_to_cart"].input_schema["properties"]
            self.assertNotIn("user_id", props)
            self.assertNotIn("token", props)
            self.assertIn("dish_id", props)
            self.assertIn("quantity", props)

        self._run_with_client(token, _check)

    def test_self_and_guest_add_and_validation(self):
        veg_peanut_token = self._create_token(diet="veg", allergens=["peanut"])

        async def _check(session: ClientSession):
            # 1. Successful self-diner addition
            self_res = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 2},
            )
            self.assertFalse(self_res.is_error)
            data = self._parse_data(self_res)
            self.assertEqual(data["restaurant_id"], "R1")
            self.assertEqual(data["total_items"], 2)
            self.assertEqual(data["subtotal"], 360)
            self.assertEqual(data["items"][0]["diner_type"], "self")
            self.assertEqual(data["items"][0]["diet"], "veg")
            self.assertEqual(data["items"][0]["allergens"], ["peanut"])

            # 3. Self cannot override diet or allergens
            bad_self_diet = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "diner_type": "self", "diet": "nonveg"},
            )
            self.assertTrue(bad_self_diet.is_error)

            bad_self_allergens = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "diner_type": "self", "allergens": []},
            )
            self.assertTrue(bad_self_allergens.is_error)

            # 4. Guest name is required (missing or whitespace)
            for bad_name in (None, "   "):
                args = {
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diet": "nonveg",
                    "allergens": [],
                }
                if bad_name is not None:
                    args["diner_name"] = bad_name
                res = await session.call_tool("add_to_cart", args)
                self.assertTrue(res.is_error)

            # 5. Guest diet is required
            no_diet = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Asha",
                    "allergens": [],
                },
            )
            self.assertTrue(no_diet.is_error)

            # 6. Guest allergen declaration is required
            no_allergens = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Asha",
                    "diet": "nonveg",
                },
            )
            self.assertTrue(no_allergens.is_error)

            # 8. Unsupported allergens are rejected
            bad_allergen = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Asha",
                    "diet": "nonveg",
                    "allergens": ["peanutt"],
                },
            )
            self.assertTrue(bad_allergen.is_error)

            # 2 & 7. Successful guest-diner addition with explicit empty allergens []
            # Also confirms guest does NOT inherit self's veg/peanut restrictions
            guest_res = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "  Asha ",
                    "diet": "nonveg",
                    "allergens": [],
                },
            )
            self.assertFalse(guest_res.is_error)
            guest_data = self._parse_data(guest_res)
            self.assertEqual(guest_data["total_items"], 3)
            self.assertEqual(guest_data["subtotal"], 680)
            asha_item = next(
                item for item in guest_data["items"] if item["diner_name"] == "Asha"
            )
            self.assertEqual(asha_item["diner_type"], "guest")
            self.assertEqual(asha_item["allergens"], [])

        self._run_with_client(veg_peanut_token, _check)

    def test_diet_allergen_and_spice_enforcement(self):
        jain_peanut_token = self._create_token(diet="jain", allergens=["peanut"])

        async def _check(session: ClientSession):
            # 9. Diet violations rejected (Jain user cannot add non-Jain veg D2 or nonveg D4)
            for dish_id in ("D2", "D4"):
                res = await session.call_tool(
                    "add_to_cart",
                    {"dish_id": dish_id, "quantity": 1},
                )
                self.assertTrue(res.is_error)

            # 10. Allergen violations rejected (self peanut user cannot add D3)
            self_allergen = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D3", "quantity": 1},
            )
            self.assertTrue(self_allergen.is_error)

            # Guest dairy allergen cannot add D2 (dairy)
            guest_allergen = await session.call_tool(
                "add_to_cart",
                {
                    "dish_id": "D2",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Rohan",
                    "diet": "veg",
                    "allergens": ["  DAIRY "],
                },
            )
            self.assertTrue(guest_allergen.is_error)

            # 11. Spice violation rejected (D1 has spice_level=1, max_spice_level=0)
            spice_fail = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "max_spice_level": 0},
            )
            self.assertTrue(spice_fail.is_error)

            # 12. Valid spice boundary accepted (D1 spice_level=1 with max_spice_level=1)
            spice_ok = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "max_spice_level": 1},
            )
            self.assertFalse(spice_ok.is_error)
            data = self._parse_data(spice_ok)
            self.assertEqual(data["items"][0]["max_spice_level"], 1)

        self._run_with_client(jain_peanut_token, _check)

    def test_type_quantity_restaurant_and_merge_rules(self):
        token = self._create_token(diet="nonveg")

        async def _check(session: ClientSession):
            # 13. Boolean and float quantities rejected
            for bad_qty in (True, False, 1.5):
                res = await session.call_tool(
                    "add_to_cart",
                    {"dish_id": "D1", "quantity": bad_qty},
                )
                self.assertTrue(res.is_error)

            # 14. Invalid integer quantities (0, -1, 51) rejected
            for bad_qty in (0, -1, 51):
                res = await session.call_tool(
                    "add_to_cart",
                    {"dish_id": "D1", "quantity": bad_qty},
                )
                self.assertTrue(res.is_error)

            # 15. Boolean max_spice_level rejected
            bool_spice = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "max_spice_level": True},
            )
            self.assertTrue(bool_spice.is_error)

            # Unknown dish rejected
            missing = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D999", "quantity": 1},
            )
            self.assertTrue(missing.is_error)

            # 16. Closed restaurant rejected
            closed = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D6", "quantity": 1},
            )
            self.assertTrue(closed.is_error)

            # 18. Duplicate matching items merge correctly (20 + 10 = 30)
            first = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 20, "max_spice_level": 2},
            )
            self.assertFalse(first.is_error)
            second = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 10, "max_spice_level": 2},
            )
            self.assertFalse(second.is_error)
            merged = self._parse_data(second)
            self.assertEqual(len(merged["items"]), 1)
            self.assertEqual(merged["items"][0]["quantity"], 30)
            self.assertEqual(merged["items"][0]["line_total"], 5400)

            # 20. Merged quantity cannot exceed 50 (30 + 25 -> error)
            exceed = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 25, "max_spice_level": 2},
            )
            self.assertTrue(exceed.is_error)

            # 19. Different diner restrictions do not merge (different max_spice_level)
            diff_spice = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D1", "quantity": 1, "max_spice_level": 3},
            )
            self.assertFalse(diff_spice.is_error)
            unmerged = self._parse_data(diff_spice)
            self.assertEqual(len(unmerged["items"]), 2)
            self.assertEqual(unmerged["total_items"], 31)

            # 17. Dish from another restaurant (R2) returns conflict
            conflict = await session.call_tool(
                "add_to_cart",
                {"dish_id": "D5", "quantity": 1},
            )
            self.assertTrue(conflict.is_error)

        self._run_with_client(token, _check)

    def test_user_cart_isolation_across_sessions(self):
        user_a_token = self._create_token(diet="veg")
        user_b_token = self._create_token(diet="nonveg")

        async def _add_r1(session: ClientSession):
            res = await session.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 2})
            self.assertFalse(res.is_error)
            return self._parse_data(res)

        async def _add_r2(session: ClientSession):
            # User B can add from R2 without conflicting with User A's R1 cart
            res = await session.call_tool("add_to_cart", {"dish_id": "D5", "quantity": 1})
            self.assertFalse(res.is_error)
            return self._parse_data(res)

        cart_a = self._run_with_client(user_a_token, _add_r1)
        cart_b = self._run_with_client(user_b_token, _add_r2)

        self.assertNotEqual(cart_a["cart_id"], cart_b["cart_id"])
        self.assertEqual(cart_a["restaurant_id"], "R1")
        self.assertEqual(cart_b["restaurant_id"], "R2")
        self.assertEqual(len(cart_a["items"]), 1)
        self.assertEqual(len(cart_b["items"]), 1)


if __name__ == "__main__":
    unittest.main()
