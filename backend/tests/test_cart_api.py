import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.security import hash_access_token
from app.database import Base, get_db
from app.main import app
from app.models.cart import Cart, CartItem
from app.models.catalog import Dish, Restaurant
from app.models.user import User


class TestCartApi(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_cart_api.db"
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
                    description="Open restaurant",
                    lat=12.97,
                    lng=77.59,
                    rating=4.6,
                    open_hours="09:00-23:00",
                    is_open=True,
                    price_band=2,
                ),
                Restaurant(
                    id="R2",
                    name="Second Kitchen",
                    city="Bengaluru",
                    cuisine="Chinese",
                    description="Another open restaurant",
                    lat=12.98,
                    lng=77.60,
                    rating=4.5,
                    open_hours="10:00-23:00",
                    is_open=True,
                    price_band=2,
                ),
                Restaurant(
                    id="R3",
                    name="Closed Cafe",
                    city="Bengaluru",
                    cuisine="Cafe",
                    description="Closed",
                    lat=12.96,
                    lng=77.58,
                    rating=4.2,
                    open_hours="09:00-18:00",
                    is_open=False,
                    price_band=1,
                ),
            ]
            dishes = [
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
                    rating=4.6,
                ),
                Dish(
                    id="D2",
                    restaurant_id="R1",
                    name="Veg Paneer",
                    veg_type="veg",
                    jain_friendly=False,
                    spice_level=2,
                    allergens=["Dairy"],
                    price=240,
                    prep_minutes=15,
                    rating=4.7,
                ),
                Dish(
                    id="D3",
                    restaurant_id="R1",
                    name="Egg Curry",
                    veg_type="egg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=["egg"],
                    price=200,
                    prep_minutes=15,
                    rating=4.3,
                ),
                Dish(
                    id="D4",
                    restaurant_id="R1",
                    name="Chicken Biryani",
                    veg_type="nonveg",
                    jain_friendly=False,
                    spice_level=3,
                    allergens=[],
                    price=300,
                    prep_minutes=20,
                    rating=4.8,
                ),
                Dish(
                    id="D5",
                    restaurant_id="R1",
                    name="Mislabeled Chicken",
                    veg_type="nonveg",
                    jain_friendly=True,
                    spice_level=2,
                    allergens=[],
                    price=260,
                    prep_minutes=18,
                    rating=4.5,
                ),
                Dish(
                    id="D6",
                    restaurant_id="R2",
                    name="Veg Noodles",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=2,
                    allergens=[],
                    price=150,
                    prep_minutes=10,
                    rating=4.4,
                ),
                Dish(
                    id="D7",
                    restaurant_id="R3",
                    name="Closed Toast",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=1,
                    allergens=[],
                    price=100,
                    prep_minutes=8,
                    rating=4.1,
                ),
                Dish(
                    id="D8",
                    restaurant_id="R1",
                    name="Plain Curd Rice",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=0,
                    allergens=[],
                    price=140,
                    prep_minutes=8,
                    rating=4.4,
                ),
                Dish(
                    id="D9",
                    restaurant_id="R1",
                    name="Vindaloo",
                    veg_type="nonveg",
                    jain_friendly=False,
                    spice_level=4,
                    allergens=[],
                    price=320,
                    prep_minutes=22,
                    rating=4.6,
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

    def test_authentication_required_for_all_cart_endpoints(self):
        self.assertEqual(self.client.get("/api/cart").status_code, 401)
        self.assertEqual(
            self.client.post("/api/cart/items", json={"dish_id": "D1", "quantity": 1}).status_code,
            401,
        )
        self.assertEqual(
            self.client.patch("/api/cart/items/x", json={"quantity": 2}).status_code,
            401,
        )
        self.assertEqual(self.client.delete("/api/cart/items/x").status_code, 401)
        self.assertEqual(self.client.delete("/api/cart").status_code, 401)

    def test_empty_cart_behavior(self):
        token = self._create_token(diet="veg")
        resp = self.client.get(
            "/api/cart",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIsNotNone(body["cart_id"])
        self.assertIsNone(body["restaurant_id"])
        self.assertIsNone(body["restaurant_name"])
        self.assertEqual(body["status"], "active")
        self.assertEqual(body["items"], [])
        self.assertEqual(body["total_items"], 0)
        self.assertEqual(body["subtotal"], 0)

    def test_ownership_isolation(self):
        token_a = self._create_token(diet="veg")
        token_b = self._create_token(diet="veg")

        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        self.assertEqual(add_resp.status_code, 200)
        item_id = add_resp.json()["items"][0]["id"]

        # User B sees own empty cart, cannot patch or delete User A's item
        b_cart = self.client.get("/api/cart", headers={"Authorization": f"Bearer {token_b}"})
        self.assertEqual(b_cart.status_code, 200)
        self.assertEqual(b_cart.json()["items"], [])

        b_patch = self.client.patch(
            f"/api/cart/items/{item_id}",
            json={"quantity": 2},
            headers={"Authorization": f"Bearer {token_b}"},
        )
        self.assertEqual(b_patch.status_code, 404)

        b_delete = self.client.delete(
            f"/api/cart/items/{item_id}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        self.assertEqual(b_delete.status_code, 404)

    def test_all_four_diet_types_and_strict_jain(self):
        # veg rejects egg (D3) and nonveg (D4)
        veg_token = self._create_token(diet="veg")
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D3", "quantity": 1},
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D4", "quantity": 1},
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D2", "quantity": 1},
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            200,
        )

        # jain accepts D1 (veg + jain_friendly), rejects D2 (veg, not jain) and D5 (nonveg + jain_friendly)
        jain_token = self._create_token(diet="jain")
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D2", "quantity": 1},
                headers={"Authorization": f"Bearer {jain_token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D5", "quantity": 1},
                headers={"Authorization": f"Bearer {jain_token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D1", "quantity": 1},
                headers={"Authorization": f"Bearer {jain_token}"},
            ).status_code,
            200,
        )

        # eggetarian accepts D3 (egg), rejects D4 (nonveg)
        egg_token = self._create_token(diet="eggetarian")
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D4", "quantity": 1},
                headers={"Authorization": f"Bearer {egg_token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D3", "quantity": 1},
                headers={"Authorization": f"Bearer {egg_token}"},
            ).status_code,
            200,
        )

        # nonveg accepts D4
        nonveg_token = self._create_token(diet="nonveg")
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D4", "quantity": 1},
                headers={"Authorization": f"Bearer {nonveg_token}"},
            ).status_code,
            200,
        )

    def test_allergen_exclusion_and_self_cannot_override(self):
        veg_dairy_token = self._create_token(diet="veg", allergens=["dairy"])
        # D2 has allergen "Dairy" -> rejected case-insensitively
        resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D2", "quantity": 1},
            headers={"Authorization": f"Bearer {veg_dairy_token}"},
        )
        self.assertEqual(resp.status_code, 400)

        # Attempting to override self diet or allergens is rejected (422)
        override_diet = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D4", "quantity": 1, "diner_type": "self", "diet": "nonveg"},
            headers={"Authorization": f"Bearer {veg_dairy_token}"},
        )
        self.assertEqual(override_diet.status_code, 422)

        override_allergens = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D2", "quantity": 1, "diner_type": "self", "allergens": []},
            headers={"Authorization": f"Bearer {veg_dairy_token}"},
        )
        self.assertEqual(override_allergens.status_code, 422)

    def test_guest_requirements_independent_and_allergens_required(self):
        # Veg user with dairy allergy ordering for a nonveg guest without allergies
        veg_token = self._create_token(diet="veg", allergens=["dairy"])

        # Missing allergens or diet or diner_name for guest -> 422
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "Alex",
                    "diet": "nonveg",
                },
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={
                    "dish_id": "D4",
                    "quantity": 1,
                    "diner_type": "guest",
                    "diner_name": "   ",
                    "diet": "nonveg",
                    "allergens": [],
                },
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            422,
        )

        # Valid group order: D1 for self, D4 for guest Alex
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D1", "quantity": 1, "diner_type": "self"},
                headers={"Authorization": f"Bearer {veg_token}"},
            ).status_code,
            200,
        )
        guest_resp = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D4",
                "quantity": 2,
                "diner_type": "guest",
                "diner_name": "Alex",
                "diet": "nonveg",
                "allergens": [],
            },
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(guest_resp.status_code, 200)
        body = guest_resp.json()
        self.assertEqual(body["total_items"], 3)
        self.assertEqual(body["subtotal"], 180 + 2 * 300)
        self.assertEqual(len(body["items"]), 2)

        # Guest with dairy allergen cannot order D2
        guest_allergy_resp = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D2",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Sam",
                "diet": "veg",
                "allergens": ["DAIRY"],
            },
            headers={"Authorization": f"Bearer {veg_token}"},
        )
        self.assertEqual(guest_allergy_resp.status_code, 400)

    def test_snapshot_survives_user_profile_change(self):
        token = self._create_token(diet="veg", allergens=["dairy"])
        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1, "diner_type": "self"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(add_resp.status_code, 200)

        # Mutate user profile in DB to nonveg with no allergens
        with self.TestingSessionLocal() as db:
            user = db.scalar(select(User).where(User.token_hash == hash_access_token(token)))
            user.diet = "nonveg"
            user.allergens = []
            db.commit()

        cart_resp = self.client.get(
            "/api/cart",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(cart_resp.status_code, 200)
        item = cart_resp.json()["items"][0]
        self.assertEqual(item["diet"], "veg")
        self.assertEqual(item["allergens"], ["dairy"])

    def test_quantity_validation(self):
        token = self._create_token(diet="veg")
        for bad_qty in (0, -1, 51, 1.5, True, "2"):
            with self.subTest(qty=bad_qty):
                resp = self.client.post(
                    "/api/cart/items",
                    json={"dish_id": "D1", "quantity": bad_qty},
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(resp.status_code, 422)

    def test_restaurant_consistency_closed_and_clearing(self):
        token = self._create_token(diet="veg")
        # Closed restaurant dish rejected
        closed_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D7", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(closed_resp.status_code, 400)

        # Add from R1
        r1_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r1_resp.status_code, 200)
        item_id = r1_resp.json()["items"][0]["id"]

        # Adding from R2 conflicts (409)
        conflict_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D6", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(conflict_resp.status_code, 409)

        # Removing last item resets restaurant_id to None, allowing R2
        del_resp = self.client.delete(
            f"/api/cart/items/{item_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(del_resp.status_code, 200)
        self.assertIsNone(del_resp.json()["restaurant_id"])
        self.assertEqual(del_resp.json()["items"], [])

        r2_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D6", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r2_resp.status_code, 200)
        self.assertEqual(r2_resp.json()["restaurant_id"], "R2")

        # Clear cart leaves active empty cart that can accept R1 again
        clear_resp = self.client.delete(
            "/api/cart",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(clear_resp.status_code, 200)
        self.assertIsNone(clear_resp.json()["restaurant_id"])
        self.assertEqual(clear_resp.json()["total_items"], 0)
        self.assertEqual(clear_resp.json()["subtotal"], 0)

        r1_again = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r1_again.status_code, 200)
        self.assertEqual(r1_again.json()["restaurant_id"], "R1")

    def test_duplicate_item_merging_and_update_quantity(self):
        token = self._create_token(diet="nonveg")
        # Add D1 for self (qty 2)
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 2, "diner_type": "self"},
            headers={"Authorization": f"Bearer {token}"},
        )
        # Add same D1 for self again (qty 3) -> merges to qty 5
        merged = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 3, "diner_type": "self"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(merged.status_code, 200)
        self.assertEqual(len(merged.json()["items"]), 1)
        self.assertEqual(merged.json()["items"][0]["quantity"], 5)

        # Add same D1 for guest Priya -> does NOT merge because diner requirements differ
        with_guest = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D1",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Priya",
                "diet": "jain",
                "allergens": [],
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(with_guest.status_code, 200)
        self.assertEqual(len(with_guest.json()["items"]), 2)
        self.assertEqual(with_guest.json()["total_items"], 6)
        self.assertEqual(with_guest.json()["subtotal"], 6 * 180)

        # Update quantity via PATCH on the self item
        self_item_id = next(
            item["id"]
            for item in with_guest.json()["items"]
            if item["diner_type"] == "self"
        )
        patched = self.client.patch(
            f"/api/cart/items/{self_item_id}",
            json={"quantity": 4},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["total_items"], 5)
        self.assertEqual(patched.json()["subtotal"], 5 * 180)

    def test_merge_exceeding_max_quantity_returns_400(self):
        token = self._create_token(diet="veg")
        first = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 30},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(first.status_code, 200)

        overflow = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 25},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(overflow.status_code, 400)

        cart = self.client.get("/api/cart", headers={"Authorization": f"Bearer {token}"}).json()
        self.assertEqual(cart["items"][0]["quantity"], 30)

    def test_patch_closed_restaurant_returns_400(self):
        token = self._create_token(diet="veg")
        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(add_resp.status_code, 200)
        item_id = add_resp.json()["items"][0]["id"]

        with self.TestingSessionLocal() as db:
            r1 = db.get(Restaurant, "R1")
            r1.is_open = False
            db.commit()

        patch_resp = self.client.patch(
            f"/api/cart/items/{item_id}",
            json={"quantity": 2},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(patch_resp.status_code, 400)

    def test_patch_invalid_quantities_return_422(self):
        token = self._create_token(diet="veg")
        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        item_id = add_resp.json()["items"][0]["id"]

        for bad_qty in (0, -1, 51, True, 1.5):
            with self.subTest(qty=bad_qty):
                resp = self.client.patch(
                    f"/api/cart/items/{item_id}",
                    json={"quantity": bad_qty},
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(resp.status_code, 422)

    def test_nonexistent_dish_and_item_return_404(self):
        token = self._create_token(diet="veg")
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D999", "quantity": 1},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.patch(
                "/api/cart/items/nonexistent-item",
                json={"quantity": 2},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(
                "/api/cart/items/nonexistent-item",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            404,
        )

    def test_removing_one_of_two_items_preserves_restaurant_id(self):
        token = self._create_token(diet="veg")
        self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        second = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D2", "quantity": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(second.status_code, 200)
        first_item_id = second.json()["items"][0]["id"]

        after_delete = self.client.delete(
            f"/api/cart/items/{first_item_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(after_delete.status_code, 200)
        body = after_delete.json()
        self.assertEqual(body["restaurant_id"], "R1")
        self.assertEqual(len(body["items"]), 1)

    def test_partial_unique_index_one_active_cart_per_user(self):
        token = self._create_token(diet="veg")
        with self.TestingSessionLocal() as db:
            user = db.scalar(select(User).where(User.token_hash == hash_access_token(token)))
            db.add(Cart(user_id=user.id, status="checked_out"))
            db.add(Cart(user_id=user.id, status="active"))
            db.commit()

            # A second active cart for the same user must fail
            db.add(Cart(user_id=user.id, status="active"))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()

    def test_guest_allergen_strict_validation_and_normalization(self):
        token = self._create_token(diet="veg")
        # Mixed case, whitespace, and duplicates are normalized and stored in snapshot
        valid_resp = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D1",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Alex",
                "diet": "veg",
                "allergens": ["  Peanut ", "DAIRY", "peanut", "tree_nut"],
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(valid_resp.status_code, 200)
        self.assertEqual(
            valid_resp.json()["items"][0]["allergens"],
            ["dairy", "peanut", "tree_nut"],
        )

        # Invalid allergen values rejected with 422
        for bad_allergens in (["peanutt"], [""], ["shellfish", "sesame"]):
            with self.subTest(bad_allergens=bad_allergens):
                bad_resp = self.client.post(
                    "/api/cart/items",
                    json={
                        "dish_id": "D1",
                        "quantity": 1,
                        "diner_type": "guest",
                        "diner_name": "Alex",
                        "diet": "veg",
                        "allergens": bad_allergens,
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(bad_resp.status_code, 422)

    def test_max_spice_level_validation_and_accepted_values(self):
        token = self._create_token(diet="veg")
        # Invalid values: -1, 6, True, 1.5 -> 422
        for bad_spice in (-1, 6, True, 1.5):
            with self.subTest(bad_spice=bad_spice):
                resp = self.client.post(
                    "/api/cart/items",
                    json={
                        "dish_id": "D8",
                        "quantity": 1,
                        "max_spice_level": bad_spice,
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(resp.status_code, 422)

        # Valid values: 0..5 and None on D8 (spice_level=0)
        for valid_spice in (0, 1, 2, 3, 4, 5, None):
            with self.subTest(valid_spice=valid_spice):
                resp = self.client.post(
                    "/api/cart/items",
                    json={
                        "dish_id": "D8",
                        "quantity": 1,
                        "max_spice_level": valid_spice,
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(resp.status_code, 200)
                self.client.delete("/api/cart", headers={"Authorization": f"Bearer {token}"})

    def test_spice_level_enforcement_boundaries(self):
        token = self._create_token(diet="nonveg")
        # Level-0 restriction rejects D1 (spice_level=1), accepts D8 (spice_level=0)
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D1", "quantity": 1, "max_spice_level": 0},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D8", "quantity": 1, "max_spice_level": 0},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            200,
        )

        # Level-3 restriction accepts D4 (spice_level=3) and rejects D9 (spice_level=4)
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D4", "quantity": 1, "max_spice_level": 3},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/cart/items",
                json={"dish_id": "D9", "quantity": 1, "max_spice_level": 3},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code,
            400,
        )

    def test_group_order_multiple_guests_spice_limits_and_no_merge(self):
        token = self._create_token(diet="veg")
        # Guest Alex: max_spice_level=1 with D1 (spice_level=1)
        r1 = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D1",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Alex",
                "diet": "veg",
                "allergens": [],
                "max_spice_level": 1,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r1.status_code, 200)

        # Guest Priya: max_spice_level=4 with D9 (spice_level=4, nonveg)
        r2 = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D9",
                "quantity": 1,
                "diner_type": "guest",
                "diner_name": "Priya",
                "diet": "nonveg",
                "allergens": [],
                "max_spice_level": 4,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r2.status_code, 200)

        # Same dish D1 for Alex with different max_spice_level=3 does NOT merge
        r3 = self.client.post(
            "/api/cart/items",
            json={
                "dish_id": "D1",
                "quantity": 2,
                "diner_type": "guest",
                "diner_name": "Alex",
                "diet": "veg",
                "allergens": [],
                "max_spice_level": 3,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(len(r3.json()["items"]), 3)

        # GET /api/cart preserves each item's stored max_spice_level
        get_resp = self.client.get("/api/cart", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(get_resp.status_code, 200)
        spice_limits = sorted(
            (item["diner_name"], item["dish_id"], item["max_spice_level"])
            for item in get_resp.json()["items"]
        )
        self.assertEqual(
            spice_limits,
            [("Alex", "D1", 1), ("Alex", "D1", 3), ("Priya", "D9", 4)],
        )

    def test_patch_revalidates_stored_spice_restriction_and_db_check_constraint(self):
        token = self._create_token(diet="veg")
        add_resp = self.client.post(
            "/api/cart/items",
            json={"dish_id": "D1", "quantity": 1, "max_spice_level": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(add_resp.status_code, 200)
        item_id = add_resp.json()["items"][0]["id"]

        # Raise D1.spice_level above item.max_spice_level (1) -> PATCH fails with 400
        with self.TestingSessionLocal() as db:
            d1 = db.get(Dish, "D1")
            d1.spice_level = 3
            db.commit()

        patch_resp = self.client.patch(
            f"/api/cart/items/{item_id}",
            json={"quantity": 2},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(patch_resp.status_code, 400)

        # DB CHECK constraint rejects out-of-range max_spice_level (-1 and 6) directly
        for invalid_db_spice in (-1, 6):
            with self.subTest(invalid_db_spice=invalid_db_spice):
                with self.TestingSessionLocal() as db:
                    item = db.get(CartItem, item_id)
                    item.max_spice_level = invalid_db_spice
                    with self.assertRaises(IntegrityError):
                        db.commit()
                    db.rollback()


if __name__ == "__main__":
    unittest.main()
