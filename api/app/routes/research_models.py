"""Research model selection and Ollama policy administration."""
from fastapi import APIRouter, Depends, HTTPException

from app.core.database import get_db
from app.core.security import User, get_current_active_user
from app.services import research_models
from app.services.research_models import ModelPolicy

router = APIRouter(prefix="/api/v1", tags=["research models"])


def require_model_admin(user: User = Depends(get_current_active_user)) -> User:
    if "admin" not in user.roles:
        raise HTTPException(403, "Only administrators can manage Research models.")
    return user


@router.get("/research/models")
def list_research_models(db=Depends(get_db), user: User = Depends(get_current_active_user)):
    return research_models.available_models(db)


@router.get("/administration/research-models")
def read_model_policy(db=Depends(get_db), user: User = Depends(require_model_admin)):
    return {"policy": research_models.read_policy(db), "installed": research_models.installed_models()}


@router.put("/administration/research-models", response_model=ModelPolicy)
def update_model_policy(
    policy: ModelPolicy, db=Depends(get_db), user: User = Depends(require_model_admin),
):
    research_models.save_policy(db, policy)
    return policy
