"""Application-managed permissions on an organizational scope."""

from hashlib import sha256
from typing import Literal

AlignmentRole = Literal["owner", "reviewer"]
COLLECTION = "alignment_access"


def assignment_key(organization_id: str, subject_id: str) -> str:
    return sha256(f"{organization_id}\0{subject_id}".encode()).hexdigest()


def assignments(db, filters=None):
    if hasattr(db, "has_collection") and not db.has_collection(COLLECTION):
        return []
    collection = db.collection(COLLECTION)
    return collection.find(filters) if filters else collection.all()


def scope_roles(db, subject_id):
    return {record["organization_id"]: record["role"]
            for record in assignments(db, {"subject_id": subject_id})}
