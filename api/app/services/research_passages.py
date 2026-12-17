"""Background passage indexing and permission-filtered evidence retrieval."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import logging
from math import isfinite
from os import getenv
import re
from time import time
from textwrap import wrap

from arango.exceptions import AQLQueryExecuteError
import httpx
from fastapi import HTTPException

from app.routes.administration import _collection
from app.routes.research import _key
from app.services.research_models import ollama_url

CAPTURES = "research_source_captures"
PASSAGES = "research_source_passages"
MODEL = getenv("RESEARCH_EMBEDDING_MODEL", "nomic-embed-text:latest")
REVISION = getenv("RESEARCH_EMBEDDING_VERSION", "1")
PROFILE = f"{MODEL}/{REVISION}"
logger = logging.getLogger(__name__)


def passages(capture):
    sections = capture.get("passages") or [{"locator": capture["locator"], "text": capture["text"]}]
    for section_number, section in enumerate(sections, start=1):
        for part, chunk in enumerate(wrap(section["text"], 1400, break_long_words=False), start=1):
            if chunk.strip():
                yield {
                    "_key": _key(capture["_key"], str(section_number), str(part)),
                    "capture_version": capture["_key"],
                    "locator": f"{section['locator']} · passage {part}",
                    "text": chunk, "content_hash": sha256(chunk.encode()).hexdigest(),
                }


def embed(texts, purpose):
    result = httpx.post(f"{ollama_url()}/api/embed", timeout=30, json={
        "model": MODEL, "input": [f"search_{purpose}: {text}" for text in texts],
    })
    result.raise_for_status()
    vectors = result.json()["embeddings"]
    dimension = len(vectors[0])
    if len(vectors) != len(texts) or not dimension or any(
        len(vector) != dimension or not any(vector) or not all(map(isfinite, vector)) for vector in vectors
    ):
        raise ValueError("Invalid evidence embeddings")
    return vectors


def index_pending(db, version=None):
    if not db.has_collection(CAPTURES):
        return
    _collection(db, PASSAGES)
    captures = db.collection(CAPTURES)
    pending = list(db.aql.execute("""
        FOR capture IN research_source_captures
            FILTER (@version == null OR capture._key == @version)
                AND capture.indexed_profile != @profile AND NOT_NULL(capture.index_retry_at, 0) <= @now
            SORT capture.captured_at
            LIMIT 1
            RETURN UNSET(capture, "original_base64")
    """, bind_vars={"profile": PROFILE, "now": time(), "version": version}))
    for capture in pending:
        rows = list(passages(capture))
        try:
            for start in range(0, len(rows), 16):
                batch = rows[start:start + 16]
                for row, vector in zip(batch, embed([row["text"] for row in batch], "document")):
                    row.update(vector=vector, embedding_profile=PROFILE, embedding_model=MODEL,
                               embedding_version=REVISION, dimension=len(vector))
        except (httpx.HTTPError, ValueError, KeyError, IndexError):
            failures = (capture.get("index_failures") or 0) + 1
            try:
                captures.update({"_key": capture["_key"], "_rev": capture["_rev"], "index_failures": failures,
                                 "index_retry_at": time() + min(900, 2 ** min(failures, 10))}, check_rev=True)
            except Exception:
                logger.debug("Capture changed during embedding retry scheduling", exc_info=True)
            return
        txn = db.begin_transaction(exclusive=[CAPTURES, PASSAGES])
        try:
            current = txn.collection(CAPTURES).get(capture["_key"])
            if current and current.get("indexed_profile") != PROFILE:
                for row in rows:
                    txn.collection(PASSAGES).insert(row, overwrite_mode="replace")
                txn.collection(CAPTURES).update({"_key": capture["_key"], "indexed_profile": PROFILE,
                                                 "index_failures": 0, "index_retry_at": 0})
            txn.commit_transaction()
        except Exception:
            txn.abort_transaction()
            raise


async def worker(db_client, stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(index_pending, db_client.db)
        except Exception:
            logger.exception("Research passage indexing failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass


def authorized_captures(db, user_id, workspace_id, organization_id, anchor, after, before, current_only):
    for name in (CAPTURES, "research_sources", "research_workspaces", "research_workspace_access", "research_attachments"):
        _collection(db, name)
    return db.aql.execute("""
        FOR capture IN research_source_captures
            FILTER (@workspace == null OR capture.workspace_id == @workspace)
                AND (@anchor == null OR @anchor IN [capture._key, capture.source_id, capture.workspace_id])
                AND (@after == null OR capture.captured_at >= @after)
                AND (@before == null OR capture.captured_at <= @before)
            LET workspace = DOCUMENT("research_workspaces", capture.workspace_id)
            FILTER workspace != null AND (@organization == null OR workspace.organization_id == @organization)
            FILTER workspace.owner_id == @user OR LENGTH(
                FOR grant IN research_workspace_access
                    FILTER grant.workspace_id == workspace._key AND grant.subject_id == @user
                        AND grant.excluded != true AND grant.role IN ["manager", "contributor", "viewer"]
                    LIMIT 1
                    RETURN 1
            ) > 0
            LET source = DOCUMENT("research_sources", capture.source_id)
            FILTER source != null
            FILTER capture.owner_id == @user OR (source.visibility == "shared" AND LENGTH(
                FOR attachment IN research_attachments
                    FILTER attachment.workspace_id == workspace._key AND attachment.audience == "workspace"
                        AND attachment.capture_version == capture._key
                    LIMIT 1
                    RETURN 1
            ) > 0)
            FILTER !@current_only OR LENGTH(
                FOR current IN research_attachments
                    FILTER current.workspace_id == workspace._key AND current.capture_version == capture._key
                        AND (current.owner_id == @user OR current.audience == "workspace")
                    LIMIT 1
                    RETURN 1
            ) > 0
            SORT capture.captured_at DESC, capture._key
            LIMIT 50
            RETURN UNSET(capture, "original_base64")
    """, bind_vars={"user": user_id, "workspace": workspace_id, "organization": organization_id, "anchor": anchor,
                    "after": after, "before": before, "current_only": current_only})



RETRIEVAL_STOP_WORDS = {
    "about", "are", "can", "could", "did", "does", "find", "for", "from", "how", "our",
    "should", "summarize", "tell", "the", "these", "this", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you",
}


def is_relevant(hit):
    """Require semantic strength or meaningful keyword coverage for automatic retrieval."""
    signals = hit["signals"]
    cosine = signals["cosine"]
    return (cosine is not None and cosine >= 0.63) or (
        signals["matches"] >= 2 and signals["lexical"] >= 0.4
    ) or (signals["matches"] == 1 and signals["lexical"] >= 0.5 and cosine is not None and cosine >= 0.5)

def query(db, user, request):
    after = request.after.astimezone(timezone.utc).isoformat() if request.after else None
    before = request.before.astimezone(timezone.utc).isoformat() if request.before else None
    captures = {row["_key"]: row for row in authorized_captures(
        db, user.id, request.workspace_id, request.organization_id, request.anchor, after, before, request.current_only,
    )}
    _collection(db, PASSAGES)
    vectors = {}
    note = None
    if request.mode != "graph" and captures:
        try:
            vector, = embed([request.query], "query")
            vectors = dict(db.aql.execute("""
                FOR passage IN research_source_passages
                    FILTER passage.capture_version IN @versions AND passage.embedding_profile == @profile
                        AND passage.dimension == LENGTH(@vector)
                    RETURN [passage._key, COSINE_SIMILARITY(passage.vector, @vector)]
            """, bind_vars={"versions": list(captures), "profile": PROFILE, "vector": vector}))
            if not vectors:
                note = "Compatible stored vectors are pending. Using authorized lexical evidence."
        except (AQLQueryExecuteError, httpx.HTTPError, ValueError, KeyError, IndexError):
            note = "The embedding service is unavailable. Using authorized lexical evidence."
    terms = set(re.findall(r"\w{3,}", request.query.casefold())) - RETRIEVAL_STOP_WORDS
    hits = []
    for capture in captures.values():
        graph = [
            {"relationship": "has_capture", "from": capture["source_id"], "to": capture["_key"]},
            {"relationship": "captured_in", "from": capture["_key"], "to": capture["workspace_id"]},
        ]
        if request.relationship and request.relationship not in {row["relationship"] for row in graph} | {"contains_passage"}:
            continue
        for row in passages(capture):
            semantic = vectors.get(row["_key"])
            matches = len(terms & set(re.findall(r"\w{3,}", row["text"].casefold())))
            lexical = matches / max(1, len(terms))
            if request.mode == "graph":
                score = 1.0
            elif request.mode == "vector" and vectors:
                if semantic is None:
                    continue
                score = semantic
            elif request.mode == "hybrid" and semantic is not None:
                score = 0.65 * max(0, semantic) + 0.35 * lexical
            else:
                score = lexical
            if score <= 0:
                continue
            hits.append({
                "title": capture["title"], "source_id": capture["source_id"], "workspace_id": capture["workspace_id"],
                "capture_version": capture["_key"], "passage_id": row["_key"],
                "locator": row["locator"], "excerpt": row["text"], "rank": score,
                "signals": {"lexical": lexical, "cosine": semantic, "matches": matches},
                "path": [*graph, {"relationship": "contains_passage", "from": capture["_key"], "to": row["_key"]}],
            })
    hits.sort(key=lambda hit: (-hit["rank"], hit["passage_id"]))
    return {"results": hits[:request.limit], "mode": request.mode, "profile": PROFILE, "fallback": note}
