"""Data retention rules.

Receipts are kept for the current month plus the 12 full months before it.
Pending receipts (notifications) and processed-email records are kept 30 days.

Deletion is done by Firestore TTL policies on the `expire_at` field of the
`receipts`, `pending_receipts` and `processed_emails` collection groups
(set up once in the Firebase console). Firestore deletes expired documents
itself, usually within a day of `expire_at`. The receipts query is also
limited to the same window, so nothing older is read even before TTL runs.
"""

from datetime import date, datetime, timedelta, timezone

RECEIPT_RETENTION_MONTHS = 12  # full months kept before the current month
SHORT_RETENTION_DAYS = 30  # pending receipts and processed emails


def _add_months(year: int, month: int, months: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + months
    return index // 12, index % 12 + 1


def receipts_window_start(today: date) -> str:
    """First day of the oldest month still kept (ISO date), e.g. 2025-12-01 in Dec 2026."""
    year, month = _add_months(today.year, today.month, -RECEIPT_RETENTION_MONTHS)
    return date(year, month, 1).isoformat()


def receipt_expire_at(created_at: str | None) -> datetime:
    """When a receipt dated `created_at` leaves the window.

    A receipt from December 2025 is shown until the end of December 2026 and
    expires on 1 January 2027 (the first day of its month + 13 months).
    """
    try:
        day = date.fromisoformat(str(created_at or "")[:10])
    except ValueError:
        day = datetime.now(timezone.utc).date()
    year, month = _add_months(day.year, day.month, RECEIPT_RETENTION_MONTHS + 1)
    return datetime(year, month, 1, tzinfo=timezone.utc)


def short_expire_at(created_at: datetime | None = None) -> datetime:
    """Expiry for pending receipts and processed-email records: 30 days after creation."""
    start = created_at or datetime.now(timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start + timedelta(days=SHORT_RETENTION_DAYS)


def year_start(today: date) -> str:
    return date(today.year, 1, 1).isoformat()
