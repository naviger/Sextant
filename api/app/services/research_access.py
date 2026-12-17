"""Workspace grants and audience checks."""
from typing import Literal

from fastapi import HTTPException

from app.routes.administration import _collection
from app.routes.research import _key

Role = Literal["viewer", "contributor", "manager"]
MembershipRole = Literal["viewer", "contributor", "manager", "owner"]
ROLE_ORDER = {"viewer": 1, "contributor": 2, "manager": 3, "owner": 4}


def access_record(db, workspace_id: str, subject_id: str) -> dict:
    records = _collection(db, "research_workspace_access")
    return records.get(_key(workspace_id, subject_id)) or {}


def workspace_access(db, workspace_id: str, subject_id: str, minimum: Role = "viewer") -> tuple[dict, MembershipRole]:
    workspace = _collection(db, "research_workspaces").get(workspace_id)
    if workspace and workspace["owner_id"] == subject_id:
        return workspace, "owner"
    if workspace:
        record = access_record(db, workspace_id, subject_id)
        role = record.get("role")
        if not record.get("excluded") and role:
            if ROLE_ORDER[role] < ROLE_ORDER[minimum]:
                raise HTTPException(403, "Your workspace role does not allow this action")
            return workspace, role
    raise HTTPException(404, "Research workspace not found")
