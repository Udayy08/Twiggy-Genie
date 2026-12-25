import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models.catalog import Dish, Restaurant
from app.services.eta_service import calculate_delivery_eta_minutes, get_city_centroid


class TestRestaurantsApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_restaurants_api.db"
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
                    name="Green Leaf",
                    city="Bengaluru",
                    cuisine="South Indian",
                    description="Veg and Jain",
                    lat=12.90,
                    lng=77.50,
                    rating=4.7,
                    open_hours="09:00-22:00",
                    is_open=True,
                    price_band=3,
                ),
                Restaurant(
                    id="R2",
                    name="Far North Kitchen",
                    city="Bengaluru",
                    cuisine="North Indian",
                    description="Farther away",
                    lat=13.04,
                    lng=77.70,
                    rating=4.3,
                    open_hours="10:00-23:00",
                    is_open=True,
                    price_band=1,
                ),
                Restaurant(
                    id="R3",
                    name="Spice Grill",
                    city="Bengaluru",
                    cuisine="North Indian",
                    description="Nonveg only",
                    lat=12.97,
                    lng=77.60,
                    rating=4.9,
                    open_hours="11:00-23:00",
                    is_open=True,
                    price_band=2,
                ),
                Restaurant(
                    id="R4",
                    name="Closed Spot",
                    city="Bengaluru",
                    cuisine="South Indian",
                    description="Closed",
                    lat=12.97,
                    lng=77.60,
                    rating=4.8,
                    open_hours="09:00-20:00",
                    is_open=False,
                    price_band=1,
                ),
                Restaurant(
                    id="R5",
                    name="Mumbai Central",
                    city="Mumbai",
                    cuisine="South Indian",
                    description="Different city",
                    lat=19.07,
                    lng=72.87,
                    rating=4.5,
                    open_hours="10:00-23:00",
                    is_open=True,
                    price_band=2,
                ),
            ]
            dishes = [
                Dish(
                    id="D1",
                    restaurant_id="R1",
                    name="Masala Dosa",
                    veg_type="veg",
                    jain_friendly=False,
                    spice_level=2,
                    allergens=[],
                    price=140,
                    prep_minutes=10,
                    rating=4.6,
                ),
                Dish(
                    id="D2",
                    restaurant_id="R1",
                    name="Peanut Chutney Idli",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=1,
                    allergens=["peanut"],
                    price=100,
                    prep_minutes=8,
                    rating=4.5,
                ),
                Dish(
                    id="D3",
                    restaurant_id="R2",
                    name="Paneer Tikka",
                    veg_type="veg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=["dairy"],
                    price=280,
                    prep_minutes=20,
                    rating=4.2,
                ),
                Dish(
                    id="D4",
                    restaurant_id="R3",
                    name="Chicken Biryani",
                    veg_type="nonveg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=[],
                    price=250,
                    prep_minutes=15,
                    rating=4.8,
                ),
                Dish(
                    id="D5",
                    restaurant_id="R4",
                    name="Closed Idli",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=1,
                    allergens=[],
                    price=80,
                    prep_minutes=10,
                    rating=4.5,
                ),
                Dish(
                    id="D6",
                    restaurant_id="R5",
                    name="Mumbai Dosa",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=2,
                    allergens=[],
                    price=150,
                    prep_minutes=12,
                    rating=4.4,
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
        missing = self.client.get("/api/restaurants", params={"city": "Bengaluru"})
        self.assertEqual(missing.status_code, 401)

        invalid = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru"},
            headers={"Authorization": "Bearer invalid-token"},
        )
        self.assertEqual(invalid.status_code, 401)

    def test_valid_token_returns_response_structure_and_centroid_eta(self):
        token = self._create_token(diet="nonveg", city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(set(body.keys()), {"restaurants", "total"})
        self.assertEqual(body["total"], 3)
        self.assertEqual([r["id"] for r in body["restaurants"]], ["R3", "R1", "R2"])

        with self.TestingSessionLocal() as db:
            centroid_lat, centroid_lng = get_city_centroid(db, "Bengaluru")
            r3 = db.get(Restaurant, "R3")
            expected_r3_eta = calculate_delivery_eta_minutes(
                15,
                centroid_lat,
                centroid_lng,
                r3.lat,
                r3.lng,
            )

        r3_item = body["restaurants"][0]
        self.assertEqual(
            set(r3_item.keys()),
            {
                "id",
                "name",
                "city",
                "cuisine",
                "rating",
                "price_band",
                "estimated_delivery_minutes",
            },
        )
        self.assertEqual(r3_item["estimated_delivery_minutes"], expected_r3_eta)

    def test_city_and_cuisine_filtering(self):
        token = self._create_token(diet="nonveg", city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "mumbai", "cuisine": "south indian"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["restaurants"][0]["id"], "R5")

    def test_diet_and_allergen_restrictions_cannot_be_weakened(self):
        # Veg user with peanut allergen requesting diet=nonveg must not get R3 (nonveg)
        # and R1's D2 (peanut, 8m) is excluded so R1's min prep is D1 (10m)
        token = self._create_token(diet="veg", allergens=["peanut"], city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru", "diet": "nonveg"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        ids = [r["id"] for r in body["restaurants"]]
        self.assertEqual(ids, ["R1", "R2"])
        self.assertNotIn("R3", ids)

        with self.TestingSessionLocal() as db:
            centroid_lat, centroid_lng = get_city_centroid(db, "Bengaluru")
            r1 = db.get(Restaurant, "R1")
            expected_r1_eta = calculate_delivery_eta_minutes(
                10,
                centroid_lat,
                centroid_lng,
                r1.lat,
                r1.lng,
            )
        self.assertEqual(body["restaurants"][0]["estimated_delivery_minutes"], expected_r1_eta)

    def test_max_price_and_min_rating_filters(self):
        token = self._create_token(diet="nonveg", city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru", "max_price": 200, "min_rating": 4.5},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["restaurants"][0]["id"], "R1")

    def test_max_delivery_minutes_filters_slow_restaurants(self):
        token = self._create_token(diet="nonveg", city="Bengaluru")
        all_resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru"},
            headers={"Authorization": f"Bearer {token}"},
        )
        etas = {r["id"]: r["estimated_delivery_minutes"] for r in all_resp.json()["restaurants"]}
        # R3 is closest (near centroid), R2 is farthest
        self.assertLess(etas["R3"], etas["R2"])

        filtered_resp = self.client.get(
            "/api/restaurants",
            params={"city": "Bengaluru", "max_delivery_minutes": etas["R3"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(filtered_resp.status_code, 200)
        filtered_ids = [r["id"] for r in filtered_resp.json()["restaurants"]]
        self.assertIn("R3", filtered_ids)
        self.assertNotIn("R2", filtered_ids)

    def test_empty_results(self):
        token = self._create_token(diet="nonveg", city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "Chennai"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"restaurants": [], "total": 0})

    def test_cross_city_search_uses_requested_city_centroid_for_eta(self):
        # User registered in Bengaluru searching Mumbai must get ETA from Mumbai's centroid
        token = self._create_token(diet="nonveg", city="Bengaluru")
        resp = self.client.get(
            "/api/restaurants",
            params={"city": "Mumbai"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 1)

        with self.TestingSessionLocal() as db:
            mumbai_lat, mumbai_lng = get_city_centroid(db, "Mumbai")
            r5 = db.get(Restaurant, "R5")
            expected_eta = calculate_delivery_eta_minutes(
                12,
                mumbai_lat,
                mumbai_lng,
                r5.lat,
                r5.lng,
            )

        self.assertEqual(
            body["restaurants"][0]["estimated_delivery_minutes"],
            expected_eta,
        )


if __name__ == "__main__":
    unittest.main()
