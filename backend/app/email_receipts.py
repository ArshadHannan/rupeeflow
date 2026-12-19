"""Find and extract the receipt inside an email sent to the app's Gmail inbox.

Where the receipt can be, in order of preference:
    1. a PDF attachment     -> app/pdf_parser.py (text, no OCR)
    2. an image attachment  -> PaddleOCR (same as photo uploads; done by the caller)
    3. the email body       -> HTML/text turned into lines, parsed with the PDF text parser

Forwarded emails ("---------- Forwarded message ---------") are common: the
user forwards a store's e-receipt to the app. The forwarded header gives the
store (the original sender's name) and a fallback date.

The Gmail API is kept out of the parsing: `gmail_parts` turns a Gmail message
into simple EmailPart objects, so the same code can be tested with .eml files.
"""

import base64
import html
import re
from dataclasses import dataclass
from email.utils import parseaddr
from html.parser import HTMLParser

from app.pdf_parser import _date_in, parse_pdf_lines

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MIN_IMAGE_BYTES = 20 * 1024  # smaller images are logos, icons and tracking pixels, not receipts

_FORWARD_MARKER_RE = re.compile(r"-+\s*forwarded message\s*-+|begin forwarded message", re.I)
_HEADER_LINE_RE = re.compile(r"^(from|date|sent|subject|to|cc)\s*:\s*(.*)$", re.I)


@dataclass
class EmailPart:
    mime_type: str
    filename: str
    data: bytes


def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def gmail_parts(gmail, message: dict) -> list[EmailPart]:
    """Flatten a Gmail API message (format="full") into parts, downloading attachments."""
    parts: list[EmailPart] = []

    def walk(part: dict):
        for child in part.get("parts", []) or []:
            walk(child)
        body = part.get("body", {}) or {}
        mime_type = (part.get("mimeType") or "").lower()
        filename = part.get("filename") or ""
        if mime_type.startswith("multipart/") or body.get("size", 0) > MAX_ATTACHMENT_BYTES:
            return
        if body.get("data"):
            data = _b64url(body["data"])
        elif body.get("attachmentId"):
            attachment = gmail.users().messages().attachments().get(
                userId="me", messageId=message["id"], id=body["attachmentId"]
            ).execute()
            data = _b64url(attachment.get("data", ""))
        else:
            return
        parts.append(EmailPart(mime_type, filename, data))

    walk(message.get("payload", {}) or {})
    return parts


def eml_parts(raw: bytes) -> list[EmailPart]:
    """Same as gmail_parts, for a raw .eml file (tests / samples)."""
    import email
    from email import policy

    msg = email.message_from_bytes(raw, policy=policy.default)
    parts = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        data = part.get_payload(decode=True) or b""
        if len(data) <= MAX_ATTACHMENT_BYTES:
            parts.append(EmailPart(part.get_content_type().lower(), part.get_filename() or "", data))
    return parts


def pick_source(parts: list[EmailPart]) -> tuple[str, EmailPart] | tuple[None, None]:
    """("pdf" | "image" | "html" | "text", part), or (None, None) if nothing usable."""
    def is_pdf(p):
        return p.mime_type == "application/pdf" or p.filename.lower().endswith(".pdf")

    for kind, test in (
        ("pdf", is_pdf),
        ("image", lambda p: p.mime_type in IMAGE_TYPES and len(p.data) >= MIN_IMAGE_BYTES),
        ("html", lambda p: p.mime_type == "text/html" and not p.filename),
        ("text", lambda p: p.mime_type == "text/plain" and not p.filename),
    ):
        for part in parts:
            if test(part):
                return kind, part
    return None, None


class _TextExtractor(HTMLParser):
    """HTML to text lines: block tags break lines, table cells are separated by spaces."""

    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "header", "footer"}
    _SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BLOCK:
            self.chunks.append("\n")
        elif tag in ("td", "th"):
            self.chunks.append("  ")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self._BLOCK:
            self.chunks.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.chunks.append(data)


def body_lines(kind: str, part: EmailPart) -> list[str]:
    text = part.data.decode("utf-8", errors="replace")
    if kind == "html":
        extractor = _TextExtractor()
        extractor.feed(text)
        text = "".join(extractor.chunks)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    # Plain-text replies quote with ">"; keep the text.
    return [line.lstrip("> ").strip() for line in lines if line.strip(" >")]


def split_forward_header(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """({"from": ..., "date": ...} of the forwarded email, lines after its header)."""
    for i, line in enumerate(lines):
        if not _FORWARD_MARKER_RE.search(line):
            continue
        header: dict[str, str] = {}
        j = i + 1
        while j < len(lines):
            match = _HEADER_LINE_RE.match(lines[j])
            if not match:
                break
            header.setdefault(match.group(1).lower(), match.group(2).strip())
            j += 1
        return header, lines[j:]
    return {}, lines


def sender_name(from_value: str) -> str:
    """Display name of an address ("Daraz <noreply@daraz.lk>" -> "Daraz"), else the domain."""
    name, address = parseaddr(from_value)
    if name:
        return name.strip(' "')
    domain = address.split("@")[-1] if "@" in address else ""
    return domain.split(".")[0].capitalize() if domain else ""


def parse_email_body(lines: list[str], received_date: str = "") -> dict:
    """Receipt fields from body text lines; store and date fall back to the forwarded header."""
    header, content = split_forward_header(lines)
    result = parse_pdf_lines(content)
    if header.get("from"):
        result["storeName"] = sender_name(header["from"]) or result["storeName"]
    if not result["date"]:
        result["date"] = _date_in(header.get("date") or header.get("sent") or "") or received_date
    return result


def empty_receipt(store: str = "", date: str = "") -> dict:
    """Blank receipt for manual entry when nothing could be extracted."""
    zero = "0"
    return {
        "storeName": store,
        "date": date,
        "items": [],
        "totals": {"subtotal": zero, "discount": zero, "tax": zero, "serviceCharge": zero, "deliveryFee": zero, "total": zero},
    }


def has_amount(receipt: dict) -> bool:
    try:
        return float(receipt["totals"]["total"]) > 0
    except (KeyError, TypeError, ValueError):
        return False
