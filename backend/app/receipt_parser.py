"""Rule-based parser for PaddleOCR-VL receipt output.

PaddleOCR-VL returns a receipt as Markdown text with HTML tables. This module
turns that into the app's receipt shape:

    {"storeName": str, "date": str, "items": [{item, quantity, amount}],
     "totals": {subtotal, discount, tax, serviceCharge, deliveryFee, total}}

This is the Tier 1 (deterministic) extraction step: labels such as
"Sub Total", "Service Charge", "VAT" and "Grand Total" are matched with rules.
"""

import html
import re

_TABLE_RE = re.compile(r"<table.*?</table>", re.S | re.I)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_AMOUNT_RE = re.compile(r"-?\(?[$₹€£¥]?\s*(?:rs\.?|lkr|inr)?\s*-?\d[\d,]*(?:\.\d+)?\)?$", re.I)
_TRAILING_AMOUNT_RE = re.compile(
    r"^(?P<label>.*?\D)\s*[:\-]?\s*(?P<amount>(?:rs\.?|lkr|inr|[$₹€£¥])?\s*-?\d[\d,]*\.\d{1,2})\s*$",
    re.I,
)
_DATE_RES = [
    re.compile(r"\b(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})\b"),  # 2024-05-20
    re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b"),  # 20/05/2024 (day first)
]

# Order matters: the first matching rule wins.
_LABEL_RULES = [
    ("ignore", re.compile(r"total\s*(no|qty|quantity|items?|count)\b|no\.?\s*of\s*items|change|cash|card|tender|paid|balance|round", re.I)),
    ("subtotal", re.compile(r"(^|\b)s?ub\s*-?\s*total|小計", re.I)),  # "UB TOTAL" = cropped "SUB TOTAL"
    ("tax", re.compile(r"\b(tax|vat|gst|cgst|sgst|igst|cess|sscl)\b|稅", re.I)),
    ("serviceCharge", re.compile(r"service|svc|s/?c\b|tips?\b|服務費", re.I)),
    ("discount", re.compile(r"discount|disc\b|less\b|savings?|offer|promo|折扣", re.I)),
    ("deliveryFee", re.compile(r"delivery|shipping|運費", re.I)),
    ("total", re.compile(r"total|net\s*amount|amount\s*(due|payable)|bill\s*amount|payable|總計|合計|總額", re.I)),
]

_HEADER_WORDS = re.compile(r"item|description|particular|product|name|qty|quantity|price|amount|amt|rate|品名|數量|金額|單價", re.I)
_QTY_HEADER = re.compile(r"qty|quantity|數量|^no\.?$", re.I)
# Item/product codes printed under the name, e.g. "M0131", "0554", "SKU-1234".
_PRODUCT_CODE = re.compile(r"^[A-Z]{0,4}[-/]?\d{2,}[A-Z]?$", re.I)


def _clean_text(value: str) -> str:
    return html.unescape(_TAG_RE.sub(" ", value)).replace("\xa0", " ").strip()


def _fix_escaped_html(markdown: str) -> str:
    # PaddleOCR-VL sometimes emits "\lt /td \gt" instead of "</td>".
    text = re.sub(r"\\lt\s*", "<", markdown)
    return re.sub(r"\s*\\gt", ">", text)


def _to_number(value: str) -> float | None:
    text = value.strip()
    if not _AMOUNT_RE.match(text):
        return None
    negative = text.startswith("-") or text.startswith("(") or "-" in text[:3]
    digits = re.sub(r"[^\d.]", "", text.replace(",", ""))
    if not digits or digits == ".":
        return None
    try:
        number = float(digits)
    except ValueError:
        return None
    return -number if negative else number


def _fmt(number: float) -> str:
    return f"{round(number, 2):g}"


def _classify(label: str) -> str | None:
    label = re.sub(r"@\s*[\d.]+\s*%?|\d+(\.\d+)?\s*%", " ", label)  # "VAT@5", "10%"
    for kind, pattern in _LABEL_RULES:
        if pattern.search(label):
            return kind
    return None


def _parse_tables(text: str):
    tables = []
    for table_html in _TABLE_RE.findall(text):
        rows = []
        for row_html in _ROW_RE.findall(table_html):
            cells = [_clean_text(c) for c in _CELL_RE.findall(row_html)]
            if any(cells):
                rows.append(cells)
        tables.append(rows)
    return tables


def _find_date(lines: list[str]) -> str:
    for line in lines:
        for i, pattern in enumerate(_DATE_RES):
            match = pattern.search(line)
            if not match:
                continue
            a, b, c = (int(g) for g in match.groups())
            year, month, day = (a, b, c) if i == 0 else (c, b, a)
            if year < 100:
                year += 2000
            if 1 <= month <= 12 and 1 <= day <= 31:
                return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def parse_paddle_markdown(markdown: str) -> dict:
    text = _fix_escaped_html(markdown or "")
    tables = _parse_tables(text)
    plain = _TABLE_RE.sub("\n", text)
    lines = [
        _clean_text(re.sub(r"^#+\s*", "", line))
        for line in plain.splitlines()
    ]
    lines = [line for line in lines if line]

    items: list[dict] = []
    found: dict[str, float] = {}

    def add_total(kind: str, amount: float):
        if kind == "total":
            found["total"] = abs(amount)  # last "total" wins (grand total is usually last)
        elif kind == "subtotal":
            found.setdefault("subtotal", abs(amount))
        else:
            found[kind] = found.get(kind, 0) + abs(amount)

    for rows in tables:
        qty_col = None
        pending_name = ""  # name printed on its own row above the code/price row
        for cells in rows:
            numeric = [(i, _to_number(c)) for i, c in enumerate(cells) if c and _to_number(c) is not None]

            if not numeric:
                # Header row: several column words ("PRODUCT | PRICE | QTY | AMOUNT").
                if sum(1 for c in cells if _HEADER_WORDS.search(c)) >= 2:
                    qty_col = next((i for i, c in enumerate(cells) if _QTY_HEADER.search(c)), None)
                    pending_name = ""
                else:
                    # Name-only row, e.g. "NASIGORENG | CHICKEN & PRAWNS, | S/PORTION".
                    pending_name = " ".join(c for c in cells if c and c != ":")
                continue

            label = next((c for c in cells if c and c != ":" and _to_number(c) is None), "")
            if pending_name and (not label or _PRODUCT_CODE.match(label)):
                label = pending_name  # "M0131 | 1,800.00 | 1.00 | 1,800.00" -> use the name above
            pending_name = ""
            amount = numeric[-1][1]
            kind = _classify(label) if label else None

            if kind == "ignore":
                continue
            if kind:
                add_total(kind, amount)
                continue
            if not label:
                continue

            quantity = "1"
            if qty_col is not None and qty_col < len(cells) and _to_number(cells[qty_col]) is not None:
                quantity = _fmt(_to_number(cells[qty_col]))
            elif len(numeric) >= 2:
                quantity = _fmt(numeric[0][1])
            items.append({"item": label, "quantity": quantity, "amount": _fmt(abs(amount))})

    # Totals (and, if no table items were found, items) written as plain lines.
    for line in lines:
        match = _TRAILING_AMOUNT_RE.match(line)
        if not match:
            continue
        label = match.group("label").strip(" :-")
        amount = _to_number(match.group("amount"))
        if amount is None:
            continue
        kind = _classify(label)
        if kind == "ignore":
            continue
        if kind and kind not in found:
            add_total(kind, amount)
        elif not kind and not tables:
            items.append({"item": label, "quantity": "1", "amount": _fmt(abs(amount))})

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

    return {
        "storeName": lines[0] if lines else "",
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
