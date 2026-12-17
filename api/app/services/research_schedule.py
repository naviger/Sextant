"""Durable schedules for private publication searches."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from arango.exceptions import DocumentUpdateError
from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field

from app.routes.administration import _collection
from app.services import publication_analysis, research_ai
from app.services.research_access import workspace_access

RUNS = "research_search_runs"
SCHEDULES = "research_search_schedules"
LOGGER = logging.getLogger(__name__)
LEASE_SECONDS = 300


class ScheduleCreate(BaseModel):
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    cadence: str = Field(pattern="^(daily|weekly)$")
    start_at: AwareDatetime
    timezone: str = Field(min_length=1, max_length=100)


class ScheduleUpdate(BaseModel):
    enabled: bool


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "Choose a valid timezone.") from exc


def next_after(schedule: dict, now: datetime) -> datetime:
    local_zone = zone(schedule["timezone"])
    anchor = datetime.fromtimestamp(schedule["start_at"], local_zone)
    local_now = now.astimezone(local_zone)
    days = 1 if schedule["cadence"] == "daily" else 7
    elapsed = (local_now.date() - anchor.date()).days
    periods = max(0, elapsed // days)
    candidate = anchor + timedelta(days=periods * days)
    if candidate.timestamp() <= now.timestamp():
        candidate = anchor + timedelta(days=(periods + 1) * days)
    return candidate.astimezone(timezone.utc)


def public_schedule(doc: dict) -> dict:
    result = {key: doc.get(key) for key in (
        "query", "cadence", "timezone", "enabled", "next_run", "last_run", "status", "results", "error",
        "synthesis", "model", "analysis_error",
    )}
    for field in ("next_run", "last_run"):
        timestamp = result.get(field)
        result[field] = datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp else None
    return result | {"id": doc["_key"]}


def _can_run(db, schedule: dict) -> bool:
    subject = schedule["owner_id"]
    if db.has_collection("users"):
        user = db.collection("users").get(subject)
        if user and user.get("is_active") is False:
            return False
    try:
        workspace_access(db, schedule["workspace_id"], subject)
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            return False
        raise
    return True


def run_due(db, now: datetime | None = None) -> bool:
    """Claim one due search. A revision check keeps concurrent workers from sharing its lease."""
    if not db.has_collection(SCHEDULES):
        return False
    now = now or datetime.now(timezone.utc)
    seconds = now.timestamp()
    rows = db.aql.execute("""
        FOR schedule IN research_search_schedules
            FILTER schedule.enabled AND schedule.next_run <= @now
            FILTER schedule.lease_until == null OR schedule.lease_until <= @now
            SORT schedule.next_run, schedule._key
            LIMIT 1
            RETURN schedule
    """, bind_vars={"now": seconds})
    doc = next(iter(rows), None)
    if not doc:
        return False
    lease = uuid4().hex
    schedules = db.collection(SCHEDULES)
    try:
        schedules.update({
            "_key": doc["_key"], "_rev": doc["_rev"],
            "lease": lease, "lease_until": seconds + LEASE_SECONDS,
        }, check_rev=True)
    except DocumentUpdateError as exc:
        if exc.error_code in {1200, 1202}:
            return True
        raise

    result = {"lease": None, "lease_until": None, "last_run": seconds}
    if _can_run(db, doc):
        try:
            terms = doc.get("search_terms")
            publications = (research_ai.search_publications(doc["query"], terms) if terms
                            else research_ai.search_publications(doc["query"]))
            analysis = publication_analysis.analyze(
                db, doc.get("prompt") or doc["query"], publications, doc.get("requested_model") or "default",
            )
            result.update(**analysis, status="succeeded", error=None)
        except HTTPException:
            result.update(status="failed", error="Publication search was unavailable. The next run will retry.")
        if _can_run(db, doc):
            result["next_run"] = next_after(doc, now).timestamp()
        else:
            result.update(enabled=False, status="paused", error="Workspace access was removed.", results=[], synthesis=[])
    else:
        result.update(enabled=False, status="paused", error="Workspace access was removed.", results=[], synthesis=[])

    current = schedules.get(doc["_key"])
    if current and current.get("lease") == lease and current["enabled"]:
        try:
            schedules.update({"_key": doc["_key"], "_rev": current["_rev"], **result}, check_rev=True)
        except DocumentUpdateError as exc:
            if exc.error_code not in {1200, 1202}:
                raise
    return True


async def worker(db_client, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            worked = await asyncio.to_thread(lambda: run_due(db_client.db))
        except Exception:
            LOGGER.exception("Research schedule worker could not complete its polling cycle")
            worked = False
        try:
            await asyncio.wait_for(stop.wait(), timeout=1 if worked else 15)
        except TimeoutError:
            pass
