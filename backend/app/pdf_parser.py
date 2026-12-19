"""Receipt extraction from digital PDFs (e-bills, e-receipts, e-tickets).

Digital PDFs contain real text, so it is read directly with pdfplumber: no OCR,
no Hugging Face call, no extraction quota, and no OCR misreads. The text is
parsed line by line with the same label rules as the OCR parser
(app/receipt_parser.py: "Sub Total", "Delivery", "Grand Total", ...).

Returns None when the PDF has (almost) no text, i.e. it is a scan or a photo
saved as PDF. Those are not handled yet: whether to fall back to OCR is decided
after testing this text path (docs/receipt-extraction-notes.md).

Output shape matches the OCR parser:
    {"storeName", "date", "items": [{item, quantity, amount}],
     "totals": {subtotal, discount, tax, serviceCharge, deliveryFee, total}}
"""

import io
import re

from app.receipt_parser import _classify, _fmt, _to_number

MAX_PAGES = 2  # receipts and bills fit on 1-2 pages; later pages are terms and ads
MIN_TEXT_CHARS = 30  # less than this = a scan / image-only PDF
MAX_TOTAL_LABEL_WORDS = 4  # "Grand Total", "Delivery Charge", "Net Payable"; longer lines in the item list are items

# An amount at the end of a line. Requires decimals or a currency marker, so
# phone numbers, IDs and seat numbers ("NF - 1025", "Seat(s) 5") are not amounts.
_AMOUNT = r"(?:(?:rs\.?|lkr)\s*)?-?\d[\d,]*\.\d{2}|(?:rs\.?|lkr)\s*-?\d[\d,]*"
_LINE_AMOUNT_RE = re.compile(rf"^(?P<label>.*?)\s*[:\-]?\s*(?P<amount>{_AMOUNT})\s*$", re.I)
# "Big King Burger + Spicy 1 1,600.00": a quantity just before the amount.
_QTY_RE = re.compile(r"^(?P<label>.*\D)\s+(?P<qty>\d{1,3})$")
_HEADER_WORDS = re.compile(r"\b(item|description|particulars?|product|meal|qty|quantity|price|amount|rate|total)\b", re.I)
# Words that only appear in an item table's column header, never in a total label.
_COLUMN_WORDS = re.compile(r"\b(item|description|particulars?|product|meal|qty|quantity|price|rate)\b", re.I)
# "Total paid" on an e-receipt is the total (on a till receipt, "paid" is the cash handed over).
_PAID_TOTAL_RE = re.compile(r"total\s+paid|paid\s+amount|amount\s+paid", re.I)
# Address on the same line as the store name: "Name 222/2C, Makola North, ...".
_ADDRESS_START_RE = re.compile(r"\s\d+[\w/-]*,")

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_NUMERIC_DATE_RE = re.compile(r"\b(\d{1,4})[/.-](\d{1,2})[/.-](\d{2,4})\b")
_MONTH_FIRST_RE = re.compile(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I)  # October 19, 2026
_DAY_FIRST_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\.?,?\s+(\d{4})\b", re.I)  # 19 Oct 2026


def pdf_text_lines(content: bytes) -> list[str]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        text = "\n".join((page.extract_text() or "") for page in pdf.pages[:MAX_PAGES])
    # "\x00": a glyph with no text mapping, usually a ligature ("ft" in "Softlogic"
    # comes out as "So\x00logic"). The letters cannot be recovered; drop the gap.
    text = text.replace("\x00", "")
    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def _valid(year: int, month: int, day: int) -> str:
    if year < 100:
        year += 2000
    if 2000 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
        return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _date_in(line: str) -> str:
    match = _NUMERIC_DATE_RE.search(line)
    if match:
        a, b, c = (int(g) for g in match.groups())
        if a > 31:  # 2026-11-26
            return _valid(a, b, c)
        # Sri Lankan documents are day-first (11/10/2026 = 11 Oct); if the
        # first number cannot be a month day-first is the only option anyway,
        # and if the second cannot be a month it is US style (11/26/2026).
        return _valid(c, b, a) or _valid(c, a, b)
    match = _MONTH_FIRST_RE.search(line)
    if match and match.group(1).lower() in _MONTHS:
        return _valid(int(match.group(3)), _MONTHS[match.group(1).lower()], int(match.group(2)))
    match = _DAY_FIRST_RE.search(line)
    if match and match.group(2).lower() in _MONTHS:
        return _valid(int(match.group(3)), _MONTHS[match.group(2).lower()], int(match.group(1)))
    return ""


def _find_date(lines: list[str]) -> str:
    # A line labelled as a date wins ("Order Date : ...", "Date: ..."); then any date.
    labelled = [line for line in lines if re.search(r"\bdate\b", line, re.I)]
    for line in labelled + lines:
        found = _date_in(line)
        if found:
            return found
    return ""


def _store_name(lines: list[str]) -> str:
    if not lines:
        return ""
    return _ADDRESS_START_RE.split(lines[0], maxsplit=1)[0].strip(" ,")


def parse_pdf_lines(lines: list[str]) -> dict:
    items: list[dict] = []
    found: dict[str, float] = {}
    paid_total: float | None = None
    in_items = False  # between the column header line and the first totals line
    loose: list[dict] = []  # unlabelled "label amount" lines before any total, when there is no header
    seen_total = False
    last_line_was_item = False
    pending_label = ""  # label printed on the line(s) above a bare amount ("TOTAL PAID AMOUNT" / "LKR 2831.00")

    def add_total(kind: str, amount: float):
        if kind == "total":
            found["total"] = abs(amount)  # last "total" wins (grand total / net payable is usually last)
        elif kind == "subtotal":
            found.setdefault("subtotal", abs(amount))
        else:
            found[kind] = found.get(kind, 0) + abs(amount)

    for line in lines:
        match = _LINE_AMOUNT_RE.match(line)
        if not match:
            is_header = (
                sum(1 for _ in _HEADER_WORDS.finditer(line)) >= 2
                and _COLUMN_WORDS.search(line) is not None  # "Description Total" yes, "TOTAL PAID AMOUNT" no
                and len(line) < 60
            )
            is_total_label = not is_header and (
                bool(_PAID_TOTAL_RE.search(line)) or _classify(line) not in (None, "ignore")
            )
            if not in_items and is_header:
                in_items, last_line_was_item = True, False  # "Description Total", "Meal Qty Price (Rs)"
            elif in_items and last_line_was_item and items:
                items[-1]["item"] += " " + line  # item name wrapped onto the next line
            else:
                if is_total_label:
                    pending_label = line  # e.g. "TOTAL PAID AMOUNT" (a later bare "PAID" keeps it)
                last_line_was_item = False
            continue

        label = match.group("label").strip(" :-")
        amount = _to_number(re.sub(r"(?i)rs\.?|lkr", "", match.group("amount")))
        if amount is None:
            continue
        if not label and pending_label:
            label = pending_label  # bare amount: use the label above it
        pending_label = ""

        if _PAID_TOTAL_RE.search(label):
            paid_total = abs(amount)
            last_line_was_item = False
            continue
        kind = _classify(label) if label else None
        if kind and in_items and len(label.split()) > MAX_TOTAL_LABEL_WORDS:
            kind = None  # a long item description that happens to contain "tax", "service", ...
        if kind:
            in_items = False  # totals start: no more items
            seen_total = seen_total or kind != "ignore"
            last_line_was_item = False
            if kind != "ignore":
                add_total(kind, amount)
            continue
        if not in_items or not label:
            if label and not seen_total and not items:
                loose.append({"item": label, "quantity": "1", "amount": _fmt(abs(amount))})
            last_line_was_item = False
            continue

        quantity = "1"
        qty_match = _QTY_RE.match(label)
        if qty_match:
            label, quantity = qty_match.group("label").strip(), qty_match.group("qty")
        if abs(amount) == 0:
            # Free add-on / option line ("+ Big King Fish ... 0.00"): not an item.
            last_line_was_item = False
            continue
        items.append({"item": label, "quantity": quantity, "amount": _fmt(abs(amount))})
        last_line_was_item = True

    if "total" not in found and paid_total is not None:
        found["total"] = paid_total

    if not items and loose:
        # No column header (e.g. "Base fare 250.00 / Distance charge 812.50 / Total fare 1,102.50"):
        # use the amount lines above the totals as items, but only if they add up,
        # so stray amounts elsewhere on the page are not mistaken for items.
        expected = found.get("subtotal")
        if expected is None and "total" in found:
            expected = (
                found["total"] - found.get("tax", 0) - found.get("serviceCharge", 0)
                - found.get("deliveryFee", 0) + found.get("discount", 0)
            )
        loose_sum = sum(float(i["amount"]) for i in loose)
        if expected is not None and abs(loose_sum - expected) < 0.01:
            items = loose

    store = _store_name(lines)
    items_sum = sum(float(i["amount"]) for i in items)
    subtotal = found.get("subtotal", items_sum)
    total = found.get("total")
    if total is None:
        total = (
            subtotal
            + found.get("tax", 0)
            + found.get("serviceCharge", 0)
            + found.get("deliveryFee", 0)
            - found.get("discount", 0)
        )
    if not items and total:
        # Tickets and simple bills list no line items: one item for the whole amount.
        items = [{"item": store or "Purchase", "quantity": "1", "amount": _fmt(total)}]
        subtotal = found.get("subtotal", total)

    return {
        "storeName": store,
        "date": _find_date(lines),
        "items": items,
        "totals": {
            "subtotal": _fmt(subtotal),
            "discount": _fmt(found.get("discount", 0)),
            "tax": _fmt(found.get("tax", 0)),
            "serviceCharge": _fmt(found.get("serviceCharge", 0)),
            "deliveryFee": _fmt(found.get("deliveryFee", 0)),
            "total": _fmt(total),
        },
    }


def extract_pdf_receipt(content: bytes) -> dict | None:
    """Parsed receipt from a digital PDF, or None if the PDF has no usable text (a scan)."""
    lines = pdf_text_lines(content)
    if sum(len(line) for line in lines) < MIN_TEXT_CHARS:
        return None
    return parse_pdf_lines(lines)
