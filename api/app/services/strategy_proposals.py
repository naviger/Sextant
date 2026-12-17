"""Workspace proposals and their relationships in Sextant's strategy graph."""
import re
from typing import Literal

from arango.exceptions import GraphCreateError
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.services import research_ai

from app.routes.administration import _collection

GRAPH = "research_strategy_graph"
PROPOSALS = "strategy_proposals"
LINKS = "research_strategy_proposal_links"
COLLECTIONS = {
    "driver": "drivers", "goal": "strategic_objectives", "initiative": "initiatives",
    "question": "strategic_questions", "capability": "capabilities",
}
DRIVER_GUIDANCE = (
    "A strategic driver is an evidenced internal or external factor that materially influences the "
    "organization's strategy and long-term success. It may affect demand, competition, regulation, "
    "economics, or organizational capabilities. Name the factor in the title. Explain its long-term "
    "business impact in rationale and identify the strategic choice it changes in decision_basis. "
    "Keep isolated technical findings, process relationships, and local operating effects in the analysis "
    "unless the evidence and organizational context connect them to a material strategic choice. "
    "Do not assume the organization faces a condition simply because a source studied it. "
)

PROPOSAL_GUIDANCE = (
    " Proposals are optional. Return at most two, and only if materially useful, grounded, and distinct. "
    + DRIVER_GUIDANCE +
    "A goal is a measurable desired "
    "outcome with a metric and a supported target or milestone. An initiative is a feasible action with "
    "a concrete deliverable and first step. A capability "
    "is a repeatable ability the organization needs. Keep research questions in follow-ups. Do not recast the same idea as multiple types. "
    "For goals, initiatives, and capabilities, use rationale for why the proposal matters and decision_basis "
    "for the concrete evidence, measure, deliverable, or decision that makes it viable. If the evidence cannot substantiate "
    "that basis, omit the candidate. Use the provided source numbers."
)


class StrategyCandidate(BaseModel):
    kind: Literal["driver", "goal", "initiative", "question", "capability"]
    title: str = Field(min_length=4, max_length=160)
    rationale: str = Field(min_length=4, max_length=600)
    sources: list[int] = Field(min_length=1, max_length=5)
    decision_basis: str | None = Field(default=None, max_length=350)


class ProposalExtraction(BaseModel):
    proposals: list[StrategyCandidate] = Field(max_length=3)


def extract_proposals(question, evidence, model, *, findings=None):
    if findings is not None:
        cited = {number for finding in findings for number in finding["sources"]}
        evidence = {number: source for number, source in evidence.items() if number in cited}
    if not evidence:
        return []
    schema = ProposalExtraction.model_json_schema()
    candidate = schema["$defs"]["StrategyCandidate"]
    candidate["properties"]["sources"]["items"]["enum"] = list(evidence)
    candidate["properties"]["kind"]["enum"] = ["driver", "goal", "initiative", "capability"]
    candidate["properties"]["decision_basis"] = {"type": "string", "minLength": 15, "maxLength": 350}
    candidate["required"].append("decision_basis")
    try:
        _, result = research_ai.generate(
            ProposalExtraction,
            "Review the answer and its cited evidence for a concrete development, target, or action "
            "worth tracking in the strategy graph. Use one sentence of rationale per candidate. "
            "Return an empty list when the evidence supports none." + PROPOSAL_GUIDANCE,
            {"question": question, "verified_findings": findings or [], "evidence": [
                {"number": number, "title": source["title"], "excerpt": source["excerpt"][:500]}
                for number, source in evidence.items()
            ]},
            model, schema, timeout=105, max_tokens=620,
        )
    except HTTPException:
        return []
    return grounded_proposals(result.proposals, evidence)


def grounded_proposals(candidates, available, *, limit=2):
    accepted = []
    for candidate in candidates:
        basis = (candidate.decision_basis or "").strip()
        if candidate.kind == "question" or len(basis) < 15 or not title_key(candidate.title) or not set(candidate.sources).issubset(available):
            continue
        if any(equivalent_title(candidate.title, item["title"]) for item in accepted):
            continue
        if candidate.kind == "goal" and not re.search(r"\d|milestone|baseline|metric|measur", basis, re.IGNORECASE):
            continue
        accepted.append(candidate.model_dump())
    return accepted[:limit]


def title_key(title):
    return " ".join(re.findall(r"\w+", title.casefold()))


def equivalent_title(left, right):
    if title_key(left) == title_key(right):
        return True
    ignored = {"a", "an", "the", "and", "of", "to", "for", "in"}
    left_words, right_words = (set(title_key(title).split()) - ignored for title in (left, right))
    return min(len(left_words), len(right_words)) >= 3 and len(left_words & right_words) / len(left_words | right_words) >= 0.85


def ensure_graph(db):
    _collection(db, PROPOSALS)
    if not db.has_graph(GRAPH):
        try:
            db.create_graph(GRAPH, edge_definitions=[{
                "edge_collection": LINKS, "from_vertex_collections": ["research_workspaces"],
                "to_vertex_collections": [PROPOSALS],
            }])
        except GraphCreateError:
            if not db.has_graph(GRAPH):
                raise
