from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.security import authenticate_bearer_token
from app.database import get_db
from app.models.user import User

current_mcp_user_id: ContextVar[str | None] = ContextVar(
    "current_mcp_user_id",
    default=None,
)


@contextmanager
def open_mcp_db_session() -> Iterator[Session]:
    """Open a DB session honoring FastAPI dependency overrides for tests."""
    from app.main import app

    provider = app.dependency_overrides.get(get_db, get_db)
    gen = provider()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def get_mcp_user(db: Session) -> User:
    """Resolve the active User for the current authenticated MCP request."""
    user_id = current_mcp_user_id.get()
    if not user_id:
        raise RuntimeError("Authenticated MCP user context is missing.")

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise RuntimeError("Authenticated MCP user is inactive or not found.")
    return user


def _extract_bearer_token(headers: list[tuple[bytes, bytes]]) -> str | None:
    for name, value in headers:
        if name.lower() == b"authorization":
            decoded = value.decode("latin-1").strip()
            scheme, _, token = decoded.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return ""
    return None


class MCPBearerAuthMiddleware:
    """ASGI middleware enforcing Bearer authentication on the mounted MCP app."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_token = _extract_bearer_token(scope.get("headers", []))
        if not raw_token:
            response = JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid authentication credentials."},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        try:
            with open_mcp_db_session() as db:
                user = authenticate_bearer_token(raw_token, db)
                authenticated_user_id = user.id
                authenticated_token_hash = user.token_hash
        except HTTPException as exc:
            response = JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers=exc.headers or {"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        forward_scope = dict(scope)
        forward_scope["user"] = AuthenticatedUser(
            AccessToken(
                token=authenticated_token_hash,
                client_id=authenticated_user_id,
                scopes=[],
                subject=authenticated_user_id,
            )
        )
        root_path = forward_scope.get("root_path", "")
        if root_path and forward_scope.get("path") == root_path:
            forward_scope["path"] = f"{root_path}/"

        ctx_token = current_mcp_user_id.set(authenticated_user_id)
        try:
            await self.app(forward_scope, receive, send)
        finally:
            current_mcp_user_id.reset(ctx_token)
