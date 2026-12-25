import hashlib
import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def generate_access_token() -> str:
    """Generate a cryptographically secure random bearer token."""
    return secrets.token_urlsafe(32)


def hash_access_token(token: str) -> str:
    """Return the SHA-256 hexadecimal digest of the given bearer token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def authenticate_bearer_token(raw_token: str, db: Session) -> User:
    """Validate a raw Bearer token and return the active User or raise HTTP 401."""
    cleaned_token = raw_token.strip()
    if not cleaned_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hash_access_token(cleaned_token)
    user = db.scalar(select(User).where(User.token_hash == token_hash))
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Authenticate the request via Bearer token and return the active User."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return authenticate_bearer_token(credentials.credentials, db)
