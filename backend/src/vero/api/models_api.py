from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from vero.api.deps import current_user
from vero.api.schemas import ModelOut, ModelsOut
from vero.models import User

router = APIRouter(prefix="/api/models", tags=["models"])


@router.get("", response_model=ModelsOut)
def list_models(request: Request, _user: User = Depends(current_user)) -> ModelsOut:
    reg = request.app.state.registry
    models = [ModelOut(id=m.id, provider=m.provider, label=m.label) for m in reg.models()]
    default = request.app.state.settings.default_model
    if not reg.is_known(default):
        default = models[0].id if models else None
    return ModelsOut(
        models=models,
        default=default,
        local=[m.id for m in reg.local_models()],
        private_model=reg.private_model(request.app.state.settings.private_model),
    )
