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


class TestMCPGetMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp_get_menu.db"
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
                        description="Open",
                        lat=12.97,
                        lng=77.59,
                        rating=4.6,
                        open_hours="09:00-23:00",
                        is_open=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="R2",
                        name="Closed Bistro",
                        city="Bengaluru",
                        cuisine="South Indian",
                        description="Closed",
                        lat=12.98,
                        lng=77.60,
                        rating=4.4,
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
                        spice_level=1,
                        allergens=["peanut"],
                        price=120,
                        prep_minutes=8,
                        rating=4.5,
                    ),
                    Dish(
                        id="D4",
                        restaurant_id="R1",
                        name="Chicken Curry",
                        veg_type="nonveg",
                        jain_friendly=False,
                        spice_level=3,
                        allergens=[],
                        price=320,
                        prep_minutes=20,
                        rating=4.9,
                    ),
                    Dish(
                        id="D5",
                        restaurant_id="R2",
                        name="Closed Idli",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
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

    def test_tools_list_includes_get_menu_without_user_id(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            tools_res = await session.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            self.assertIn("search_restaurants", by_name)
            self.assertIn("get_menu", by_name)
            props = by_name["get_menu"].input_schema["properties"]
            self.assertNotIn("user_id", props)
            self.assertNotIn("token", props)
            self.assertIn("restaurant_id", props)

        self._run_with_client(token, _check)

    def test_self_diet_allergens_and_no_override(self):
        veg_peanut_token = self._create_token(diet="veg", allergens=["peanut"])

        async def _check(session: ClientSession):
            res = await session.call_tool("get_menu", {"restaurant_id": "R1"})
            self.assertFalse(res.is_error)
            data = self._parse_data(res)
            self.assertEqual([d["id"] for d in data["dishes"]], ["D2", "D1"])
            self.assertEqual(data["total"], 2)

            # Self cannot override diet
            bad_diet = await session.call_tool(
                "get_menu",
                {"restaurant_id": "R1", "diner_type": "self", "diet": "nonveg"},
            )
            self.assertTrue(bad_diet.is_error)

            # Self cannot override allergens
            bad_allergens = await session.call_tool(
                "get_menu",
                {"restaurant_id": "R1", "diner_type": "self", "allergens": []},
            )
            self.assertTrue(bad_allergens.is_error)

        self._run_with_client(veg_peanut_token, _check)

    def test_guest_validation_empty_allergens_and_filtering(self):
        veg_token = self._create_token(diet="veg", allergens=["peanut"])

        async def _check(session: ClientSession):
            # Missing diet -> error
            no_diet = await session.call_tool(
                "get_menu",
                {"restaurant_id": "R1", "diner_type": "guest", "allergens": []},
            )
            self.assertTrue(no_diet.is_error)

            # Missing allergens -> error
            no_allergens = await session.call_tool(
                "get_menu",
                {"restaurant_id": "R1", "diner_type": "guest", "diet": "nonveg"},
            )
            self.assertTrue(no_allergens.is_error)

            # Unsupported allergen -> error
            bad_allergen = await session.call_tool(
                "get_menu",
                {
                    "restaurant_id": "R1",
                    "diner_type": "guest",
                    "diet": "nonveg",
                    "allergens": ["peanutt"],
                },
            )
            self.assertTrue(bad_allergen.is_error)

            # Valid guest with allergens=[] does NOT inherit veg_token's veg/peanut restrictions
            guest_all = await session.call_tool(
                "get_menu",
                {
                    "restaurant_id": "R1",
                    "diner_type": "guest",
                    "diet": "nonveg",
                    "allergens": [],
                },
            )
            self.assertFalse(guest_all.is_error)
            self.assertEqual(
                [d["id"] for d in self._parse_data(guest_all)["dishes"]],
                ["D4", "D2", "D1", "D3"],
            )

            # Guest with dairy allergen + max_price=200
            guest_filtered = await session.call_tool(
                "get_menu",
                {
                    "restaurant_id": "R1",
                    "diner_type": "guest",
                    "diet": "nonveg",
                    "allergens": ["  DAIRY "],
                    "max_price": 200,
                },
            )
            self.assertFalse(guest_filtered.is_error)
            self.assertEqual(
                [d["id"] for d in self._parse_data(guest_filtered)["dishes"]],
                ["D1", "D3"],
            )

        self._run_with_client(veg_token, _check)

    def test_negative_price_unknown_and_closed_restaurant(self):
        token = self._create_token(diet="veg")

        async def _check(session: ClientSession):
            for bad_restaurant_id in ("", "   "):
                blank = await session.call_tool(
                    "get_menu",
                    {"restaurant_id": bad_restaurant_id},
                )
                self.assertTrue(blank.is_error)

            for bad_price in (0, -50, True):
                bad = await session.call_tool(
                    "get_menu",
                    {"restaurant_id": "R1", "max_price": bad_price},
                )
                self.assertTrue(bad.is_error)

            missing = await session.call_tool("get_menu", {"restaurant_id": "R999"})
            self.assertTrue(missing.is_error)

            closed = await session.call_tool("get_menu", {"restaurant_id": "R2"})
            self.assertFalse(closed.is_error)
            data = self._parse_data(closed)
            self.assertFalse(data["is_open"])
            self.assertEqual([d["id"] for d in data["dishes"]], ["D5"])

        self._run_with_client(token, _check)

    def test_user_isolation_across_sessions(self):
        veg_token = self._create_token(diet="veg")
        nonveg_token = self._create_token(diet="nonveg")

        async def _get_ids(session: ClientSession) -> list[str]:
            res = await session.call_tool("get_menu", {"restaurant_id": "R1"})
            self.assertFalse(res.is_error)
            return [d["id"] for d in self._parse_data(res)["dishes"]]

        veg_ids = self._run_with_client(veg_token, _get_ids)
        nonveg_ids = self._run_with_client(nonveg_token, _get_ids)

        self.assertEqual(veg_ids, ["D2", "D1", "D3"])
        self.assertEqual(nonveg_ids, ["D4", "D2", "D1", "D3"])


if __name__ == "__main__":
    unittest.main()
