"""Discover public full texts and linked study data, preserving source locators."""
from concurrent.futures import ThreadPoolExecutor
import csv
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import PurePosixPath
import re
from urllib.parse import urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError

from app.services.source_reader import SourceReadError, capture_source

XML_LINK = "{http://www.w3.org/1999/xlink}href"
SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
ERRORS = (SourceReadError, BadZipFile, DefusedXmlException, ParseError, OSError, ValueError, KeyError, IndexError)
CLOCK_TIME = re.compile(r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])")
STOP_WORDS = {"what", "that", "does", "compared", "compare", "with", "from", "this", "their", "were", "have"}


class StudyLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.full = []
        self.supplements = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        url = attrs.get("href", "")
        if tag == "meta" and attrs.get("name", "").lower() == "citation_pdf_url":
            self.full.append(attrs.get("content", ""))
        if tag in {"a", "link"} and url and (
            "supplement" in url.casefold() or re.search(r"/s\d+(?:$|\?)", url)
        ):
            self.supplements.append(url)


def _publisher_xml(study):
    """MDPI exposes JATS on its asset host using the bibliographic identifiers."""
    doi = (study.get("doi") or "").lower()
    fields = [study.get(key) or "" for key in ("volume", "issue", "article_number")]
    if not doi.startswith("10.3390/") or any(not re.fullmatch(r"[0-9]{1,6}", field) for field in fields):
        return None
    volume, issue, article = fields
    match = re.fullmatch(
        rf"10\.3390/([a-z][a-z0-9-]*?){volume}{int(issue):02d}0*{int(article)}", doi,
    )
    if match:
        journal = match[1]
        stem = f"{journal}-{int(volume):02d}-{int(article):05d}"
        return f"https://mdpi-res.com/{journal}/{stem}/article_deploy/{stem}.xml"
    return None


def _web_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def _terms(text):
    return {word for word in re.findall(r"\w{4,}", text.casefold()) if word not in STOP_WORDS}


def _rank_passages(passages, question):
    focus = _terms(question)
    def rank(passage):
        locator = passage["locator"]
        text = passage["text"]
        topical = len(focus & _terms(text)) + 2 * len(focus & _terms(locator))
        return topical + (2 if re.search(r"results|discussion|conclusion|method|appendix|table", locator, re.I) else 0)
    ranked = sorted(passages, key=rank, reverse=True)
    return "\n\n".join(
        f"{row['locator']}\n{row['text'][:1200]}" for row in ranked[:5]
    )[:5200]


def _xml_material(content, doi):
    root = fromstring(content)
    article_dois = [node.text.strip().casefold() for node in root.iter("article-id")
                    if node.get("pub-id-type") == "doi" and node.text]
    if doi and (not article_dois or doi.casefold() not in article_dois):
        raise ValueError("Full-text metadata did not match the requested study")
    passages = []
    for section in [*root.iter("sec"), *root.iter("app"), *root.iter("table-wrap")]:
        locator = section.findtext("title") or section.findtext("label") or "Article body"
        text = " ".join(" ".join(node.itertext()).strip() for node in section
                        if node.tag in {"p", "caption", "disp-formula", "table", "list"})
        if text.strip():
            passages.append({"locator": locator, "text": " ".join(text.split())})
    links = [node.get(XML_LINK) for node in root.iter("supplementary-material")]
    return passages, [link for link in links if link]


def _member(archive, name, limit):
    with archive.open(name) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Supplement entry exceeds extraction bounds")
    return data


def _workbook(data, question):
    with ZipFile(BytesIO(data)) as archive:
        book = fromstring(_member(archive, "xl/workbook.xml", 512_000))
        relations = fromstring(_member(archive, "xl/_rels/workbook.xml.rels", 512_000))
        targets = {item.get("Id"): urljoin("xl/workbook.xml", item.get("Target", "")).lstrip("/")
                   for item in relations if item.get("Type", "").endswith("/worksheet")}
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = ["".join(part.text or "" for part in node.iter(SS + "t"))
                      for node in fromstring(_member(archive, "xl/sharedStrings.xml", 1_000_000))]
        times = {clock.lstrip("0") for clock in CLOCK_TIME.findall(question)}
        years = set(re.findall(r"\b(?:19|20)\d{2}\b", question))
        focus = _terms(question)
        output = []
        for sheet in list(book.iter(SS + "sheet"))[:8]:
            name, path = sheet.get("name", "Sheet"), targets.get(sheet.get(REL))
            if not path or not re.fullmatch(r"xl/worksheets/[^/]+\.xml", path):
                continue
            rows = []
            try:
                xml = fromstring(_member(archive, path, 14_000_000))
            except ERRORS:
                continue
            for row in list(xml.iter(SS + "row"))[:5000]:
                cells = []
                for cell in row.iter(SS + "c"):
                    location = cell.get("r", "")
                    if not re.fullmatch(r"[A-Z]+\d+", location):
                        continue
                    value = cell.findtext(SS + "v")
                    style = cell.get("t")
                    if style == "s" and value is not None:
                        value = shared[int(value)]
                    elif style == "inlineStr":
                        value = "".join(node.text or "" for node in cell.iter(SS + "t"))
                    if value and style != "e":
                        cells.append((location, value.strip()[:140]))
                if cells:
                    rows.append(cells)
            headers = {}
            for row in rows[:40]:
                if sum(bool(re.fullmatch(r"(?:19|20)\d{2}", value)) for _, value in row) >= 2:
                    headers.update({re.match(r"[A-Z]+", cell)[0]: (cell, value)
                                    for cell, value in row if value in years})
            if headers:
                for position, row in enumerate(rows):
                    labels = [(cell, value) for cell, value in row[:5] if re.search(r"[A-Za-z]", value)]
                    if not labels:
                        continue
                    label = " / ".join(value for _, value in labels)
                    for cell, value in row:
                        column = re.match(r"[A-Z]+", cell)[0]
                        if column not in headers or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
                            continue
                        header, year = headers[column]
                        number = float(value)
                        # Provide an explicit conversion only for scale-free fractions; the reader must verify units.
                        rendered = f"{number:.6g}"
                        if 0 < abs(number) < 1:
                            rendered += f" ({number:.1%} if a fraction)"
                        weight = 10 + 3 * len(focus & _terms(label)) + (2 if 0 < abs(number) < 1 else 0)
                        if position < 25 and 0 < abs(number) < 1:
                            weight += 15
                        if re.search(r"\b(?:total|overall|national|average|all)\b", label, re.I):
                            weight += 4
                        output.append((weight, f"{name}!{cell} · {year} ({header}) · {label} = {rendered}"))
            else:
                for i, row in enumerate(rows):
                    line = " | ".join(f"{cell}: {value}" for cell, value in row[:12])[:550]
                    row_times = {clock.lstrip("0") for _, value in row[:5] for clock in CLOCK_TIME.findall(value)}
                    if times:
                        weight = 20 if i < 4 else (19 if row_times & times else 0)
                    else:
                        weight = 3 * len(focus & _terms(line)) + (2 if i < 4 else (1 if i < 18 else 0))
                    if weight:
                        output.append((weight, f"{name} · {line}"))
        return "\n".join(line for _, line in sorted(output, key=lambda item: -item[0])[:42])[:5900]


def _asset_rows(url, capture, study, question):
    data = capture.content
    file = PurePosixPath(urlsplit(capture.resolved_url).path).name or "Supplement"
    rows = []

    def add(name, content):
        suffix = PurePosixPath(name).suffix.lower()
        if suffix == ".xlsx":
            excerpt = _workbook(content, question)
        elif suffix in {".csv", ".tsv"}:
            reader = csv.reader(StringIO(content.decode("utf-8-sig")), delimiter="\t" if suffix == ".tsv" else ",")
            excerpt = _rank_passages([
                {"locator": f"Row {index}", "text": " | ".join(row[:20])[:700]}
                for index, row in enumerate(reader, 1) if index <= 5000
            ], question)
        else:
            return
        if excerpt:
            rows.append(study | {"title": f"{study['title'][:125]} · {PurePosixPath(name).name[:105]}",
                                 "url": capture.resolved_url, "locator": PurePosixPath(name).name,
                                 "excerpt": excerpt, "evidence_level": "supplement", "read_attempted": True})

    if file.lower().endswith((".xlsx", ".csv", ".tsv")):
        add(file, data)
    elif data.startswith(b"PK"):
        with ZipFile(BytesIO(data)) as archive:
            supported = [name for name in archive.namelist()
                         if PurePosixPath(name).suffix.lower() in {".xlsx", ".csv", ".tsv"}]
            supported.sort(key=lambda name: -len(_terms(question) & _terms(name)))
            for name in supported[:8]:
                try:
                    add(name, _member(archive, name, 8_000_000))
                except ERRORS:
                    continue
    elif capture.text:
        excerpt = _rank_passages(capture.passages, question) or capture.text[:5200]
        rows.append(study | {"title": f"{study['title'][:180]} · Supplement", "url": capture.resolved_url,
                             "locator": file, "excerpt": excerpt, "evidence_level": "supplement",
                             "read_attempted": True})
    return rows


def _read_study(study, question):
    checked = []
    supplements = list(study.get("related_links") or [])
    source = dict(study, read_attempted=True, evidence_level="abstract" if study.get("excerpt") else "metadata")
    candidates = list(dict.fromkeys(filter(_web_url, [
        _publisher_xml(study), study.get("publisher_url"), *(study.get("full_text_links") or []), study["url"],
    ])))

    def fetch(url, kind):
        log = {"title": f"{study['title']} · {kind}", "url": url, "readable": False}
        checked.append(log)
        try:
            return capture_source(url, archive=True, research_asset=True), log
        except ERRORS:
            return None, log

    for url in candidates[:4]:
        capture, log = fetch(url, "Full text")
        if not capture:
            continue
        try:
            if capture.content_type in {"text/xml", "application/xml"}:
                passages, links = _xml_material(capture.content, study.get("doi"))
                supplements.extend(urljoin(capture.resolved_url, link) for link in links)
                excerpt = _rank_passages(passages, question)
            else:
                parser = StudyLinks()
                if capture.content_type in {"text/html", "application/xhtml+xml"}:
                    parser.feed(capture.content.decode("utf-8", errors="replace"))
                    supplements.extend(urljoin(capture.resolved_url, link) for link in parser.supplements)
                    for pdf in parser.full[:1]:
                        pdf_url = urljoin(capture.resolved_url, pdf)
                        if not _web_url(pdf_url):
                            continue
                        full, pdf_log = fetch(pdf_url, "Publisher PDF")
                        if full and full.content_type == "application/pdf":
                            capture, log = full, pdf_log
                excerpt = _rank_passages(capture.passages, question) or capture.text[:5200]
                if capture.content_type != "application/pdf" and (
                    len(capture.text) < 4500 or not re.search(r"\b(?:results|discussion|methods|conclusions)\b", capture.text, re.I)
                ):
                    excerpt = ""
            if excerpt:
                log["readable"] = True
                source.update(excerpt=excerpt, locator="Full text · section or page labels in evidence",
                              evidence_level="full text", full_text_url=capture.resolved_url)
                break
        except ERRORS:
            continue
    materials = []
    asset_question = question
    if not CLOCK_TIME.search(question):
        selected_times = re.findall(
            r"\b(?:selected|reference|representative)\b[^.!?\n]{0,70}?(\b(?:[01]?\d|2[0-3]):[0-5]\d\b)",
            source.get("excerpt", ""), re.IGNORECASE,
        )
        if selected_times:
            asset_question += "\n" + " ".join(dict.fromkeys(selected_times[:2]))
    for url in list(dict.fromkeys(filter(_web_url, supplements)))[:4]:
        capture, log = fetch(url, "Linked supplement")
        if capture:
            try:
                rows = _asset_rows(url, capture, study, asset_question)
                log["readable"] = bool(rows)
                materials.extend(rows)
            except ERRORS:
                continue
    return materials[:4], source, checked


def expand(question, publications):
    terms = _terms(question)
    ordered = sorted(publications, key=lambda item: -(
        3 * len(terms & _terms(item["title"])) + len(terms & _terms(item.get("excerpt", "")))
    ))
    picked = ordered[:5]
    if not picked:
        return [], []
    with ThreadPoolExecutor(max_workers=len(picked)) as pool:
        outcomes = list(pool.map(lambda item: _read_study(item, question), picked))
    evidence = [item for materials, source, _ in outcomes for item in [*materials, source]]
    evidence.extend(ordered[len(picked):])
    return evidence[:12], [check for _, _, checks in outcomes for check in checks]


def timed_table_comparison(question, sources):
    """Compare like-for-like table columns at a time identified by the prompt or paper."""
    if not re.search(r"\b(?:minimum|lowest|smallest|coolest|coldest)\b", question, re.I):
        return []
    question_terms = _terms(question)
    results = []
    for source in sources:
        if source.get("evidence_level") != "supplement":
            continue
        article = next((item for item in sources if item.get("evidence_level") == "full text"
                        and item.get("doi") == source.get("doi")), None)
        if not article:
            continue
        times = CLOCK_TIME.findall(question)
        if not times:
            events = re.findall(
                r"\b(?:selected|reference|representative)\b([^.!?\n]{0,70}?)(\b(?:[01]?\d|2[0-3]):[0-5]\d\b)",
                article["excerpt"], re.I,
            )
            ranked = sorted(events, key=lambda event: len(question_terms & _terms(event[0])), reverse=True)
            if not ranked or not question_terms.intersection(_terms(ranked[0][0])):
                continue
            times = [ranked[0][1]]
        if len(set(times)) != 1:
            continue
        target = times[0].lstrip("0")
        cells = re.compile(r"(?:^| · |\|\s*)([A-Z]+)\d+: ([^|]+)")
        table = [(line, {column: value.strip() for column, value in cells.findall(line)})
                 for line in source["excerpt"].splitlines()]
        header = next(((line, values) for line, values in table
                       if len([value for value in values.values() if _terms(value) & question_terms]) >= 2
                       and any(value.casefold() in {"hour", "time"} for value in values.values())), None)
        if not header:
            continue
        condition_terms = [_terms(value) & question_terms for value in header[1].values()
                           if value.casefold() not in {"hour", "time"} and _terms(value) & question_terms]
        common = set.intersection(*condition_terms) if condition_terms else set()
        if not common:
            continue
        columns = {column for column, value in header[1].items() if common & _terms(value)}
        labels = next(((line, values) for line, values in table if line != header[0]
                       and columns.issubset(values) and not any(re.search(r"\d", values[c]) for c in columns)), None)
        row = next(((line, values) for line, values in table
                    if any(CLOCK_TIME.fullmatch(value) and value.lstrip("0") == target for value in values.values())), None)
        if not labels or not row:
            continue
        available = {column: float(row[1][column]) for column in columns
                     if column in row[1] and re.fullmatch(r"-?\d+(?:\.\d+)?", row[1][column])}
        if len(available) < 2 or set(available) != columns:
            continue
        value = min(available.values())
        winners = sorted({labels[1][column] for column in available if available[column] == value})
        metric = re.sub(r"^\d+\.\s*", "", PurePosixPath(source["locator"]).stem)
        condition = " ".join(sorted(common))
        text = (f"At {times[0]} in the {condition} comparison, {' and '.join(winners)} "
                f"had the lowest reported value in the {metric} workbook ({value:.2f}).")
        quote = "\n".join((header[0], labels[0], row[0]))
        results.append({"text": text, "sources": [source["number"]], "supporting_quote": quote,
                        "conversational": True})
    return results[:3]
