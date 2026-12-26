from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import StrictInt, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp

from app.mcp.auth import MCPBearerAuthMiddleware, get_mcp_user, open_mcp_db_session
from app.schemas.cart import AddCartItemRequest, DinerType, validate_supported_allergens
from app.schemas.eval import DietType
from app.schemas.order import (
    CancelOrderRequest,
    OrderPreviewRequest,
    PlaceOrderRequest,
)
from app.schemas.restaurant import RestaurantSearchParams
from app.schemas.serializers import (
    serialize_cart,
    serialize_order,
    serialize_order_preview,
    serialize_restaurant_menu,
)
from app.services.cart_service import (
    CartConflictError,
    CartNotFoundError,
    CartValidationError,
    add_cart_item,
    get_or_create_active_cart,
)
from app.services.order_service import (
    OrderConflictError,
    OrderNotFoundError,
    OrderValidationError,
    cancel_order,
    get_order_for_user,
    place_order,
    preview_order,
)
from app.services.restaurant_service import (
    get_restaurant_menu,
    search_restaurants_with_eta,
)

def register_tools(mcp_server: MCPServer) -> None:
    """Register all Twiggy Genie MCP tools on the given MCPServer instance."""

    @mcp_server.tool()
    def search_restaurants(
        city: str,
        cuisine: str | None = None,
        diet: DietType | None = None,
        max_price: int | None = None,
        min_rating: float | None = None,
        max_delivery_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Search open restaurants in a city matching filters, ETA, and user dietary safety."""
        try:
            params = RestaurantSearchParams(
                city=city,
                cuisine=cuisine,
                diet=diet,
                max_price=max_price,
                min_rating=min_rating,
                max_delivery_minutes=max_delivery_minutes,
            )
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc

        with open_mcp_db_session() as db:
            user = get_mcp_user(db)
            result = search_restaurants_with_eta(db=db, user=user, params=params)
            return result.model_dump(mode="json")

    @mcp_server.tool()
    def get_menu(
        restaurant_id: str,
        max_price: StrictInt | None = None,
        diner_type: DinerType = "self",
        diet: DietType | None = None,
        allergens: list[str] | None = None,
    ) -> dict[str, Any]:
        """Retrieve a restaurant's menu filtered for the authenticated user or an explicit guest."""
        cleaned_restaurant_id = restaurant_id.strip()
        if not cleaned_restaurant_id:
            raise ToolError("restaurant_id must not be empty.")

        if max_price is not None and (isinstance(max_price, bool) or max_price <= 0):
            raise ToolError("max_price must be a positive integer.")

        if diner_type == "self":
            if diet is not None or allergens is not None:
                raise ToolError(
                    "Cannot override diet or allergens when diner_type is 'self'."
                )
            effective_diet: str | None = None
            effective_allergens: list[str] | None = None
        else:
            if diet is None:
                raise ToolError("diet is required when diner_type is 'guest'.")
            if allergens is None:
                raise ToolError(
                    "allergens must be explicitly declared when diner_type is 'guest' (use [] if none)."
                )
            try:
                effective_allergens = validate_supported_allergens(allergens)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            effective_diet = diet

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                result = get_restaurant_menu(
                    db=db,
                    user=user,
                    restaurant_id=cleaned_restaurant_id,
                    max_price=max_price,
                    diet=effective_diet,
                    allergens=effective_allergens,
                )
                if result is None:
                    raise ToolError(f"Restaurant '{cleaned_restaurant_id}' not found.")
                restaurant, dishes = result
                return serialize_restaurant_menu(restaurant, dishes).model_dump(
                    mode="json"
                )
        except ToolError:
            raise
        except SQLAlchemyError as exc:
            raise ToolError("Unable to retrieve restaurant menu.") from exc

    @mcp_server.tool()
    def add_to_cart(
        dish_id: str,
        quantity: StrictInt,
        diner_type: DinerType = "self",
        diner_name: str | None = None,
        diet: DietType | None = None,
        allergens: list[str] | None = None,
        max_spice_level: StrictInt | None = None,
    ) -> dict[str, Any]:
        """Add a dish to the authenticated user's cart for self or an explicit guest."""
        try:
            payload = AddCartItemRequest(
                dish_id=dish_id,
                quantity=quantity,
                diner_type=diner_type,
                diner_name=diner_name,
                diet=diet,
                allergens=allergens,
                max_spice_level=max_spice_level,
            )
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                cart = add_cart_item(db, user, payload)
                return serialize_cart(cart).model_dump(mode="json")
        except (CartNotFoundError, CartConflictError, CartValidationError) as exc:
            raise ToolError(str(exc)) from exc
        except SQLAlchemyError as exc:
            raise ToolError("Unable to update cart.") from exc

    @mcp_server.tool()
    def view_cart() -> dict[str, Any]:
        """Return the authenticated user's active cart and item snapshots."""
        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                cart = get_or_create_active_cart(db, user)
                return serialize_cart(cart).model_dump(mode="json")
        except SQLAlchemyError as exc:
            raise ToolError("Unable to retrieve cart.") from exc

    @mcp_server.tool(name="preview_order")
    def preview_order_tool(
        delivery_address: str | None = None,
    ) -> dict[str, Any]:
        """Preview the authenticated user's active cart and issue a one-time confirmation token."""
        try:
            payload = OrderPreviewRequest(delivery_address=delivery_address)
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                result = preview_order(
                    db,
                    user,
                    delivery_address=payload.delivery_address,
                )
                return serialize_order_preview(result).model_dump(mode="json")
        except OrderValidationError as exc:
            raise ToolError(str(exc)) from exc
        except (ValueError, SQLAlchemyError) as exc:
            raise ToolError("Unable to preview order.") from exc

    @mcp_server.tool(name="place_order")
    def place_order_tool(
        confirmation_token: str,
        acknowledge_high_value: bool = False,
    ) -> dict[str, Any]:
        """Confirm and place an order from a valid, unused confirmation token."""
        try:
            payload = PlaceOrderRequest(
                confirmation_token=confirmation_token,
                acknowledge_high_value=acknowledge_high_value,
            )
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                order = place_order(
                    db,
                    user,
                    confirmation_token=payload.confirmation_token,
                    acknowledge_high_value=payload.acknowledge_high_value,
                )
                return serialize_order(order).model_dump(mode="json")
        except (OrderNotFoundError, OrderConflictError, OrderValidationError) as exc:
            raise ToolError(str(exc)) from exc
        except SQLAlchemyError as exc:
            raise ToolError("Unable to place order.") from exc

    @mcp_server.tool(name="track_order")
    def track_order_tool(order_id: str) -> dict[str, Any]:
        """Retrieve and track an order owned by the authenticated user."""
        cleaned_order_id = order_id.strip()
        if not cleaned_order_id:
            raise ToolError("order_id must not be empty.")

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                order = get_order_for_user(db, user, cleaned_order_id)
                return serialize_order(order).model_dump(mode="json")
        except OrderNotFoundError as exc:
            raise ToolError(str(exc)) from exc
        except SQLAlchemyError as exc:
            raise ToolError("Unable to retrieve order.") from exc

    @mcp_server.tool(name="cancel_order")
    def cancel_order_tool(
        order_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Cancel an owned order if it is in PLACED or ACCEPTED status."""
        cleaned_order_id = order_id.strip()
        if not cleaned_order_id:
            raise ToolError("order_id must not be empty.")

        try:
            payload = CancelOrderRequest(reason=reason)
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc

        try:
            with open_mcp_db_session() as db:
                user = get_mcp_user(db)
                order = cancel_order(
                    db,
                    user,
                    cleaned_order_id,
                    reason=payload.reason,
                )
                return serialize_order(order).model_dump(mode="json")
        except (OrderNotFoundError, OrderConflictError) as exc:
            raise ToolError(str(exc)) from exc
        except SQLAlchemyError as exc:
            raise ToolError("Unable to cancel order.") from exc


def create_mcp_server() -> MCPServer:
    """Create a fresh MCPServer instance with all Twiggy Genie tools registered."""
    server = MCPServer("twiggy-genie")
    register_tools(server)
    return server


mcp = create_mcp_server()


def create_mcp_asgi_app(mcp_server: MCPServer | None = None) -> ASGIApp:
    """Build the Bearer-authenticated Streamable HTTP ASGI app for mounting at /mcp."""
    target = mcp_server or mcp
    http_app = target.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
    )
    return MCPBearerAuthMiddleware(http_app)
