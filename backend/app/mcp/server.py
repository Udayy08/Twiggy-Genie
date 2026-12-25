from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError
from starlette.types import ASGIApp

from app.mcp.auth import MCPBearerAuthMiddleware, get_mcp_user, open_mcp_db_session
from app.schemas.eval import DietType
from app.schemas.restaurant import RestaurantSearchParams
from app.services.restaurant_service import search_restaurants_with_eta

mcp = MCPServer("twiggy-genie")


@mcp.tool()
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


def create_mcp_asgi_app() -> ASGIApp:
    """Build the Bearer-authenticated Streamable HTTP ASGI app for mounting at /mcp."""
    http_app = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
    )
    return MCPBearerAuthMiddleware(http_app)
