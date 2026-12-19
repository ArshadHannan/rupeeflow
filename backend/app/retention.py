"""Data retention rules.

Receipts are kept for the current month plus the 12 full months before it.
Pending receipts (notifications) and processed-email records are kept 30 days.

Each document gets an `expire_at` timestamp. A daily Vercel cron job calls
GET /cron/cleanup, which deletes documents past `expire_at` (Firestore's own
TTL policies would need a billing-enabled project). The receipts query is
also limited to the same window, so nothing older is read between cleanups.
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


# ---- Daily cleanup (Vercel cron) ----
# Firestore TTL needs a billing-enabled (Blaze) project, so expired documents
# are deleted by a daily cron call to GET /cron/cleanup instead. It stays well
# inside the Spark plan's free 20,000 deletes per day.

CLEANUP_MAX_DELETES = 5000  # per run
CLEANUP_TIME_BUDGET_SECONDS = 45  # stop before the serverless function times out
_BATCH_SIZE = 400


def _delete_expired(db, query, now, counts: dict, key: str, deadline: float, dry_run: bool) -> bool:
    """Delete documents matched by `query` (expire_at <= now). Returns False when a limit was hit."""
    import time

    while True:
        remaining = CLEANUP_MAX_DELETES - counts["total"]
        if remaining <= 0 or time.monotonic() > deadline:
            return False
        docs = list(query.where("expire_at", "<=", now).limit(min(_BATCH_SIZE, remaining)).stream())
        if not docs:
            return True
        if not dry_run:
            batch = db.batch()
            for doc in docs:
                batch.delete(doc.reference)
            batch.commit()
        counts[key] += len(docs)
        counts["total"] += len(docs)
        if dry_run or len(docs) < _BATCH_SIZE:
            return True


def cleanup_expired(db, dry_run: bool = False) -> dict:
    """Delete receipts, pending receipts and processed-email records past expire_at.

    Queries each user's subcollections separately (a collection-group query on
    expire_at would need an extra index). With dry_run, only counts (one batch
    per collection at most).
    """
    import time

    now = datetime.now(timezone.utc)
    deadline = time.monotonic() + CLEANUP_TIME_BUDGET_SECONDS
    counts = {"receipts": 0, "pending_receipts": 0, "processed_emails": 0, "total": 0}
    complete = _delete_expired(db, db.collection("processed_emails"), now, counts, "processed_emails", deadline, dry_run)
    for user_ref in db.collection("users").list_documents():
        for name in ("receipts", "pending_receipts"):
            complete = _delete_expired(db, user_ref.collection(name), now, counts, name, deadline, dry_run) and complete
        if counts["total"] >= CLEANUP_MAX_DELETES or time.monotonic() > deadline:
            complete = False
            break
    return {"dry_run": dry_run, "deleted": counts, "complete": complete, "ran_at": now.isoformat()}
