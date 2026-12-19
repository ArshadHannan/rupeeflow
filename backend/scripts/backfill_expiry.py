"""Add `expire_at` to documents created before the retention rules existed.

Firestore TTL only deletes documents that have an `expire_at` timestamp, so
receipts, pending receipts and processed-email records saved earlier need one.

    receipts           first day of the receipt's month + 13 months
    pending_receipts   created_at + 30 days
    processed_emails   created_at + 30 days

Documents that already have `expire_at` are left alone. Documents whose new
`expire_at` is already in the past are counted separately: once the TTL policy
is on, Firestore deletes them, usually within a day.

Run from backend/:
    python scripts/backfill_expiry.py            # dry run: counts only, writes nothing
    python scripts/backfill_expiry.py --commit   # write expire_at
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

import firebase_admin
from dotenv import load_dotenv
from firebase_admin import credentials, firestore

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.retention import receipt_expire_at, short_expire_at  # noqa: E402

BATCH_SIZE = 400


def init_db():
    load_dotenv("app/.env")
    load_dotenv()
    creds_json = os.getenv("FIREBASE_CREDENTIALS_JSON")
    path = os.getenv("FIREBASE_CREDENTIALS_PATH", "./firebase-credentials.json")
    if creds_json:
        cred = credentials.Certificate(json.loads(creds_json))
    elif os.path.exists(path):
        cred = credentials.Certificate(path)
    else:
        raise SystemExit("Firebase credentials not found (FIREBASE_CREDENTIALS_JSON or FIREBASE_CREDENTIALS_PATH).")
    firebase_admin.initialize_app(cred)
    return firestore.client()


def parse_created(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def backfill(db, group: str, expiry_for, commit: bool) -> None:
    now = datetime.now(timezone.utc)
    updated = already = past = 0
    batch, pending = db.batch(), 0
    for doc in db.collection_group(group).stream():
        data = doc.to_dict() or {}
        if data.get("expire_at"):
            already += 1
            continue
        expire_at = expiry_for(data)
        updated += 1
        if expire_at <= now:
            past += 1
        if commit:
            batch.update(doc.reference, {"expire_at": expire_at})
            pending += 1
            if pending == BATCH_SIZE:
                batch.commit()
                batch, pending = db.batch(), 0
    if commit and pending:
        batch.commit()
    verb = "updated" if commit else "would update"
    print(f"{group:18s} {verb} {updated} (already past expiry: {past}); already had expire_at: {already}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="write expire_at (default: dry run)")
    args = ap.parse_args()

    db = init_db()
    backfill(db, "receipts", lambda d: receipt_expire_at(d.get("created_at")), args.commit)
    backfill(db, "pending_receipts", lambda d: short_expire_at(parse_created(d.get("created_at"))), args.commit)
    backfill(db, "processed_emails", lambda d: short_expire_at(parse_created(d.get("created_at"))), args.commit)
    if not args.commit:
        print("\nDry run: nothing written. Re-run with --commit to apply.")


if __name__ == "__main__":
    main()
