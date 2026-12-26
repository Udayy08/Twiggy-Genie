import json
import tempfile
import unittest
from pathlib import Path

import anyio
from fastapi.testclient import TestClient
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.security import hash_access_token
from app.database import Base, get_db
from app.main import app
from app.mcp.auth import current_mcp_user_id
from app.models import Dish, Restaurant, User

MCP_HEADERS_BASE = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


class TestMCPFoundation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(cls.temp_dir.name) / "test_mcp.db"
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

        app.dependency_overrides[get_db] = override_get_db
        cls._client_cm = TestClient(app, base_url="http://127.0.0.1:8000")
        cls.client = cls._client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._client_cm.__exit__(None, None, None)
        app.dependency_overrides.clear()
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
                        name="Green Leaf",
                        city="Bengaluru",
                        cuisine="South Indian",
                        description="Veg",
                        lat=12.97,
                        lng=77.59,
                        rating=4.6,
                        open_hours="09:00-23:00",
                        is_open=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="R2",
                        name="Meat Grill",
                        city="Bengaluru",
                        cuisine="North Indian",
                        description="Nonveg only",
                        lat=12.98,
                        lng=77.60,
                        rating=4.8,
                        open_hours="11:00-23:00",
                        is_open=True,
                        price_band=3,
                    ),
                ]
            )
            db.add_all(
                [
                    Dish(
                        id="D1",
                        restaurant_id="R1",
                        name="Masala Dosa",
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
                        restaurant_id="R2",
                        name="Chicken Tikka",
                        veg_type="nonveg",
                        jain_friendly=False,
                        spice_level=3,
                        allergens=[],
                        price=320,
                        prep_minutes=18,
                        rating=4.7,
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

    def _init_mcp_session(self, token: str) -> str:
        headers = {**MCP_HEADERS_BASE, "Authorization": f"Bearer {token}"}
        resp = self.client.post(
            "/mcp/",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "0.1.0"},
                },
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        session_id = resp.headers.get("mcp-session-id")
        self.assertIsNotNone(session_id)

        # Send initialized notification
        notif_headers = {**headers, "mcp-session-id": session_id}
        notif = self.client.post(
            "/mcp/",
            headers=notif_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertIn(notif.status_code, (200, 202))
        return session_id

    def test_missing_malformed_invalid_and_inactive_tokens_rejected(self):
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0.1.0"},
            },
        }
        # Missing header
        self.assertEqual(
            self.client.post("/mcp/", headers=MCP_HEADERS_BASE, json=init_payload).status_code,
            401,
        )
        # Malformed scheme
        self.assertEqual(
            self.client.post(
                "/mcp/",
                headers={**MCP_HEADERS_BASE, "Authorization": "Basic abc"},
                json=init_payload,
            ).status_code,
            401,
        )
        # Unknown token
        self.assertEqual(
            self.client.post(
                "/mcp/",
                headers={**MCP_HEADERS_BASE, "Authorization": "Bearer unknown-token"},
                json=init_payload,
            ).status_code,
            401,
        )
        # Inactive user token
        token = self._create_token(diet="veg")
        with self.TestingSessionLocal() as db:
            user = db.scalar(select(User).where(User.token_hash == hash_access_token(token)))
            user.is_active = False
            db.commit()

        self.assertEqual(
            self.client.post(
                "/mcp/",
                headers={**MCP_HEADERS_BASE, "Authorization": f"Bearer {token}"},
                json=init_payload,
            ).status_code,
            401,
        )
        self.assertIsNone(current_mcp_user_id.get())

    def test_tools_list_exposes_search_restaurants_without_user_id(self):
        token = self._create_token(diet="veg")
        session_id = self._init_mcp_session(token)

        resp = self.client.post(
            "/mcp/",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {token}",
                "mcp-session-id": session_id,
            },
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        self.assertEqual(resp.status_code, 200)
        tools = resp.json()["result"]["tools"]
        tools_by_name = {t["name"]: t for t in tools}
        self.assertIn("search_restaurants", tools_by_name)
        props = tools_by_name["search_restaurants"]["inputSchema"]["properties"]
        self.assertNotIn("user_id", props)
        self.assertNotIn("token", props)
        self.assertIn("city", props)
        self.assertIsNone(current_mcp_user_id.get())

    def test_tools_call_search_restaurants_and_user_isolation(self):
        veg_token = self._create_token(diet="veg")
        nonveg_token = self._create_token(diet="nonveg")

        veg_session = self._init_mcp_session(veg_token)
        nonveg_session = self._init_mcp_session(nonveg_token)

        # Veg user requesting diet='nonveg' still only gets R1 (veg)
        veg_call = self.client.post(
            "/mcp/",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {veg_token}",
                "mcp-session-id": veg_session,
            },
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "search_restaurants",
                    "arguments": {"city": "Bengaluru", "diet": "nonveg"},
                },
            },
        )
        self.assertEqual(veg_call.status_code, 200)
        veg_result = veg_call.json()["result"]
        self.assertFalse(veg_result.get("isError", False))
        veg_data = veg_result.get("structuredContent") or json.loads(
            veg_result["content"][0]["text"]
        )
        self.assertEqual([r["id"] for r in veg_data["restaurants"]], ["R1"])
        self.assertEqual(veg_data["total"], 1)

        # Nonveg user in separate session sees both R2 and R1
        nonveg_call = self.client.post(
            "/mcp/",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {nonveg_token}",
                "mcp-session-id": nonveg_session,
            },
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "search_restaurants",
                    "arguments": {"city": "Bengaluru"},
                },
            },
        )
        self.assertEqual(nonveg_call.status_code, 200)
        nonveg_result = nonveg_call.json()["result"]
        nonveg_data = nonveg_result.get("structuredContent") or json.loads(
            nonveg_result["content"][0]["text"]
        )
        self.assertEqual([r["id"] for r in nonveg_data["restaurants"]], ["R2", "R1"])
        self.assertEqual(nonveg_data["total"], 2)

        # REST endpoint remains unchanged
        rest_resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru"},
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(rest_resp.status_code, 200)
        self.assertEqual([r["id"] for r in rest_resp.json()["restaurants"]], ["R1"])
        self.assertIsNone(current_mcp_user_id.get())

    def test_cross_user_session_hijack_rejected(self):
        token_a = self._create_token(diet="nonveg")
        token_b = self._create_token(diet="veg")
        session_a = self._init_mcp_session(token_a)

        # User B sends User B's valid token with User A's mcp-session-id -> rejected (404)
        hijack_resp = self.client.post(
            "/mcp",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {token_b}",
                "mcp-session-id": session_a,
            },
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "search_restaurants",
                    "arguments": {"city": "Bengaluru"},
                },
            },
        )
        self.assertEqual(hijack_resp.status_code, 404)

        # User A can still use their own session normally
        ok_resp = self.client.post(
            "/mcp",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {token_a}",
                "mcp-session-id": session_a,
            },
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "search_restaurants",
                    "arguments": {"city": "Bengaluru"},
                },
            },
        )
        self.assertEqual(ok_resp.status_code, 200)
        data = ok_resp.json()["result"]["structuredContent"]
        self.assertEqual([r["id"] for r in data["restaurants"]], ["R2", "R1"])

    def test_post_mcp_without_trailing_slash_no_redirect_and_multiple_calls(self):
        token = self._create_token(diet="veg")
        init_resp = self.client.post(
            "/mcp",
            headers={**MCP_HEADERS_BASE, "Authorization": f"Bearer {token}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "no-slash-client", "version": "0.1.0"},
                },
            },
            follow_redirects=False,
        )
        self.assertEqual(init_resp.status_code, 200)
        session_id = init_resp.headers["mcp-session-id"]

        notif = self.client.post(
            "/mcp",
            headers={
                **MCP_HEADERS_BASE,
                "Authorization": f"Bearer {token}",
                "mcp-session-id": session_id,
            },
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            follow_redirects=False,
        )
        self.assertIn(notif.status_code, (200, 202))

        for call_id in (2, 3):
            call_resp = self.client.post(
                "/mcp",
                headers={
                    **MCP_HEADERS_BASE,
                    "Authorization": f"Bearer {token}",
                    "mcp-session-id": session_id,
                },
                json={
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "method": "tools/call",
                    "params": {
                        "name": "search_restaurants",
                        "arguments": {"city": "Bengaluru", "diet": "nonveg"},
                    },
                },
                follow_redirects=False,
            )
            self.assertEqual(call_resp.status_code, 200)
            data = call_resp.json()["result"]["structuredContent"]
            self.assertEqual([r["id"] for r in data["restaurants"]], ["R1"])

    def test_concurrent_users_never_mix_identities(self):
        veg_token = self._create_token(diet="veg")
        nonveg_token = self._create_token(diet="nonveg")
        veg_session = self._init_mcp_session(veg_token)
        nonveg_session = self._init_mcp_session(nonveg_token)

        results: dict[int, list[str]] = {}

        async def _call(
            idx: int,
            http_client: httpx2.AsyncClient,
            token: str,
            session_id: str,
        ):
            resp = await http_client.post(
                "/mcp",
                headers={
                    **MCP_HEADERS_BASE,
                    "Authorization": f"Bearer {token}",
                    "mcp-session-id": session_id,
                },
                json={
                    "jsonrpc": "2.0",
                    "id": idx + 100,
                    "method": "tools/call",
                    "params": {
                        "name": "search_restaurants",
                        "arguments": {"city": "Bengaluru"},
                    },
                },
            )
            self.assertEqual(resp.status_code, 200)
            results[idx] = [
                r["id"]
                for r in resp.json()["result"]["structuredContent"]["restaurants"]
            ]

        async def _run():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ) as http_client:
                async with anyio.create_task_group() as tg:
                    for i in range(6):
                        if i % 2 == 0:
                            tg.start_soon(_call, i, http_client, veg_token, veg_session)
                        else:
                            tg.start_soon(
                                _call, i, http_client, nonveg_token, nonveg_session
                            )

        self.client.portal.call(_run)
        for i in range(6):
            expected = ["R1"] if i % 2 == 0 else ["R2", "R1"]
            self.assertEqual(results[i], expected)

    def test_official_streamable_http_client_end_to_end(self):
        veg_token = self._create_token(diet="veg")

        async def _run():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
                headers={"Authorization": f"Bearer {veg_token}"},
            ) as http_client:
                async with streamable_http_client(
                    "http://127.0.0.1:8000/mcp",
                    http_client=http_client,
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        tools_res = await session.list_tools()
                        self.assertIn(
                            "search_restaurants",
                            [t.name for t in tools_res.tools],
                        )
                        call_res = await session.call_tool(
                            "search_restaurants",
                            {"city": "Bengaluru", "diet": "nonveg"},
                        )
                        self.assertFalse(call_res.is_error)
                        data = call_res.structured_content or json.loads(
                            call_res.content[0].text
                        )
                        self.assertEqual([r["id"] for r in data["restaurants"]], ["R1"])

        self.client.portal.call(_run)


if __name__ == "__main__":
    unittest.main()
