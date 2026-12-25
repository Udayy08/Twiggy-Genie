from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

import app.models  # noqa: F401
from app.api.cart import router as cart_router
from app.api.eval import router as eval_router
from app.api.orders import router as orders_router
from app.api.restaurants import router as restaurants_router
from app.database import Base, engine
from app.mcp import create_mcp_asgi_app, mcp


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    async with mcp.session_manager.run():
        yield


class _MCPPathMiddleware:
    """Normalize exact /mcp path to /mcp/ before Starlette's Mount issues a 307 redirect."""

    def __init__(self, asgi_app: ASGIApp) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
        await self.asgi_app(scope, receive, send)


app = FastAPI(
    title="Twiggy Genie Commerce API",
    description="Commerce backend for the Twiggy Genie MCP food-ordering agent.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(_MCPPathMiddleware)

app.include_router(eval_router)
app.include_router(restaurants_router)
app.include_router(cart_router)
app.include_router(orders_router)
app.mount("/mcp", create_mcp_asgi_app())


@app.get("/health", tags=["Health"])
def health_check():
    return {"status": "ok", "service": "twiggy-commerce-api"}
