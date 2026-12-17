"""Assess publication search results and synthesize readable evidence."""
import re
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.services import research_ai, research_models, source_reader, study_materials
from app.services.strategy_proposals import PROPOSAL_GUIDANCE, StrategyCandidate, extract_proposals, grounded_proposals

TRUST_BASIS = (
    "Reporting estimate based on DOI, publisher, date, publication type, and readable evidence. "
    "It does not verify methodology, peer review, or the accuracy of claims."
)


class Finding(BaseModel):
    text: str = Field(min_length=1, max_length=1800)
    heading: str | None = Field(default=None, max_length=120)
    sources: list[int] = Field(min_length=1, max_length=5)


class ResearchQuestion(BaseModel):
    text: str = Field(min_length=8, max_length=260)
    sources: list[int] = Field(min_length=1, max_length=4)


class AnalyticalSection(BaseModel):
    text: str = Field(min_length=160, max_length=1500)
    sources: list[int] = Field(min_length=1, max_length=5)


class NamedRisk(BaseModel):
    name: str = Field(min_length=4, max_length=100)
    consequence: str = Field(min_length=30, max_length=450)
    sources: list[int] = Field(min_length=1, max_length=4)


OUTCOME_LANGUAGE = re.compile(
    r"\b(?:affect\w*|caus\w*|chang\w*|constraint\w*|defect\w*|decreas\w*|delay\w*|"
    r"depend\w*|disrupt\w*|error\w*|fail\w*|impact\w*|improv\w*|increas\w*|"
    r"influenc\w*|limit\w*|loss\w*|prevent\w*|rais\w*|reduc\w*|risk\w*|ruptur\w*|"
    r"stabil\w*|variat\w*|wear)\b", re.IGNORECASE,
)


class EvidenceRisk(BaseModel):
    name: str = Field(min_length=4, max_length=100)
    production_effect: str = Field(min_length=35, max_length=400)
    passage: int
    impact: int | None = Field(default=None, ge=1, le=5)


UNSUPPORTED_QUANTIFICATION = re.compile(
    r"\d|[%≤≥<>]|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|"
    r"million|billion|half|quarter|double|triple|percent|threshold|cutoff|limit value)\b",
    re.IGNORECASE,
)


class RiskBrief(BaseModel):
    risks: list[EvidenceRisk] = Field(max_length=6)


def _verified_risks(query, evidence, model):
    passages = {}
    sources = []
    for item in evidence:
        excerpts = []
        for text in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n{2,}", item["excerpt"]):
            text = text.strip()
            if len(text) < 30 or not OUTCOME_LANGUAGE.search(text):
                continue
            passage = len(passages) + 1
            passages[passage] = (item["number"], text)
            excerpts.append({"id": passage, "text": text})
        if excerpts:
            sources.append({"title": item["title"], "passages": excerpts})
    if not passages:
        return []
    schema = RiskBrief.model_json_schema()
    schema["$defs"]["EvidenceRisk"]["properties"]["passage"]["enum"] = list(passages)
    _, brief = research_ai.generate(
        RiskBrief,
        "Name up to five distinct operational risks supported by the evidence. Use a short qualitative risk "
        "name that repeats the relevant equipment or process terms from the selected passage. "
        "Select a passage that reports the physical effect, operating condition, or measured error underlying "
        "the risk. A passage that only names a model, algorithm, or procedure is insufficient. In "
        "production_effect, write a complete conditional sentence that explains the possible production effect. "
        "Do not use numbers, quantities, cutoffs, or thresholds in the name or production effect. The "
        "selected passage will be quoted verbatim as the factual basis. "
        "Use a different source for each risk and cover multiple process stages. Omit speculative model "
        "failures without a concrete effect on throughput, quality, or production safety. "
        "Rate impact from 1 (minor) to 5 (major disruption).",
        {"query": query, "sources": sources}, model, schema, timeout=220, max_tokens=1000,
    )
    findings = []
    seen = set()
    cited = set()
    for risk in brief.risks:
        key = risk.name.strip().casefold()
        if (key in seen or risk.passage not in passages
                or not all(map(research_ai.is_complete_analysis, (risk.name, risk.production_effect)))
                or UNSUPPORTED_QUANTIFICATION.search(risk.name)):
            continue
        source_number, quote = passages[risk.passage]
        if source_number in cited:
            continue
        risk_terms = set(re.findall(r"\b[a-z]{4,}\b", key))
        passage_terms = set(re.findall(r"\b[a-z]{4,}\b", quote.casefold()))
        # Require the label to identify equipment or a process actually mentioned by its citation.
        if not risk_terms.intersection(passage_terms):
            continue
        cited.add(source_number)
        seen.add(key)
        finding = {
            "heading": f"Risk · {risk.name}", "text": quote,
            "sources": [source_number], "supporting_quote": quote,
        }
        if not UNSUPPORTED_QUANTIFICATION.search(risk.production_effect):
            finding["inferred_effect"] = risk.production_effect.strip()
        findings.append(finding)
        if risk.impact is not None:
            findings[-1]["impact"] = risk.impact
    return findings


class FollowUpClaim(BaseModel):
    text: str = Field(min_length=30, max_length=520)
    passage: int
    inference: bool


class FollowUpAnswer(BaseModel):
    claims: list[FollowUpClaim] = Field(max_length=4)
    proposals: list[StrategyCandidate] = Field(default_factory=list, max_length=3)
    questions: list[ResearchQuestion] = Field(default_factory=list, max_length=3)


class FollowUpAudit(BaseModel):
    supported: list[int] = Field(max_length=4)
    proposals: list[StrategyCandidate] = Field(default_factory=list, max_length=3)
    questions: list[ResearchQuestion] = Field(default_factory=list, max_length=3)


def _focus_terms(text):
    stop_words = {"what", "which", "these", "those", "risk", "affect", "evidence", "support", "reliability", "about"}
    words = re.findall(r"[a-z]{4,}", text.casefold())
    return {word[:4] for word in words if word.rstrip("s") not in stop_words}


def _dated_metric_fallback(query, sources):
    """Return an explicitly historical, verbatim measurement when the comparison is unresolved."""
    target = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
    if not target or not re.search(r"\b(?:rate|percent|average)\b", query, re.IGNORECASE):
        return []
    focus = _focus_terms(query)
    candidates = []
    for source in sources:
        for raw in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n{2,}", source.get("excerpt", "")):
            quote = " ".join(raw.split())
            years = set(re.findall(r"\b(?:19|20)\d{2}\b", quote))
            if (not years or target & years or not re.search(r"\d+(?:\.\d+)?\s*%", quote)
                    or not re.search(r"\brate\b", quote, re.IGNORECASE)):
                continue
            score = len(focus & _focus_terms(quote)) * 2 + len(focus & _focus_terms(source["title"]))
            if score >= 5:
                candidates.append((score, source["number"], quote))
    if not candidates:
        return []
    _, number, quote = max(candidates)
    return [{"heading": "Historical evidence", "text": quote, "sources": [number], "supporting_quote": quote}]


def _study_excerpt_fallback(query, sources):
    """Return traceable primary evidence when a synthesis could not be audited."""
    focus = _focus_terms(query)
    findings = []
    primary = [item for item in sources if item.get("evidence_level") in {"supplement", "full text"}]
    def relevance(item):
        return len(focus & _focus_terms(item["title"] + " " + item.get("excerpt", "")))

    supplements = sorted((item for item in primary if item["evidence_level"] == "supplement"),
                         key=relevance, reverse=True)
    if supplements:
        lead = supplements[0].get("doi")
        ranked = [item for item in supplements if item.get("doi") == lead][:2]
        ranked += sorted((item for item in primary if item["evidence_level"] == "full text"
                          and item.get("doi") == lead), key=relevance, reverse=True)[:1]
    else:
        ranked = sorted(primary, key=relevance, reverse=True)
    for source in ranked[:3]:
        excerpt = source.get("excerpt", "")
        if not excerpt:
            continue
        quote = excerpt[:1200].rsplit("\n", 1)[0] if len(excerpt) > 1200 and "\n" in excerpt[:1200] else excerpt[:1200]
        findings.append({"heading": "Retrieved study evidence", "text": quote, "sources": [source["number"]],
                         "supporting_quote": quote})
    return findings


class StudyClaim(BaseModel):
    source: int
    text: str = Field(min_length=15, max_length=220)


class StudyAnswer(BaseModel):
    claims: list[StudyClaim] = Field(max_length=3)


def _study_answer(query, sources, model):
    """Synthesize a compact set of primary passages with verifiable citations."""
    focus = _focus_terms(query)
    relevant = sorted(
        (item for item in sources if item.get("evidence_level") == "supplement"),
        key=lambda item: len(focus & _focus_terms(item["title"])),
        reverse=True,
    )
    lead = relevant[0]
    full_text = next((item for item in sources if item.get("evidence_level") == "full text"
                      and item.get("doi") == lead.get("doi")), None)
    candidates = ([full_text] if full_text else []) + [
        item for item in relevant if item.get("doi") == lead.get("doi")
    ][:3]
    passages = {}
    for item in candidates:
        excerpt = item["excerpt"]
        if item.get("evidence_level") == "supplement":
            excerpt = "\n".join(excerpt.splitlines()[:9])[:1100]
        else:
            paragraphs = excerpt.split("\n\n")
            excerpt = "\n\n".join(part[:475] for part in paragraphs[:3])[:1250]
        if excerpt:
            passages[item["number"]] = {"locator": item["locator"], "evidence": excerpt}

    comparison = bool(re.search(r"\b(?:compar\w*|versus|benchmark)\b", query, re.I)
                      and re.search(r"\b(?:19|20)\d{2}\b", query))
    workbook_ids = [item["number"] for item in candidates if item.get("evidence_level") == "supplement"]
    minimum = min(2, len(workbook_ids)) if comparison else 1
    coverage = (
        f"Compare both requested groups in each applicable workbook, including BOTH numeric values in "
        f"every comparison. Return one claim per workbook ({workbook_ids}), and cover at least {minimum}."
        if comparison else
        "Address each question in the request. Cite the article for its conclusions and a workbook "
        "when answering what the supplemental data show."
    )
    schema = {
        "type": "object", "required": ["claims"], "additionalProperties": False,
        "properties": {"claims": {"type": "array", "minItems": minimum, "maxItems": 3, "items": {
            "type": "object", "required": ["source", "text"], "additionalProperties": False,
            "properties": {"source": {"enum": list(passages)}, "text": {"type": "string", "maxLength": 220}},
        }}},
    }
    _, answer = research_ai.generate(
        StudyAnswer,
        "Follow the JSON schema. Replace the text of each claim with the actual answer grounded in evidence. "
        "Write one short sentence per claim. Source is a supplied passage ID. "
        "Use the article to identify measures and groups. Match year, units and scenario. "
        "For dated comparisons give both values together for each supported scenario. "
        "Distinguish modeled results from observations. Omit any claim the evidence cannot support. " + coverage,
        {"question": query, "passages": passages}, model, schema, timeout=130, max_tokens=300,
        context_tokens=3072,
    )
    findings = []
    for claim in answer.claims:
        if (claim.source not in passages or not research_ai.is_complete_analysis(claim.text)
                or re.fullmatch(r"(?:one |a )?(?:supported|cited|grounded) (?:statement|claim|answer)[.!]?", claim.text.strip(), re.I)):
            continue
        quote = passages[claim.source]["evidence"]
        numbers = re.findall(r"\d+(?:\.\d+)?", claim.text)
        if comparison and len(set(numbers) - set(re.findall(r"\b(?:19|20)\d{2}\b", query))) < 2:
            continue
        if all(number in re.findall(r"\d+(?:\.\d+)?", quote) for number in numbers):
            findings.append({"text": claim.text.strip(), "sources": [claim.source], "supporting_quote": quote,
                             "conversational": True})
    if comparison and len({claim["sources"][0] for claim in findings}) < minimum:
        return []
    return findings


def _follow_up_answer(query, previous, sources, model, progress):
    focus = _focus_terms(query)
    shortlist = []
    for item in sources:
        excerpt = item.get("excerpt", "")
        if not excerpt:
            continue
        title_score = len(focus & _focus_terms(item["title"]))
        overlap = title_score * 2 + len(focus & _focus_terms(excerpt))
        if item.get("evidence_level") == "supplement":
            overlap += 4
        shortlist.append((overlap, item))
    strongest = max((score for score, _ in shortlist), default=0)
    passages = {}
    context = []
    with_supplements = any(item.get("evidence_level") == "supplement" for _, item in shortlist)
    if with_supplements:
        ranked = sorted(shortlist, key=lambda row: (row[1].get("evidence_level") in {"full text", "supplement"}, row[0]), reverse=True)
    else:
        ranked = sorted(shortlist, key=lambda row: row[0], reverse=True)
    for score, item in ranked[:(4 if with_supplements else 6)]:
        if strongest and not score:
            continue
        excerpts = re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n{2,}", (item["excerpt"][:2300] if item.get("evidence_level") == "supplement" else item["excerpt"][:1800]))
        for excerpt in excerpts:
            quote = excerpt.strip()
            if len(quote) < 45:
                continue
            number = len(passages) + 1
            passages[number] = (item["number"], quote)
            context.append({"passage": number, "source": item["number"], "title": item["title"], "text": quote})
    if not passages:
        return [], [], []
    schema = FollowUpAnswer.model_json_schema()
    schema["$defs"]["FollowUpClaim"]["properties"]["passage"]["enum"] = list(passages)
    strategy_guidance = "" if with_supplements else PROPOSAL_GUIDANCE.replace("at most two", "at most three")
    _, answer = research_ai.generate(
        FollowUpAnswer,
        "Continue the conversation. Start by answering the exact new question, then explain why in two or "
        "three short, conversational paragraphs. Use only passages about the process the new question asks "
        "about. The previous answer is context only. For workbook rows, use the article's methods and appendix "
        "to distinguish metric labels, scenario, group and units before quoting a value. Cite the workbook passage "
        "for exact year-level numbers. A percent rendering in a workbook excerpt is valid only if the original "
        "measure is a fraction. Each paragraph should make one claim in your own words "
        "and select a passage that supports it. Report a number only when the passage supports its value, "
        "year, unit, scope and denominator. If a requested comparison or period is missing, explicitly "
        "identify the gap and include clearly dated useful evidence when available. Mark inference true for consequences or suggestions the passage does not directly "
        "establish, and phrase them conditionally. For questions, suggest up to two genuinely new questions "
        "about a decision-changing uncertainty. Use source IDs, not passage IDs, for proposals and questions."
        + strategy_guidance,
        {"question": query, "previous_turn": previous, "passages": context},
        model, schema, timeout=135 if with_supplements else 190, max_tokens=650 if with_supplements else 1100,
    )
    claims = []
    for claim in answer.claims:
        if claim.passage not in passages or not research_ai.is_complete_analysis(claim.text):
            continue
        source, quote = passages[claim.passage]
        quantities = set(re.findall(r"\d+(?:\.\d+)?", claim.text))
        if not quantities.issubset(re.findall(r"\d+(?:\.\d+)?", quote)):
            continue
        if claim.inference and UNSUPPORTED_QUANTIFICATION.search(claim.text):
            continue
        claims.append({"text": claim.text.strip(), "sources": [source], "supporting_quote": quote,
                       "conversational": True, "inference": claim.inference})
    if not claims:
        return [], [], []
    progress("Checking the follow-up claims against their citations")
    _, audit = research_ai.generate(
        FollowUpAudit,
        "Return IDs for claims that answer the question and whose facts are supported by the quote. "
        "Accept reasonable conditional inferences and partial answers with explicit gaps. For numbers, verify year, units, geography and denominator. Reject tangents and unsupported outcomes. Then propose "
        "a concrete next action when the supported evidence identifies a practical intervention. A pilot, "
        "inspection, or baseline measurement is valid if you specify what it would deliver and its first "
        "step. Suggest a goal only with a measurable outcome and a baseline or milestone. "
        "Use qualitative descriptions and never invent thresholds. "
        "Suggest up to two questions whose answers would guide an actual decision. For proposals and "
        "questions, use the numeric IDs in sources, not claim IDs."
        + strategy_guidance,
        {"question": query, "claims": [claim | {"id": i} for i, claim in enumerate(claims, 1)],
         "study_context": [{"title": item["title"], "text": item["excerpt"][:1100]} for item in sources
                           if item.get("evidence_level") == "full text"][:2] if with_supplements else []},
        model, timeout=105, max_tokens=620,
    )
    findings = [claim for i, claim in enumerate(claims, 1) if i in audit.supported]
    cited = {number for claim in findings for number in claim["sources"]}
    proposals = grounded_proposals(
        [item for item in [*audit.proposals, *answer.proposals]
         if item.kind in {"driver", "goal", "initiative"}
         and not re.search(r"\d|[%≤≥<>]", f"{item.title} {item.rationale} {item.decision_basis}")],
        cited, limit=3,
    )
    questions = []
    for item in [*audit.questions, *answer.questions]:
        question = item.text.strip()
        if (set(item.sources).issubset(cited) and question.endswith("?")
                and not UNSUPPORTED_QUANTIFICATION.search(question) and _focus_terms(question) != focus
                and all(_focus_terms(question) != _focus_terms(entry["text"]) for entry in questions)):
            questions.append(item.model_dump())
    questions = questions[:2]
    return findings, proposals, questions


class DeepSynthesis(BaseModel):
    conclusion: AnalyticalSection
    mechanism: AnalyticalSection
    tradeoffs: AnalyticalSection
    implications: AnalyticalSection
    risks: list[NamedRisk] = Field(default_factory=list, max_length=3)
    questions: list[ResearchQuestion] = Field(default_factory=list, max_length=3)


class AnalysisCorrection(BaseModel):
    section: int = Field(ge=1, le=4)
    text: str = Field(min_length=160, max_length=1500)
    sources: list[int] = Field(min_length=1, max_length=5)


class AnalysisAudit(BaseModel):
    corrections: list[AnalysisCorrection] = Field(default_factory=list, max_length=4)


class Rating(BaseModel):
    source: int
    relevance: int = Field(ge=1, le=5)
    impact: int | None = Field(ge=1, le=5)


class Assessment(BaseModel):
    findings: list[Finding] = Field(max_length=4)
    ratings: list[Rating] = Field(max_length=8)
    next_questions: list[str] = Field(default_factory=list, max_length=3)
    proposals: list[StrategyCandidate] = Field(default_factory=list, max_length=3)


def _read_publication(candidate: dict) -> str:
    try:
        focus = candidate.get("capture_focus")
        text = (source_reader.read_source(candidate["url"], focus=focus)
                if focus else source_reader.read_source(candidate["url"]))
        boilerplate = (
            "a required part of this site couldn’t load", "a required part of this site couldn't load",
            "enable javascript", "verify you are human", "checking your browser", "access denied",
        )
        if len(text) < 160 or any(phrase in text[:1000].casefold() for phrase in boilerplate):
            return ""
        return text
    except source_reader.SourceReadError:
        return ""


def _trust_score(candidate: dict) -> int:
    # A DOI identifies the registered object. Additional metadata and inspectable evidence increase
    # the transparency of the source, with room left for independent verification.
    return (
        1
        + bool(candidate.get("publisher") and candidate.get("year"))
        + bool(candidate.get("publication_type") in {"journal-article", "proceedings-article", "book-chapter"})
        + bool(candidate.get("excerpt"))
    )


def hydrate_publications(sources):
    # Limit concurrent publisher fetches. Crossref abstracts, when available, are already evidence.
    missing = [item for item in sources if not item.get("excerpt") and not item.get("read_attempted")][:8]
    if missing:
        with ThreadPoolExecutor(max_workers=len(missing)) as pool:
            for item, excerpt in zip(missing, pool.map(_read_publication, missing)):
                item["read_attempted"] = True
                if excerpt:
                    item.update(excerpt=excerpt, locator=item.get("capture_focus") or "Publisher page excerpt")


def analyze(db, query: str, publications: list[dict], requested: str, *, proposal_fallback=False, progress=lambda _: None, previous=None) -> dict:
    sources = [dict(item) for item in publications]
    if not sources:
        return {"results": [], "synthesis": [], "model": None, "analysis_error": None}
    hydrate_publications(sources)

    context = []
    keywords = set(re.findall(r"\b\w{3,}\b", query.casefold())) - {"and", "for", "the", "with", "from"}
    for index, item in enumerate(sources, start=1):
        words = set(re.findall(r"\b\w{3,}\b", (item["title"] + " " + item.get("excerpt", "")).casefold()))
        lexical_score = 1 + round(4 * len(words & keywords) / len(keywords)) if keywords else None
        item.update(number=index, scores={
            "relevance": lexical_score, "impact": None, "trustworthiness": _trust_score(item),
        }, trust_basis=TRUST_BASIS, relevance_basis="Search-term overlap in available title and excerpt.")
        context.append({
            "number": index, "title": item["title"],
            "publisher": item.get("publisher"), "year": item.get("year"),
            "excerpt": item.get("excerpt", "")[:750],
        })
    readable = {item["number"] for item in context if item["excerpt"]}
    if not readable:
        return {"results": sources, "synthesis": [], "model": None,
                "analysis_error": f"Found {len(sources)} sources, but none supplied readable evidence. The results contain publication metadata only."}
    proposal_evidence = {item["number"]: item for item in context if item["excerpt"]}
    model = selected = None
    findings = []
    error = None
    proposals = []
    next_questions = []
    context_questions = []
    try:
        selected = research_models.resolve_model(db, None if requested == "default" else requested)
        if previous is not None:
            historical = _dated_metric_fallback(query, sources)
            target_years = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
            target_measurement = any(
                target_years.intersection(re.findall(r"\b(?:19|20)\d{2}\b", sentence))
                and re.search(r"\d+(?:\.\d+)?\s*%", sentence)
                and (re.search(r"\brate\b", sentence, re.IGNORECASE) or item.get("evidence_level") == "supplement")
                for item in sources
                for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", item.get("excerpt", ""))
            )
            if historical and not target_measurement:
                return {"results": sources, "synthesis": historical, "model": None, "analysis_error": None,
                        "proposals": [], "context_questions": []}
            progress("Answering the follow-up from relevant passages")
            computed = False
            try:
                if any(item.get("evidence_level") == "supplement" for item in sources):
                    findings = study_materials.timed_table_comparison(query, sources)
                    computed = bool(findings)
                    if not computed:
                        findings = _study_answer(query, sources, selected)
                else:
                    findings, proposals, context_questions = _follow_up_answer(query, previous, sources, selected, progress)
            except HTTPException:
                findings, proposals, context_questions = [], [], []
            if proposal_fallback and findings and not proposals:
                progress("Checking for viable strategy proposals")
                proposals = extract_proposals(query, proposal_evidence, selected, findings=findings)
            synthesis_error = None
            if not findings:
                findings = _study_excerpt_fallback(query, sources) or _dated_metric_fallback(query, sources)
                synthesis_error = "Sextant could not verify a synthesized answer from the retrieved evidence."
            return {
                "results": sources, "synthesis": findings, "model": None if computed else selected,
                "analysis_error": synthesis_error,
                "proposals": proposals, "context_questions": context_questions,
            }
        if proposal_fallback and re.search(r"\brisks?\b", query, re.IGNORECASE):
            progress("Verifying named risks against source passages")
            evidence = [
                {"number": item["number"], "title": item["title"], "excerpt": item["excerpt"][:1800]}
                for item in sources if item["excerpt"]
            ]
            try:
                risks = _verified_risks(query, evidence, selected)
            except HTTPException:
                risks = []
            for risk in risks:
                impact = risk.pop("impact", None)
                scores = sources[risk["sources"][0] - 1]["scores"]
                if impact is not None:
                    scores["impact"] = max(impact, scores["impact"] or 0)
            if risks:
                progress("Checking for viable strategy proposals")
                proposals = extract_proposals(query, proposal_evidence, selected, findings=risks)
            return {
                "results": sources, "synthesis": risks, "model": selected,
                "analysis_error": None if risks else "Sextant could not verify a specific risk against the available source passages.",
                "proposals": proposals, "next_questions": [], "context_questions": [],
            }
        schema = Assessment.model_json_schema()
        schema["$defs"]["Rating"]["properties"]["source"]["enum"] = list(range(1, len(sources) + 1))
        if readable:
            schema["$defs"]["Finding"]["properties"]["sources"]["items"]["enum"] = sorted(readable)
        else:
            schema["properties"]["findings"]["maxItems"] = 0
        model, result = research_ai.generate(
            Assessment,
            "Analyze the publication search for the user's query. Rate each source's relevance to the query "
            "from 1 (peripheral) to 5 (direct). Rate the potential impact of its evidence from 1 (limited) "
            "to 5 (material implications), or null if it has no readable excerpt. "
            "Start with a direct answer to the user's question. Write up to four short findings organized by "
            "the parts of the question or by the drivers that matter most. Explain mechanisms: how, why, under what conditions, and with what consequences. Distinguish observed effects from interpretations. Compare evidence quality and identify a tradeoff or alternative explanation where warranted. Combine evidence from multiple sources "
            "when supported; avoid summarizing articles one at a time. Explain implications, disagreements and "
            "uncertainty. Cite source numbers; never infer findings from titles. Distinguish observations "
            "from forecasts and historical context. In next_questions, include only questions whose answers would materially change the conclusion." + PROPOSAL_GUIDANCE,
            {"query": query, "publications": context}, selected, schema,
        )
        for rating in result.ratings:
            if 1 <= rating.source <= len(sources):
                item = sources[rating.source - 1]
                item["relevance_basis"] = "AI estimate of how directly the source addresses the query."
                item["scores"].update(
                    relevance=rating.relevance,
                    impact=rating.impact if rating.source in readable else None,
                )
        findings = [
            finding.model_dump(exclude_none=True) for finding in result.findings
            if set(finding.sources).issubset(readable)
        ]
        next_questions = [question.strip()[:260] for question in result.next_questions if question.strip()]
        proposals = grounded_proposals(result.proposals, readable)
        if readable and not findings:
            error = "Ollama did not produce a synthesis supported by the available excerpts."
    except HTTPException:
        error = "AI analysis was unavailable. The search results and available evidence are still shown."
    if proposal_fallback and readable and selected:
        full_evidence = [
            {"number": index, "title": item["title"], "year": item.get("year"),
             "excerpt": item["excerpt"][:1400]}
            for index, item in enumerate(sources, 1) if item.get("excerpt")
        ]
        progress("Developing the analysis and testing alternative explanations")
        try:
            deep_model, deep = research_ai.generate(
                DeepSynthesis,
                "Write an analytical brief that answers the original question. Each section needs at least "
                "two substantive sentences with concrete details from the evidence. In conclusion, give the "
                "direct answer and its most important qualification. In mechanism, explain how the evidence "
                "supports a causal explanation or why causation is uncertain. In tradeoffs, compare sources "
                "and weigh competing explanations, costs, or benefits. In implications, explain what "
                "decision the evidence supports, and what information would change it. If you mention risks, "
                "benefits or limitations, name each specific item, explain its mechanism or consequence, and "
                "cite supporting sources. If no specific risks are established by the evidence, say so plainly. "
                "Put up to three concrete risks in risks, with a name and an explanation of the consequence "
                "for each. Leave risks empty if the excerpts do not establish any. A citation alone is not "
                "a finding. Never use template text such as [list of risks]. Do not "
                "repeat the same claim across sections. Follow-up questions must ask for missing evidence "
                "that would change the decision. Do not repeat or paraphrase the user's question. "
                "Use only the supplied citation numbers.",
                {"query": query, "sources": full_evidence}, selected, timeout=220, max_tokens=1600,
            )
            sections = (
                ("Conclusion", deep.conclusion), ("What explains the findings", deep.mechanism),
                ("Trade-offs and uncertainty", deep.tradeoffs), ("What the evidence implies", deep.implications),
            )
            supported = [item.model_dump() | {"heading": heading} for heading, item in sections
                         if set(item.sources).issubset(readable)]
            if len(supported) == len(sections):
                model = deep_model
                findings = supported
                error = None
                progress("Checking the analysis against cited evidence")
                try:
                    _, audit = research_ai.generate(
                        AnalysisAudit,
                        "Check each draft section against the original excerpts. Look for reversed findings, "
                        "wrong quantities, misattributed facts, unsupported causal claims, and unfinished "
                        "placeholders such as [list of risks]. Replace placeholders with concrete, cited items "
                        "or state that the excerpts do not establish specifics. For sections "
                        "with errors return a corrected complete section and the correct source numbers. "
                        "Leave correct sections unchanged. Keep reasoning that follows from the evidence.",
                        {"draft": [{**section, "section": index} for index, section in enumerate(findings, 1)],
                         "sources": full_evidence},
                        selected, timeout=110, max_tokens=1000,
                    )
                    for fix in audit.corrections:
                        if set(fix.sources).issubset(readable):
                            findings[fix.section - 1].update(text=fix.text, sources=fix.sources)
                except HTTPException:
                    error = "The extended analysis is shown. Its separate evidence check was unavailable."
                context_questions = [item.model_dump() for item in deep.questions
                                     if set(item.sources).issubset(readable)]
                risks = [
                    {"heading": f"Risk · {risk.name}", "text": risk.consequence, "sources": risk.sources}
                    for risk in deep.risks
                    if set(risk.sources).issubset(readable) and research_ai.is_complete_analysis(risk.name)
                ]
                findings[3:3] = risks
            elif findings:
                error = "The extended analysis did not cite the available evidence. The shorter cited answer is shown."
        except HTTPException:
            if findings:
                error = "The extended analysis was unavailable. The shorter cited answer is shown."
    complete = [item for item in findings if research_ai.is_complete_analysis(item["text"])]
    if len(complete) != len(findings):
        error = "An incomplete finding was omitted because it did not specify its claims."
    findings = complete
    if proposal_fallback:
        cited = {number for finding in findings for number in finding["sources"]}
        proposals = [proposal for proposal in proposals if set(proposal["sources"]).issubset(cited)]
        if findings and not proposals and selected:
            progress("Checking for viable strategy proposals")
            proposals = extract_proposals(query, proposal_evidence, selected, findings=findings)
    if not findings:
        findings = _study_excerpt_fallback(query, sources)
        if findings:
            error = "Sextant could not verify a synthesized answer. The retrieved study passages are shown below."
    return {"results": sources, "synthesis": findings, "model": model, "analysis_error": error, "proposals": proposals, "next_questions": next_questions, "context_questions": context_questions}
