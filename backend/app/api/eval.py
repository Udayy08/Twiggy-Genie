from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import generate_access_token, hash_access_token
from app.database import get_db
from app.models.user import User
from app.schemas.eval import EvalTokenRequest, EvalTokenResponse

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post("/token", response_model=EvalTokenResponse)
def create_eval_token(
    payload: EvalTokenRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    """Create a fresh evaluation user and return its one-time bearer token."""
    raw_token = generate_access_token()
    token_hash = hash_access_token(raw_token)

    user = User(
        city=payload.city,
        diet=payload.diet,
        allergens=payload.allergens,
        budget=payload.budget,
        token_hash=token_hash,
        is_active=True,
    )
    db.add(user)
    db.commit()

    return EvalTokenResponse(token=raw_token)
