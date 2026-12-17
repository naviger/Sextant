"""Shared research sources and Driver citations."""
import json
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, HttpUrl, StringConstraints, field_validator

from app.core.database import get_db
from app.core.security import User, get_current_active_user
from app.routes.administration import _collection, _user_can_manage_organization

router = APIRouter(prefix="/api/v1", tags=["research"])
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
Locator = Annotated[str, StringConstraints(strip_whitespace=True, max_length=250)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Visibility = Literal["private", "shared"]
SourceId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class SourceCreate(BaseModel):
    title: Title
    url: HttpUrl
    visibility: Visibility = "private"

    @field_validator("url")
    @classmethod
    def reject_credentials(cls, value: HttpUrl) -> HttpUrl:
        if value.username is not None or value.password is not None:
            raise ValueError("Source URLs must not contain credentials")
        return value


class SourceSummary(BaseModel):
    id: str
    title: str
    visibility: Visibility
    archived: bool = False
    can_archive: bool = False


class CitationCreate(BaseModel):
    source_id: SourceId
    locator: Locator = ""
    note: Note = ""


class Citation(CitationCreate):
    id: str
    source_title: str


def _key(*parts: str) -> str:
    return sha256(json.dumps(parts).encode()).hexdigest()


def _source_summary(source: dict, user: User) -> SourceSummary:
    return SourceSummary(id=source["_key"], title=source["title"], visibility=source["visibility"],
                         archived=bool(source.get("archived")), can_archive=source["owner_id"] == user.id)


def _read_source(db, source_id: str, user: User, shared_only: bool = False) -> dict:
    source = _collection(db, "research_sources").get(source_id)
    if source and source["visibility"] == "shared":
        return source
    if source and not shared_only and source["owner_id"] == user.id:
        return source
    raise HTTPException(404, "Source not found")


@router.post("/research/sources", response_model=SourceSummary)
def register_source(payload: SourceCreate, db=Depends(get_db), user: User = Depends(get_current_active_user)):
    url = str(payload.url)
    scope = user.id if payload.visibility == "private" else ""
    source_id = _key(payload.visibility, scope, url)
    sources = _collection(db, "research_sources")
    sources.insert({
        "_key": source_id, "title": payload.title, "url": url,
        "visibility": payload.visibility, "owner_id": user.id,
    }, overwrite_mode="ignore")
    return _source_summary(sources.get(source_id), user)


@router.get("/research/sources", response_model=list[SourceSummary])
def search_sources(
    q: Annotated[str, Query(max_length=250)] = "",
    shared_only: bool = False,
    archived: bool = False,
    db=Depends(get_db),
    user: User = Depends(get_current_active_user),
):
    _collection(db, "research_sources")
    sources = db.aql.execute("""
        FOR source IN research_sources
            FILTER source.visibility == "shared" OR (!@shared_only AND source.owner_id == @owner)
            FILTER @archived ? (source.archived == true AND source.owner_id == @owner) : source.archived != true
            FILTER @query == "" OR CONTAINS(LOWER(source.title), @query) OR CONTAINS(LOWER(NOT_NULL(source.url, "")), @query)
            SORT LOWER(source.title), source._key
            LIMIT 50
            RETURN source
    """, bind_vars={"owner": user.id, "query": q.strip().lower(), "shared_only": shared_only, "archived": archived})
    return [_source_summary(source, user) for source in sources]


@router.get("/research/sources/{source_id}", response_model=SourceSummary)
def source_details(source_id: SourceId, db=Depends(get_db), user: User = Depends(get_current_active_user)):
    return _source_summary(_read_source(db, source_id, user), user)


@router.put("/research/sources/{source_id}/archive", response_model=SourceSummary)
def archive_source(source_id: SourceId, db=Depends(get_db), user: User = Depends(get_current_active_user)):
    source = _read_source(db, source_id, user)
    if source["owner_id"] != user.id:
        raise HTTPException(403, "Only the source owner can archive it.")
    _collection(db, "research_sources").update({"_key": source_id, "archived": True})
    return _source_summary(source | {"archived": True}, user)


@router.get("/research/sources/{source_id}/url")
def source_url(
    source_id: Annotated[str, Path(pattern=r"^[a-f0-9]{64}$")], response: Response,
    db=Depends(get_db), user: User = Depends(get_current_active_user),
):
    source = _read_source(db, source_id, user)
    response.headers["Cache-Control"] = "no-store"
    return {"url": source["url"]}


def _check_driver(db, cycle_id: str, driver_id: str, user: User) -> None:
    _user_can_manage_organization(user)
    driver = _collection(db, "drivers").get(driver_id)
    if not driver or driver["planning_cycle_id"] != cycle_id:
        raise HTTPException(404, "Driver not found")


def _citation(link: dict, source: dict) -> Citation:
    return Citation(
        id=link["_key"], source_id=source["_key"], source_title=source["title"],
        locator=link["locator"], note=link["note"],
    )


@router.get("/planning-cycles/{cycle_id}/drivers/{driver_id}/citations", response_model=list[Citation])
def driver_citations(cycle_id: str, driver_id: str, db=Depends(get_db), user: User = Depends(get_current_active_user)):
    _check_driver(db, cycle_id, driver_id, user)
    _collection(db, "research_citations")
    _collection(db, "research_sources")
    rows = db.aql.execute("""
        FOR citation IN research_citations
            FILTER citation.driver_id == @driver
            LET source = DOCUMENT("research_sources", citation.source_id)
            FILTER source.visibility == "shared"
            SORT LOWER(source.title), citation.locator, citation._key
            RETURN [citation, source]
    """, bind_vars={"driver": driver_id})
    return [_citation(link, source) for link, source in rows]


@router.post("/planning-cycles/{cycle_id}/drivers/{driver_id}/citations", response_model=Citation)
def cite_source(
    cycle_id: str, driver_id: str, payload: CitationCreate,
    db=Depends(get_db), user: User = Depends(get_current_active_user),
):
    _check_driver(db, cycle_id, driver_id, user)
    source = _read_source(db, payload.source_id, user, shared_only=True)
    link = {
        "_key": _key(driver_id, payload.source_id, payload.locator, payload.note),
        "driver_id": driver_id, **payload.model_dump(),
    }
    _collection(db, "research_citations").insert(link, overwrite_mode="ignore")
    return _citation(link, source)
