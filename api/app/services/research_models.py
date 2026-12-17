"""Ollama inventory and the administrator-managed research model policy."""
import os
from typing import Annotated

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints

from app.routes.administration import _collection

ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
COLLECTION = "research_model_policy"
POLICY_KEY = "ollama"


class ModelPolicy(BaseModel):
    enabled: list[ModelName] = Field(min_length=1, max_length=25)
    default: ModelName


class InstalledModel(BaseModel):
    name: ModelName
    size: int = 0


def ollama_url() -> str:
    return os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")


def installed_models() -> list[InstalledModel]:
    try:
        response = httpx.get(f"{ollama_url()}/api/tags", timeout=5)
        response.raise_for_status()
        return sorted([
            InstalledModel(name=item["name"], size=item.get("size", 0))
            for item in response.json()["models"]
            if not item.get("remote_host") and not item.get("remote_model")
            and not item["name"].endswith(("-cloud", ":cloud"))
        ], key=lambda item: item.name.casefold())
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "The Ollama model inventory is unavailable.") from exc


def check_completion_model(name: str) -> None:
    try:
        response = httpx.post(f"{ollama_url()}/api/show", timeout=5, json={"model": name})
        response.raise_for_status()
        details = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, f"Could not verify Ollama model {name}.") from exc
    if details.get("remote_host") or details.get("remote_model") or "completion" not in details.get("capabilities", []):
        raise HTTPException(422, f"{name} must be a local text-generation model.")


def read_policy(db) -> ModelPolicy:
    doc = _collection(db, COLLECTION).get(POLICY_KEY)
    if doc:
        return ModelPolicy.model_validate(doc)
    default = os.getenv("RESEARCH_OLLAMA_MODEL", "qwen3:4b")
    return ModelPolicy(enabled=[default], default=default)


def save_policy(db, policy: ModelPolicy) -> None:
    if len(set(policy.enabled)) != len(policy.enabled) or policy.default not in policy.enabled:
        raise HTTPException(422, "Enable each model once and choose an enabled model as the default.")
    installed = {item.name for item in installed_models()}
    if missing := set(policy.enabled) - installed:
        raise HTTPException(422, f"Models must be installed in local Ollama: {', '.join(sorted(missing))}.")
    for name in policy.enabled:
        check_completion_model(name)
    _collection(db, COLLECTION).insert({"_key": POLICY_KEY, **policy.model_dump()}, overwrite_mode="replace")


def available_models(db) -> dict:
    policy = read_policy(db)
    models = [item for item in installed_models() if item.name in policy.enabled]
    return {"models": models, "default": policy.default if any(item.name == policy.default for item in models) else None}


def resolve_model(db, requested: str | None) -> str:
    policy = read_policy(db)
    model = requested or policy.default
    if model not in policy.enabled:
        raise HTTPException(403, "That model is not enabled for Research.")
    if not any(item.name == model for item in installed_models()):
        raise HTTPException(409, "That model is no longer installed in Ollama. Select another enabled model.")
    return model
