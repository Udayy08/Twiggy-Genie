from datetime import datetime, timezone
import unittest

from app.models.cart import Cart, CartItem
from app.models.catalog import Dish, Restaurant
from app.models.order import Order, OrderConfirmation, OrderItem
from app.schemas.serializers import (
    serialize_cart,
    serialize_order,
    serialize_order_preview,
    serialize_restaurant_menu,
)
from app.services.order_service import OrderPreviewResult


class TestSerializers(unittest.TestCase):
    def _make_restaurant(self, *, is_open: bool = True) -> Restaurant:
        return Restaurant(
            id="R1",
            name="Green Leaf",
            city="Bengaluru",
            cuisine="South Indian",
            description="Fresh",
            lat=12.97,
            lng=77.59,
            rating=4.6,
            open_hours="09:00-23:00",
            is_open=is_open,
            price_band=2,
        )

    def _make_dish(self) -> Dish:
        return Dish(
            id="D1",
            restaurant_id="R1",
            name="Masala Dosa",
            veg_type="veg",
            jain_friendly=True,
            spice_level=1,
            allergens=["dairy"],
            price=200,
            prep_minutes=12,
            rating=4.5,
        )

    def test_serialize_empty_and_populated_cart(self):
        empty_cart = Cart(
            id="c-empty",
            user_id="u1",
            restaurant_id=None,
            status="active",
        )
        empty_cart.restaurant = None
        empty_cart.items = []

        empty_resp = serialize_cart(empty_cart)
        self.assertEqual(empty_resp.cart_id, "c-empty")
        self.assertIsNone(empty_resp.restaurant_id)
        self.assertIsNone(empty_resp.restaurant_name)
        self.assertEqual(empty_resp.items, [])
        self.assertEqual(empty_resp.total_items, 0)
        self.assertEqual(empty_resp.subtotal, 0)

        restaurant = self._make_restaurant()
        dish = self._make_dish()
        cart_item = CartItem(
            id="ci1",
            cart_id="c1",
            dish_id="D1",
            quantity=3,
            diner_name="Alex",
            diner_type="guest",
            diet="veg",
            allergens=["peanut"],
            max_spice_level=2,
            unit_price=180,
        )
        cart_item.dish = dish

        cart = Cart(
            id="c1",
            user_id="u1",
            restaurant_id="R1",
            status="active",
        )
        cart.restaurant = restaurant
        cart.items = [cart_item]

        resp = serialize_cart(cart)
        self.assertEqual(resp.restaurant_id, "R1")
        self.assertEqual(resp.restaurant_name, "Green Leaf")
        self.assertEqual(resp.total_items, 3)
        self.assertEqual(resp.subtotal, 540)
        self.assertEqual(resp.items[0].line_total, 540)
        self.assertEqual(resp.items[0].max_spice_level, 2)
        self.assertEqual(resp.items[0].allergens, ["peanut"])

    def test_serialize_order_preview(self):
        now = datetime.now(timezone.utc)
        restaurant = self._make_restaurant()
        dish = self._make_dish()
        cart_item = CartItem(
            id="ci1",
            cart_id="c1",
            dish_id="D1",
            quantity=2,
            diner_name="Self",
            diner_type="self",
            diet="veg",
            allergens=[],
            max_spice_level=1,
            unit_price=200,
        )
        cart_item.dish = dish
        cart = Cart(id="c1", user_id="u1", restaurant_id="R1", status="active")
        cart.restaurant = restaurant
        cart.items = [cart_item]

        conf = OrderConfirmation(
            id="oc1",
            token_hash="hash",
            user_id="u1",
            cart_id="c1",
            cart_snapshot_hash="snap",
            delivery_address="MG Road",
            estimated_delivery_minutes=28,
            subtotal=400,
            delivery_fee=0,
            total_amount=400,
            requires_high_value_ack=False,
            expires_at=now,
        )
        result = OrderPreviewResult(
            confirmation=conf,
            raw_confirmation_token="raw-token",
            cart=cart,
            delivery_address="MG Road",
            estimated_delivery_minutes=28,
            total_items=2,
            subtotal=400,
            delivery_fee=0,
            total_amount=400,
        )
        resp = serialize_order_preview(result)
        self.assertEqual(resp.confirmation_token, "raw-token")
        self.assertEqual(resp.restaurant_id, "R1")
        self.assertEqual(resp.restaurant_name, "Green Leaf")
        self.assertEqual(resp.delivery_address, "MG Road")
        self.assertEqual(resp.estimated_delivery_minutes, 28)
        self.assertEqual(resp.total_items, 2)
        self.assertEqual(resp.subtotal, 400)
        self.assertEqual(resp.total_amount, 400)
        self.assertFalse(resp.requires_high_value_ack)
        self.assertEqual(resp.items[0].max_spice_level, 1)

    def test_serialize_order(self):
        now = datetime.now(timezone.utc)
        order_item = OrderItem(
            id="oi1",
            order_id="o1",
            dish_id="D1",
            dish_name="Masala Dosa",
            dish_veg_type="veg",
            dish_spice_level=1,
            dish_allergens=["dairy"],
            quantity=2,
            unit_price=200,
            line_total=400,
            diner_name=None,
            diner_type="self",
            diet="veg",
            allergens=["gluten"],
            max_spice_level=2,
        )
        order = Order(
            id="o1",
            user_id="u1",
            cart_id="c1",
            restaurant_id="R1",
            restaurant_name="Green Leaf",
            city="Bengaluru",
            status="ACCEPTED",
            delivery_address="MG Road",
            estimated_delivery_minutes=25,
            total_items=2,
            subtotal=400,
            delivery_fee=0,
            total_amount=400,
            created_at=now,
            accepted_at=now,
            updated_at=now,
        )
        order.items = [order_item]

        resp = serialize_order(order)
        self.assertEqual(resp.id, "o1")
        self.assertEqual(resp.status, "ACCEPTED")
        self.assertEqual(resp.accepted_at, now)
        self.assertIsNone(resp.preparing_at)
        self.assertEqual(resp.items[0].dish_allergens, ["dairy"])
        self.assertEqual(resp.items[0].allergens, ["gluten"])
        self.assertIsNone(resp.items[0].diner_name)
        self.assertEqual(resp.items[0].max_spice_level, 2)

    def test_serialize_restaurant_menu(self):
        restaurant = self._make_restaurant(is_open=False)
        dish = self._make_dish()

        resp = serialize_restaurant_menu(restaurant, [dish])
        self.assertEqual(resp.restaurant_id, "R1")
        self.assertEqual(resp.restaurant_name, "Green Leaf")
        self.assertFalse(resp.is_open)
        self.assertEqual(resp.total, 1)
        self.assertEqual(resp.dishes[0].id, "D1")

        empty_resp = serialize_restaurant_menu(restaurant, [])
        self.assertEqual(empty_resp.total, 0)
        self.assertEqual(empty_resp.dishes, [])


if __name__ == "__main__":
    unittest.main()
