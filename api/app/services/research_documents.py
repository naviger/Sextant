"""Extract bounded, private evidence from files supplied with one research prompt."""
from io import BytesIO
from pathlib import PurePath
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from fastapi import HTTPException, UploadFile
from pypdf import PdfReader

from app.services.source_reader import MAX_EXCERPT, pdf_passages, section_passages

MAX_BYTES = 5 * 1024 * 1024
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _extract(name: str, data: bytes, *, mark_headings=False) -> str:
    suffix = PurePath(name.lower()).suffix
    if suffix in {".txt", ".md", ".csv"}:
        return data.decode("utf-8-sig")
    if suffix == ".pdf":
        reader = PdfReader(BytesIO(data), strict=True)
        excerpts = []
        length = 0
        for page in reader.pages[:20]:
            passage = (page.extract_text() or "").strip()[:MAX_EXCERPT]
            excerpts.append(passage)
            length += len(passage)
            if length >= MAX_EXCERPT:
                break
        return "\n".join(excerpts)
    if suffix == ".docx":
        with ZipFile(BytesIO(data)) as archive:
            with archive.open("word/document.xml") as body:
                xml = body.read(MAX_BYTES + 1)
        if len(xml) > MAX_BYTES:
            raise ValueError("Document XML exceeds the extraction limit.")
        document = fromstring(xml)
        return "\n".join(
            ("# " if mark_headings and any(
                style.get(f"{WORD_NS}val", "").lower().startswith("heading")
                for style in paragraph.iter(f"{WORD_NS}pStyle")
            ) else "") + "".join(node.text or "" for node in paragraph.iter(f"{WORD_NS}t"))
            for paragraph in document.iter(f"{WORD_NS}p")
        )
    raise HTTPException(422, "Use a PDF, DOCX, TXT, Markdown, or CSV file.")



def capture_passages(name: str, data: bytes) -> tuple[dict, ...]:
    suffix = PurePath(name.lower()).suffix
    if suffix == ".pdf":
        return pdf_passages(PdfReader(BytesIO(data), strict=True))
    text = _extract(name, data, mark_headings=True)
    if suffix in {".md", ".docx"}:
        return section_passages(text, "Document")
    return ({"locator": "Document", "text": text.strip()[:500_000]},)


def evidence(file: UploadFile) -> dict:
    name = PurePath((file.filename or "Document").replace("\\", "/")).name[:250]
    try:
        data = file.file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, f"{name} exceeds the 5 MB file limit.")
        excerpt = _extract(name, data).strip()[:MAX_EXCERPT]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, f"Could not read {name}. Check that it is a supported, unencrypted file.") from exc
    if not excerpt or "\0" in excerpt:
        raise HTTPException(422, f"{name} contains no readable text.")
    return {"title": name, "excerpt": excerpt, "locator": "Local document", "audience": "personal"}
