"""Read bounded, public HTML or text without following links into private networks."""
from dataclasses import dataclass
import re
import http.client
import ipaddress
from io import BytesIO
from pypdf import PdfReader
import socket
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urljoin, urlsplit

MAX_EXCERPT = 3600
MAX_BYTES = 512_000
MAX_PDF_BYTES = 8_000_000
FETCH_TIMEOUT = 12


class SourceReadError(Exception):
    """A source could not be read safely."""


class PageText(HTMLParser):
    blocks = {"article", "main", "p", "h1", "h2", "h3", "h4", "li", "blockquote", "section", "br", "div"}
    ignored = {"script", "style", "head", "nav", "footer", "aside", "noscript", "template", "svg"}

    def __init__(self, *, mark_sections=False):
        super().__init__()
        self.mark_sections = mark_sections
        self.skip: list[str] = []
        self.content_depth = 0
        self.body: list[str] = []
        self.content: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.ignored:
            self.skip.append(tag)
        if self.skip:
            return
        if tag in {"article", "main"}:
            self.content_depth += 1
        if tag in self.blocks:
            self.handle_data("\n")
        if self.mark_sections and tag in {"h1", "h2", "h3", "h4"}:
            self.handle_data("# ")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag in self.blocks:
            self.handle_data("\n")
        if tag in {"article", "main"}:
            self.content_depth = max(0, self.content_depth - 1)

    def handle_data(self, data):
        if not self.skip:
            self.body.append(data)
            if self.content_depth:
                self.content.append(data)

    def text(self) -> str:
        content = "".join(self.content).strip() or "".join(self.body)
        return "\n\n".join(line for raw in content.splitlines() if (line := " ".join(raw.split())))


def _public_address(host: str, port: int) -> str:
    addresses = {row[4][0] for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    if not addresses:
        raise SourceReadError("The source hostname did not resolve.")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or (
            isinstance(ip, ipaddress.IPv6Address)
            and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"))
        ):
            raise SourceReadError("Sextant can read only public web addresses.")
    return sorted(addresses, key=lambda address: (":" in address, address))[0]


@dataclass(frozen=True)
class SourceCapture:
    resolved_url: str
    content_type: str
    content: bytes
    text: str
    passages: tuple[dict, ...] = ()


def section_passages(text: str, default: str) -> tuple[dict, ...]:
    sections = re.split(r"(?m)^#{1,6}[ \t]+(.+)$", text)
    parts = [(default, sections[0]), *zip(sections[1::2], sections[2::2])]
    return tuple(
        {"locator": locator.strip()[:250], "text": content.strip()[:500_000]}
        for locator, content in parts if content.strip()
    )


def pdf_passages(reader, limit: int = 50) -> tuple[dict, ...]:
    passages = []
    remaining = 500_000
    for number, page in enumerate(reader.pages[:limit], start=1):
        text = (page.extract_text() or "").strip()[:remaining]
        if text:
            passages.append({"locator": f"Page {number}", "text": text})
            remaining -= len(text)
        if not remaining:
            break
    return tuple(passages)


def read_source(url: str, *, focus: str | None = None) -> str:
    return capture_source(url, focus=focus).text[:MAX_EXCERPT].strip()


def capture_source(url: str, *, focus: str | None = None, archive: bool = False, research_asset: bool = False) -> SourceCapture:
    deadline = monotonic() + FETCH_TIMEOUT
    redirect_statuses = {301, 302, 303, 307, 308}
    try:
        for _ in range(4):
            target = urlsplit(url)
            host = target.hostname
            scheme = target.scheme
            if scheme not in {"http", "https"} or not host or target.username is not None or "%" in host:
                raise SourceReadError("Sextant can read only public HTTP or HTTPS URLs without credentials.")
            port = 443 if scheme == "https" else 80
            if target.port not in {None, port}:
                raise SourceReadError("Sextant reads public sites on standard HTTP and HTTPS ports.")
            address = _public_address(host, port)
            timeout = deadline - monotonic()
            if timeout <= 0:
                raise SourceReadError("The source took too long to respond.")
            connection_type = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
            connection = connection_type(host, port, timeout=timeout)
            # Pin the vetted address. HTTPS still checks the certificate against the original hostname.
            connection._create_connection = lambda _, timeout, source_address: socket.create_connection(
                (address, port), timeout, source_address,
            )
            response = None
            try:
                path = target.path or "/"
                if target.query:
                    path += "?" + target.query
                accepted = "text/html, text/plain, application/xhtml+xml, application/pdf"
                if research_asset:
                    accepted += ", application/xml, text/xml, application/zip, application/octet-stream, text/csv, */*"
                connection.request("GET", path, headers={
                    "Accept": accepted,
                    "User-Agent": "Sextant Research Reader/1.0",
                })
                response = connection.getresponse()
                if response.status in redirect_statuses:
                    location = response.getheader("Location")
                    if not location:
                        raise SourceReadError("The source redirected without a destination.")
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise SourceReadError(f"The source returned HTTP {response.status}.")
                content_type = response.headers.get_content_type()
                binary_asset = research_asset and content_type in {
                    "application/zip", "application/x-zip-compressed", "application/octet-stream",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "text/xml", "application/xml", "text/csv",
                }
                if not binary_asset and content_type not in {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}:
                    raise SourceReadError("Automatic reading supports HTML, PDF, and plain text.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise SourceReadError("The source returned an unsupported encoding.")
                charset = response.headers.get_content_charset() or "utf-8"
                received = bytearray()
                limit = MAX_PDF_BYTES if content_type == "application/pdf" or binary_asset else MAX_BYTES
                while len(received) <= limit:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise SourceReadError("The source took too long to respond.")
                    # HTTPConnection may release its socket for Connection: close; the response owns it then.
                    if connection.sock is not None:
                        connection.sock.settimeout(remaining)
                    chunk = response.read1(min(16384, limit + 1 - len(received)))
                    if not chunk:
                        break
                    received.extend(chunk)
                if binary_asset:
                    if len(received) > limit:
                        raise SourceReadError("The publication asset exceeds the download limit.")
                    return SourceCapture(url, content_type, bytes(received), "")
                if content_type == "application/pdf":
                    try:
                        reader = PdfReader(BytesIO(received))
                        if len(received) > limit:
                            raise ValueError("PDF exceeds byte limit")
                        if archive:
                            passages = pdf_passages(reader)
                            if not passages:
                                raise ValueError("PDF contains no readable text")
                            return SourceCapture(url, content_type, bytes(received),
                                                 "\n\n".join(row["text"] for row in passages), passages)
                        pages = reader.pages[:150 if focus else 5]
                        sections = []
                        for page in pages:
                            section = (page.extract_text() or "").strip()
                            if focus and not sections:
                                start = section.casefold().find(focus.casefold())
                                if start < 0:
                                    continue
                                section = section[start:]
                            sections.append(section)
                            if not archive and sum(map(len, sections)) >= MAX_EXCERPT:
                                break
                        text = "\n\n".join(sections)
                    except Exception as exc:
                        raise SourceReadError("The PDF could not be read within the capture limit.") from exc
                    if not text.strip():
                        raise SourceReadError("No readable PDF text was found.")
                    return SourceCapture(url, content_type, bytes(received), text.strip())
                if archive and len(received) > limit:
                    raise SourceReadError("The web page exceeds the capture limit.")
                raw = received.decode(charset, errors="replace")
                if content_type == "text/plain":
                    text = raw.strip()
                else:
                    parser = PageText(mark_sections=archive)
                    parser.feed(raw)
                    text = parser.text()
                if not text:
                    raise SourceReadError("No readable text was found on the source page.")
                passages = section_passages(text, "Web page") if archive else ()
                return SourceCapture(url, content_type, bytes(received), text.strip(), passages)
            finally:
                if response is not None:
                    response.close()
                connection.close()
        raise SourceReadError("The source redirected too many times.")
    except (OSError, ValueError, LookupError, http.client.HTTPException) as exc:
        raise SourceReadError("The source could not be reached or read.") from exc
