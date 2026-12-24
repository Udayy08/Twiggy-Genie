import tempfile
import unittest
from pathlib import Path

from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.security import get_current_user, hash_access_token
from app.database import Base, get_db
from app.main import app
from app.models import User


class TestEvalTokenEndpoint(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_twiggy.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        self.TestingSessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )
        Base.metadata.create_all(bind=self.engine)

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

    def test_successful_user_creation(self):
        response = self.client.post(
            "/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["peanut", "dairy"],
                "city": "Bengaluru",
                "budget": 500,
            },
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body.keys()), {"token"})
        self.assertIsInstance(body["token"], str)
        self.assertTrue(len(body["token"]) > 0)

        with self.TestingSessionLocal() as db:
            users = db.scalars(select(User)).all()
            self.assertEqual(len(users), 1)
            user = users[0]
            self.assertEqual(user.diet, "veg")
            self.assertEqual(user.allergens, ["peanut", "dairy"])
            self.assertEqual(user.city, "Bengaluru")
            self.assertEqual(user.budget, 500)
            self.assertIsNone(user.address)
            self.assertTrue(user.is_active)

    def test_all_supported_diet_types(self):
        for diet in ("veg", "jain", "eggetarian", "nonveg"):
            with self.subTest(diet=diet):
                response = self.client.post(
                    "/api/eval/token",
                    json={
                        "diet": diet,
                        "city": "Mumbai",
                        "budget": 350,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn("token", response.json())

    def test_invalid_diet_rejected(self):
        for invalid_diet in ("vegan", "keto", "", 123):
            with self.subTest(invalid_diet=invalid_diet):
                response = self.client.post(
                    "/api/eval/token",
                    json={
                        "diet": invalid_diet,
                        "allergens": [],
                        "city": "Bengaluru",
                        "budget": 500,
                    },
                )
                self.assertEqual(response.status_code, 422)

    def test_missing_or_empty_city_rejected(self):
        for payload in (
            {"diet": "veg", "budget": 500},
            {"diet": "veg", "city": "", "budget": 500},
            {"diet": "veg", "city": "   ", "budget": 500},
        ):
            with self.subTest(payload=payload):
                response = self.client.post("/api/eval/token", json=payload)
                self.assertEqual(response.status_code, 422)

    def test_zero_or_negative_budget_rejected(self):
        for invalid_budget in (0, -1, -500):
            with self.subTest(budget=invalid_budget):
                response = self.client.post(
                    "/api/eval/token",
                    json={
                        "diet": "veg",
                        "city": "Delhi",
                        "budget": invalid_budget,
                    },
                )
                self.assertEqual(response.status_code, 422)

    def test_each_request_creates_fresh_user_and_distinct_token(self):
        payload = {
            "diet": "jain",
            "allergens": ["nuts"],
            "city": "Pune",
            "budget": 400,
        }
        first = self.client.post("/api/eval/token", json=payload)
        second = self.client.post("/api/eval/token", json=payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

        token_1 = first.json()["token"]
        token_2 = second.json()["token"]
        self.assertNotEqual(token_1, token_2)

        with self.TestingSessionLocal() as db:
            users = db.scalars(select(User)).all()
            self.assertEqual(len(users), 2)
            self.assertNotEqual(users[0].id, users[1].id)

    def test_raw_token_not_stored_in_database(self):
        response = self.client.post(
            "/api/eval/token",
            json={
                "diet": "eggetarian",
                "allergens": [],
                "city": "Hyderabad",
                "budget": 450,
            },
        )
        self.assertEqual(response.status_code, 200)
        raw_token = response.json()["token"]

        with self.TestingSessionLocal() as db:
            user = db.scalar(select(User))
            self.assertIsNotNone(user)
            self.assertNotEqual(user.token_hash, raw_token)
            self.assertEqual(user.token_hash, hash_access_token(raw_token))

    def test_generated_token_works_with_get_current_user(self):
        response = self.client.post(
            "/api/eval/token",
            json={
                "diet": "nonveg",
                "allergens": ["shellfish"],
                "city": "Chennai",
                "budget": 700,
            },
        )
        self.assertEqual(response.status_code, 200)
        raw_token = response.json()["token"]

        with self.TestingSessionLocal() as db:
            credentials = HTTPAuthorizationCredentials(
                scheme="Bearer",
                credentials=raw_token,
            )
            authenticated_user = get_current_user(credentials=credentials, db=db)
            self.assertEqual(authenticated_user.city, "Chennai")
            self.assertEqual(authenticated_user.diet, "nonveg")
            self.assertEqual(authenticated_user.allergens, ["shellfish"])
            self.assertEqual(authenticated_user.budget, 700)
            self.assertTrue(authenticated_user.is_active)


if __name__ == "__main__":
    unittest.main()
