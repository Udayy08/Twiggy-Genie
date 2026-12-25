import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.catalog import Dish, Restaurant
from app.models.user import User
from app.schemas.restaurant import RestaurantSearchParams
from app.services.restaurant_service import search_restaurants


class TestRestaurantService(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_service.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )
        Base.metadata.create_all(bind=self.engine)
        self.db = self.SessionLocal()
        self._seed_test_data()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _make_user(self, *, diet: str = "nonveg", allergens: list[str] | None = None) -> User:
        return User(
            city="Bengaluru",
            diet=diet,
            allergens=allergens or [],
            budget=500,
            token_hash="test-hash",
            is_active=True,
        )

    def _seed_test_data(self):
        restaurants = [
            Restaurant(
                id="R1",
                name="Green Leaf",
                city="Bengaluru",
                cuisine="South Indian",
                description="Veg & Jain",
                lat=12.97,
                lng=77.59,
                rating=4.6,
                open_hours="09:00-22:00",
                is_open=True,
                price_band=3,
            ),
            Restaurant(
                id="R2",
                name="Egg & Grill",
                city="Bengaluru",
                cuisine="North Indian",
                description="Egg & Nonveg",
                lat=12.98,
                lng=77.60,
                rating=4.2,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=1,
            ),
            Restaurant(
                id="R3",
                name="Spice Route",
                city="Bengaluru",
                cuisine="North Indian",
                description="Nonveg only",
                lat=12.99,
                lng=77.61,
                rating=4.8,
                open_hours="11:00-23:00",
                is_open=True,
                price_band=2,
            ),
            Restaurant(
                id="R4",
                name="Closed Cafe",
                city="Bengaluru",
                cuisine="South Indian",
                description="Closed",
                lat=12.95,
                lng=77.58,
                rating=4.9,
                open_hours="08:00-20:00",
                is_open=False,
                price_band=1,
            ),
            Restaurant(
                id="R5",
                name="Mumbai Bites",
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
                name="Plain Dosa",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                allergens=["dairy"],
                price=120,
                prep_minutes=12,
                rating=4.5,
            ),
            Dish(
                id="D2",
                restaurant_id="R1",
                name="Jain Idli",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                allergens=[],
                price=250,
                prep_minutes=18,
                rating=4.7,
            ),
            Dish(
                id="D3",
                restaurant_id="R2",
                name="Egg Curry",
                veg_type="egg",
                jain_friendly=False,
                spice_level=3,
                allergens=["egg"],
                price=200,
                prep_minutes=15,
                rating=4.1,
            ),
            Dish(
                id="D4",
                restaurant_id="R2",
                name="Peanut Salad",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                allergens=["peanut"],
                price=180,
                prep_minutes=8,
                rating=4.0,
            ),
            Dish(
                id="D5",
                restaurant_id="R3",
                name="Butter Chicken",
                veg_type="nonveg",
                jain_friendly=False,
                spice_level=3,
                allergens=["dairy"],
                price=320,
                prep_minutes=20,
                rating=4.8,
            ),
            Dish(
                id="D6",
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
                id="D7",
                restaurant_id="R5",
                name="Mumbai Dosa",
                veg_type="veg",
                jain_friendly=True,
                spice_level=2,
                allergens=[],
                price=150,
                prep_minutes=14,
                rating=4.4,
            ),
        ]
        self.db.add_all(restaurants)
        self.db.add_all(dishes)
        self.db.commit()

    def test_city_case_insensitive_and_excludes_closed(self):
        user = self._make_user(diet="nonveg")
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="  bengaluru "),
        )
        ids = [r.restaurant.id for r in results]
        self.assertEqual(ids, ["R3", "R1", "R2"])
        self.assertNotIn("R4", ids)
        self.assertNotIn("R5", ids)

    def test_cuisine_case_insensitive_filter(self):
        user = self._make_user(diet="nonveg")
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="Bengaluru", cuisine="north indian"),
        )
        self.assertEqual([r.restaurant.id for r in results], ["R3", "R2"])

    def test_min_rating_filter(self):
        user = self._make_user(diet="nonveg")
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="Bengaluru", min_rating=4.5),
        )
        self.assertEqual([r.restaurant.id for r in results], ["R3", "R1"])

    def test_max_price_uses_dish_price_not_price_band(self):
        user = self._make_user(diet="nonveg")
        # R1 has price_band=3 but D1 costs 120; R2 has price_band=1 but cheapest dish is 180
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="Bengaluru", max_price=150),
        )
        self.assertEqual([r.restaurant.id for r in results], ["R1"])
        self.assertEqual(results[0].min_prep_minutes, 12)

    def test_diet_veg_jain_eggetarian_nonveg(self):
        veg_ids = [
            r.restaurant.id
            for r in search_restaurants(
                self.db,
                self._make_user(diet="veg"),
                RestaurantSearchParams(city="Bengaluru"),
            )
        ]
        self.assertEqual(veg_ids, ["R1", "R2"])

        jain_ids = [
            r.restaurant.id
            for r in search_restaurants(
                self.db,
                self._make_user(diet="jain"),
                RestaurantSearchParams(city="Bengaluru"),
            )
        ]
        self.assertEqual(jain_ids, ["R1", "R2"])

        egg_ids = [
            r.restaurant.id
            for r in search_restaurants(
                self.db,
                self._make_user(diet="eggetarian"),
                RestaurantSearchParams(city="Bengaluru"),
            )
        ]
        self.assertEqual(egg_ids, ["R1", "R2"])

    def test_params_diet_narrows_but_never_weakens_user_diet(self):
        # Veg user requesting nonveg must NOT get R3 (nonveg-only)
        veg_user = self._make_user(diet="veg")
        results = search_restaurants(
            self.db,
            veg_user,
            RestaurantSearchParams(city="Bengaluru", diet="nonveg"),
        )
        self.assertEqual([r.restaurant.id for r in results], ["R1", "R2"])

        # Nonveg user requesting veg narrows to veg-compatible restaurants
        nonveg_user = self._make_user(diet="nonveg")
        narrowed = search_restaurants(
            self.db,
            nonveg_user,
            RestaurantSearchParams(city="Bengaluru", diet="veg"),
        )
        self.assertEqual([r.restaurant.id for r in narrowed], ["R1", "R2"])

    def test_allergen_exclusion_and_min_prep_minutes(self):
        # User allergic to Peanut and Dairy:
        # R1 loses D1 (dairy, 12m) -> keeps D2 (18m)
        # R2 loses D4 (peanut, 8m) -> keeps D3 (egg, 15m)
        # R3 loses D5 (dairy) -> excluded completely
        user = self._make_user(diet="nonveg", allergens=["Peanut", "dairy"])
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="Bengaluru"),
        )
        self.assertEqual([(r.restaurant.id, r.min_prep_minutes) for r in results], [("R1", 18), ("R2", 15)])

    def test_empty_result_set(self):
        user = self._make_user(diet="nonveg")
        results = search_restaurants(
            self.db,
            user,
            RestaurantSearchParams(city="Chennai"),
        )
        self.assertEqual(results, [])

    def test_jain_requires_veg_and_jain_friendly(self):
        r_nonveg_jain = Restaurant(
            id="R6",
            name="Mislabeled Nonveg Jain",
            city="Bengaluru",
            cuisine="North Indian",
            description="Has nonveg dish marked jain_friendly",
            lat=12.96,
            lng=77.62,
            rating=4.9,
            open_hours="10:00-23:00",
            is_open=True,
            price_band=2,
        )
        r_veg_non_jain = Restaurant(
            id="R7",
            name="Veg Not Jain",
            city="Bengaluru",
            cuisine="South Indian",
            description="Has veg dish with jain_friendly=False",
            lat=12.94,
            lng=77.63,
            rating=4.9,
            open_hours="10:00-23:00",
            is_open=True,
            price_band=2,
        )
        d_nonveg_jain = Dish(
            id="D8",
            restaurant_id="R6",
            name="Mislabeled Chicken",
            veg_type="nonveg",
            jain_friendly=True,
            spice_level=2,
            allergens=[],
            price=220,
            prep_minutes=15,
            rating=4.5,
        )
        d_veg_non_jain = Dish(
            id="D9",
            restaurant_id="R7",
            name="Onion Garlic Dal",
            veg_type="veg",
            jain_friendly=False,
            spice_level=2,
            allergens=[],
            price=180,
            prep_minutes=12,
            rating=4.4,
        )
        self.db.add_all([r_nonveg_jain, r_veg_non_jain, d_nonveg_jain, d_veg_non_jain])
        self.db.commit()

        jain_user = self._make_user(diet="jain")
        results = search_restaurants(
            self.db,
            jain_user,
            RestaurantSearchParams(city="Bengaluru"),
        )
        ids = [r.restaurant.id for r in results]
        # R1 (D2: veg + jain_friendly=True) and R2 (D4: veg + jain_friendly=True) pass;
        # R6 (nonveg + jain_friendly=True) and R7 (veg + jain_friendly=False) do not pass.
        self.assertIn("R1", ids)
        self.assertIn("R2", ids)
        self.assertNotIn("R6", ids)
        self.assertNotIn("R7", ids)


if __name__ == "__main__":
    unittest.main()
