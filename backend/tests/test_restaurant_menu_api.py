import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.restaurants import get_menu
from app.core.security import hash_access_token
from app.database import Base, get_db
from app.main import app
from app.models.catalog import Dish, Restaurant
from app.models.user import User
from sqlalchemy import select


class TestRestaurantMenuApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_menu_api.db"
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
            restaurants = [
                Restaurant(
                    id="R1",
                    name="Fusion Kitchen",
                    city="Bengaluru",
                    cuisine="Indian",
                    description="Mixed menu",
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
                    description="Closed restaurant",
                    lat=12.98,
                    lng=77.60,
                    rating=4.4,
                    open_hours="09:00-21:00",
                    is_open=False,
                    price_band=1,
                ),
                Restaurant(
                    id="R3",
                    name="Meat House",
                    city="Bengaluru",
                    cuisine="Grill",
                    description="Nonveg only",
                    lat=12.99,
                    lng=77.61,
                    rating=4.5,
                    open_hours="11:00-23:00",
                    is_open=True,
                    price_band=3,
                ),
            ]
            dishes = [
                # R1 dishes for diet, allergen, price, and ordering tests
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
                    name="Egg Bhurji",
                    veg_type="egg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=["egg"],
                    price=160,
                    prep_minutes=10,
                    rating=4.2,
                ),
                Dish(
                    id="D5",
                    restaurant_id="R1",
                    name="Mislabeled Chicken",
                    veg_type="nonveg",
                    jain_friendly=True,
                    spice_level=3,
                    allergens=[],
                    price=220,
                    prep_minutes=18,
                    rating=4.9,
                ),
                # R2 (closed) dish
                Dish(
                    id="D6",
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
                # R3 (nonveg only) dish
                Dish(
                    id="D7",
                    restaurant_id="R3",
                    name="Steak",
                    veg_type="nonveg",
                    jain_friendly=False,
                    spice_level=2,
                    allergens=[],
                    price=450,
                    prep_minutes=20,
                    rating=4.7,
                ),
            ]
            db.add_all(restaurants)
            db.add_all(dishes)
            db.commit()

    def _create_token(self, *, diet="nonveg", allergens=None, city="Bengaluru", budget=500):
        resp = self.client.post(
            "/api/eval/token",
            json={
                "diet": diet,
                "allergens": allergens or [],
                "city": city,
                "budget": budget,
            },
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["token"]

    def test_missing_or_invalid_token_returns_401(self):
        missing = self.client.get("/api/restaurants/R1/menu")
        self.assertEqual(missing.status_code, 401)

        invalid = self.client.get(
            "/api/restaurants/R1/menu",
            headers={"Authorization": "Bearer invalid-token"},
        )
        self.assertEqual(invalid.status_code, 401)

    def test_unknown_restaurant_id_returns_404(self):
        token = self._create_token(diet="nonveg")
        resp = self.client.get(
            "/api/restaurants/R999/menu",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 404)

    def test_all_four_user_diet_types(self):
        veg_token = self._create_token(diet="veg")
        veg_ids = [
            d["id"]
            for d in self.client.get(
                "/api/restaurants/R1/menu",
                headers={"Authorization": f"Bearer {veg_token}"},
            ).json()["dishes"]
        ]
        self.assertEqual(veg_ids, ["D2", "D1", "D3"])

        egg_token = self._create_token(diet="eggetarian")
        egg_ids = [
            d["id"]
            for d in self.client.get(
                "/api/restaurants/R1/menu",
                headers={"Authorization": f"Bearer {egg_token}"},
            ).json()["dishes"]
        ]
        self.assertEqual(egg_ids, ["D2", "D1", "D3", "D4"])

        nonveg_token = self._create_token(diet="nonveg")
        nonveg_ids = [
            d["id"]
            for d in self.client.get(
                "/api/restaurants/R1/menu",
                headers={"Authorization": f"Bearer {nonveg_token}"},
            ).json()["dishes"]
        ]
        self.assertEqual(nonveg_ids, ["D5", "D2", "D1", "D3", "D4"])

    def test_jain_requires_veg_and_jain_friendly(self):
        jain_token = self._create_token(diet="jain")
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            headers={"Authorization": f"Bearer {jain_token}"},
        )
        self.assertEqual(resp.status_code, 200)
        ids = [d["id"] for d in resp.json()["dishes"]]
        # D1 & D3 are veg + jain_friendly=True; D5 (nonveg + jain_friendly=True) and D2 (veg + jain_friendly=False) are excluded
        self.assertEqual(ids, ["D1", "D3"])
        self.assertNotIn("D5", ids)
        self.assertNotIn("D2", ids)

    def test_allergen_exclusion(self):
        token = self._create_token(diet="veg", allergens=["Peanut", "Dairy"])
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual([d["id"] for d in body["dishes"]], ["D1"])
        self.assertEqual(body["total"], 1)

    def test_max_price_filtering_and_diet_allergen_preserved(self):
        # Veg user with peanut allergen; max_price=200 must keep D1 (180),
        # exclude D2 (240 > 200 & dairy), exclude D3 (peanut), exclude D4 (egg), exclude D5 (nonveg)
        token = self._create_token(diet="veg", allergens=["peanut"])
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            params={"max_price": 200},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual([d["id"] for d in body["dishes"]], ["D1"])
        self.assertEqual(body["total"], 1)

        # Even with a high max_price, nonveg D5 is still excluded for veg user
        high_price_resp = self.client.get(
            "/api/restaurants/R1/menu",
            params={"max_price": 1000},
            headers={"Authorization": f"Bearer {token}"},
        )
        high_ids = [d["id"] for d in high_price_resp.json()["dishes"]]
        self.assertNotIn("D5", high_ids)
        self.assertNotIn("D3", high_ids)

    def test_closed_restaurant_returns_menu_with_is_open_false(self):
        token = self._create_token(diet="veg")
        resp = self.client.get(
            "/api/restaurants/R2/menu",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["restaurant_id"], "R2")
        self.assertEqual(body["restaurant_name"], "Closed Bistro")
        self.assertFalse(body["is_open"])
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["dishes"][0]["id"], "D6")

    def test_valid_restaurant_with_zero_eligible_dishes_returns_200_empty(self):
        token = self._create_token(diet="veg")
        resp = self.client.get(
            "/api/restaurants/R3/menu",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["restaurant_id"], "R3")
        self.assertTrue(body["is_open"])
        self.assertEqual(body["dishes"], [])
        self.assertEqual(body["total"], 0)

    def test_deterministic_ordering_rating_desc_then_id_asc(self):
        token = self._create_token(diet="nonveg")
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        dishes = resp.json()["dishes"]
        # Ratings: D5 (4.9), D2 (4.8), D1 (4.5), D3 (4.5), D4 (4.2) -> D1 before D3 on tie
        self.assertEqual([d["id"] for d in dishes], ["D5", "D2", "D1", "D3", "D4"])

    def test_veg_user_browsing_nonveg_guest_menu(self):
        veg_token = self._create_token(diet="veg", allergens=["peanut"])
        # Guest with no allergens (allergens=[]) sees all 5 dishes including nonveg D5
        with self.TestingSessionLocal() as db:
            veg_user = db.scalar(
                select(User).where(User.token_hash == hash_access_token(veg_token))
            )
            menu_resp = get_menu(
                restaurant_id="R1",
                max_price=None,
                diner_type="guest",
                diet="nonveg",
                allergens=[],
                db=db,
                current_user=veg_user,
            )
        self.assertEqual(
            [d.id for d in menu_resp.dishes],
            ["D5", "D2", "D1", "D3", "D4"],
        )

        # Guest with soy allergen (not present on R1) over HTTP sees all 5 dishes
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            params=[("diner_type", "guest"), ("diet", "nonveg"), ("allergens", "soy")],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [d["id"] for d in resp.json()["dishes"]],
            ["D5", "D2", "D1", "D3", "D4"],
        )

        # Guest with peanut allergen excludes D3
        resp_allergy = self.client.get(
            "/api/restaurants/R1/menu",
            params=[("diner_type", "guest"), ("diet", "nonveg"), ("allergens", "peanut")],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(resp_allergy.status_code, 200)
        self.assertEqual(
            [d["id"] for d in resp_allergy.json()["dishes"]],
            ["D5", "D2", "D1", "D4"],
        )

    def test_guest_requires_explicit_diet_and_allergens_and_self_cannot_override(self):
        veg_token = self._create_token(diet="veg")
        # Self cannot override diet or allergens
        self_override_diet = self.client.get(
            "/api/restaurants/R1/menu",
            params={"diner_type": "self", "diet": "nonveg"},
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(self_override_diet.status_code, 422)

        self_override_allergens = self.client.get(
            "/api/restaurants/R1/menu",
            params=[("diner_type", "self"), ("allergens", "dairy")],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(self_override_allergens.status_code, 422)

        # Guest missing diet or missing allergens rejected
        guest_missing_diet = self.client.get(
            "/api/restaurants/R1/menu",
            params=[("diner_type", "guest"), ("allergens", "dairy")],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(guest_missing_diet.status_code, 422)

        guest_missing_allergens = self.client.get(
            "/api/restaurants/R1/menu",
            params={"diner_type": "guest", "diet": "nonveg"},
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(guest_missing_allergens.status_code, 422)

    def test_guest_menu_browsing_with_max_price(self):
        veg_token = self._create_token(diet="veg", allergens=["peanut"])
        # Guest is eggetarian with soy allergen (none on R1) and max_price=200:
        # Eligible R1 dishes <= 200 for eggetarian: D1 (veg, 180), D3 (veg, 120), D4 (egg, 160)
        # Excluded: D2 (240 > 200), D5 (nonveg & 220 > 200)
        resp = self.client.get(
            "/api/restaurants/R1/menu",
            params=[
                ("diner_type", "guest"),
                ("diet", "eggetarian"),
                ("allergens", "soy"),
                ("max_price", "200"),
            ],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual([d["id"] for d in body["dishes"]], ["D1", "D3", "D4"])
        self.assertEqual(body["total"], 3)

    def test_guest_menu_allergen_strict_validation_and_normalization(self):
        veg_token = self._create_token(diet="veg")
        # Mixed case + whitespace normalized: excludes D3 (peanut) and D2 (dairy)
        valid_resp = self.client.get(
            "/api/restaurants/R1/menu",
            params=[
                ("diner_type", "guest"),
                ("diet", "veg"),
                ("allergens", "  Peanut "),
                ("allergens", "DAIRY"),
            ],
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(valid_resp.status_code, 200)
        self.assertEqual([d["id"] for d in valid_resp.json()["dishes"]], ["D1"])

        # Empty string, whitespace-only string, and unsupported allergen rejected with 422
        for bad_params in (
            [("diner_type", "guest"), ("diet", "veg"), ("allergens", "")],
            [("diner_type", "guest"), ("diet", "veg"), ("allergens", "dairy"), ("allergens", " ")],
            [("diner_type", "guest"), ("diet", "veg"), ("allergens", "peanutt")],
        ):
            with self.subTest(bad_params=bad_params):
                invalid_resp = self.client.get(
                    "/api/restaurants/R1/menu",
                    params=bad_params,
                    headers={"Authorization": f"Bearer {veg_token}"},
                )
                self.assertEqual(invalid_resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()
