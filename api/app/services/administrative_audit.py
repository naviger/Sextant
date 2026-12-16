"""Record administrative mutations in the same database transaction."""

from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi.encoders import jsonable_encoder

COLLECTION = "administrative_audit"
AUDITED = {
    "organizations": ("organization", ("name", "description", "code", "parent_organization_id", "organization_type",
                                       "status", "region", "leader", "is_root", "strategic_classification",
                                       "fiscal_responsibility", "investment_authority", "effective_date", "retirement_date")),
    "alignment_access": ("access", ("organization_id", "subject_id", "role")),
    "planning_cycle_participants": ("participant", ("planning_cycle_id", "participant_id", "participant_type")),
    "strategic_group_memberships": ("participant", ("strategic_group_id", "organization_id")),
    "strategic_groups": ("participant", ("name", "description", "group_type", "status")),
    "planning_cycles": ("cycle", ("name", "description", "status", "owner_organization_id", "owner_subject_id",
                                 "accountable_owner_name", "start_date", "end_date")),
}


class AuditedCollection:
    def __init__(self, collection, name, events, user, source):
        self.collection = collection
        self.name = name
        self.events = events
        self.user = user
        self.source = source

    def __getattr__(self, name):
        return getattr(self.collection, name)

    def _read(self, key):
        return self.collection.get(key) if self.collection.has(key) else {}

    def _record(self, key, previous, current):
        category, fields = AUDITED[self.name]
        before = {field: previous.get(field) for field in fields if field in previous}
        after = {field: current.get(field) for field in fields if field in current}
        changes = [field for field in fields if before.get(field) != after.get(field)]
        if not changes:
            return

        if self.name == "alignment_access":
            action = "Granted" if not previous else "Revoked" if not current else "Role changed"
        elif self.name in {"planning_cycle_participants", "strategic_group_memberships"}:
            action = "Added" if current else "Removed"
        elif not previous:
            action = "Created"
        elif not current:
            action = "Deleted"
        elif "status" in changes and str(after.get("status")).casefold() == "archived":
            action = "Archived"
        elif "parent_organization_id" in changes:
            action = "Moved"
        else:
            action = "Updated"

        entity = current or previous
        self.events.insert(jsonable_encoder({
            "_key": uuid4().hex,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "actor_id": self.user.id,
            "actor_name": self.user.username,
            "category": category,
            "action": action,
            "source": self.source,
            "entity_id": key,
            "entity_name": entity.get("name") or entity.get("subject_id") or entity.get("participant_id")
                           or entity.get("organization_id") or key,
            "before": before,
            "after": after,
            "fields": changes,
        }))

    def insert(self, document, **options):
        key = document["_key"]
        previous = self._read(key)
        result = self.collection.insert(document, **options)
        self._record(key, previous, self._read(key))
        return result

    def update(self, document, **options):
        key = document["_key"]
        previous = self._read(key)
        result = self.collection.update(document, **options)
        self._record(key, previous, self._read(key))
        return result

    def delete(self, key, **options):
        previous = self._read(key)
        result = self.collection.delete(key, **options)
        self._record(key, previous, {})
        return result


class AuditedDatabase:
    def __init__(self, db, user, source):
        self.db = db
        self.user = user
        self.source = source

    def collection(self, name):
        collection = self.db.collection(name)
        if name not in AUDITED:
            return collection
        return AuditedCollection(collection, name, self.db.collection(COLLECTION), self.user, self.source)


@contextmanager
def administrative_transaction(db, user, source, *, read=(), exclusive):
    if not hasattr(db, "begin_transaction"):
        yield AuditedDatabase(db, user, source)
        return

    for name in (*read, *exclusive, COLLECTION):
        if not db.has_collection(name):
            db.create_collection(name)
    transaction = db.begin_transaction(read=list(read), write=COLLECTION, exclusive=list(exclusive))
    try:
        yield AuditedDatabase(transaction, user, source)
    except BaseException:
        transaction.abort_transaction()
        raise
    else:
        transaction.commit_transaction()
