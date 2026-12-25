from __future__ import annotations

from typing import TYPE_CHECKING

from app.models.cart import Cart
from app.models.catalog import Dish, Restaurant
from app.models.order import Order
from app.schemas.cart import CartItemResponse, CartResponse
from app.schemas.order import (
    OrderItemResponse,
    OrderPreviewResponse,
    OrderResponse,
)
from app.schemas.restaurant import DishResponse, RestaurantMenuResponse

if TYPE_CHECKING:
    from app.services.order_service import OrderPreviewResult


def serialize_cart(cart: Cart) -> CartResponse:
    """Serialize a Cart ORM object (with loaded items, dishes, and restaurant) to CartResponse."""
    items: list[CartItemResponse] = []
    total_items = 0
    subtotal = 0

    for item in cart.items:
        line_total = item.unit_price * item.quantity
        total_items += item.quantity
        subtotal += line_total
        items.append(
            CartItemResponse(
                id=item.id,
                dish_id=item.dish_id,
                dish_name=item.dish.name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=line_total,
                diner_type=item.diner_type,  # type: ignore[arg-type]
                diner_name=item.diner_name,
                diet=item.diet,  # type: ignore[arg-type]
                allergens=list(item.allergens or []),
                max_spice_level=item.max_spice_level,
            )
        )

    return CartResponse(
        cart_id=cart.id,
        restaurant_id=cart.restaurant_id,
        restaurant_name=cart.restaurant.name if cart.restaurant is not None else None,
        status=cart.status,
        items=items,
        total_items=total_items,
        subtotal=subtotal,
    )


def serialize_order_preview(result: OrderPreviewResult) -> OrderPreviewResponse:
    """Serialize an OrderPreviewResult into OrderPreviewResponse."""
    cart = result.cart
    assert cart.restaurant is not None
    items = [
        CartItemResponse(
            id=item.id,
            dish_id=item.dish_id,
            dish_name=item.dish.name,
            quantity=item.quantity,
            unit_price=item.unit_price,
            line_total=item.unit_price * item.quantity,
            diner_type=item.diner_type,  # type: ignore[arg-type]
            diner_name=item.diner_name,
            diet=item.diet,  # type: ignore[arg-type]
            allergens=list(item.allergens or []),
            max_spice_level=item.max_spice_level,
        )
        for item in cart.items
    ]

    return OrderPreviewResponse(
        confirmation_token=result.raw_confirmation_token,
        expires_at=result.confirmation.expires_at,
        restaurant_id=cart.restaurant.id,
        restaurant_name=cart.restaurant.name,
        delivery_address=result.confirmation.delivery_address,
        estimated_delivery_minutes=result.confirmation.estimated_delivery_minutes,
        items=items,
        total_items=result.total_items,
        subtotal=result.confirmation.subtotal,
        delivery_fee=result.confirmation.delivery_fee,
        total_amount=result.confirmation.total_amount,
        requires_high_value_ack=result.confirmation.requires_high_value_ack,
    )


def serialize_order(order: Order) -> OrderResponse:
    """Serialize an Order ORM object (with loaded items) to OrderResponse."""
    return OrderResponse(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        city=order.city,
        status=order.status,
        delivery_address=order.delivery_address,
        estimated_delivery_minutes=order.estimated_delivery_minutes,
        items=[
            OrderItemResponse(
                id=item.id,
                dish_id=item.dish_id,
                dish_name=item.dish_name,
                dish_veg_type=item.dish_veg_type,
                dish_spice_level=item.dish_spice_level,
                dish_allergens=list(item.dish_allergens or []),
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.line_total,
                diner_name=item.diner_name,
                diner_type=item.diner_type,  # type: ignore[arg-type]
                diet=item.diet,  # type: ignore[arg-type]
                allergens=list(item.allergens or []),
                max_spice_level=item.max_spice_level,
            )
            for item in order.items
        ],
        total_items=order.total_items,
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        total_amount=order.total_amount,
        created_at=order.created_at,
        accepted_at=order.accepted_at,
        preparing_at=order.preparing_at,
        out_for_delivery_at=order.out_for_delivery_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        cancellation_reason=order.cancellation_reason,
        updated_at=order.updated_at,
    )


def serialize_restaurant_menu(
    restaurant: Restaurant,
    dishes: list[Dish],
) -> RestaurantMenuResponse:
    """Serialize a Restaurant and its filtered Dish list into RestaurantMenuResponse."""
    dish_responses = [DishResponse.model_validate(dish) for dish in dishes]
    return RestaurantMenuResponse(
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        is_open=restaurant.is_open,
        dishes=dish_responses,
        total=len(dish_responses),
    )
