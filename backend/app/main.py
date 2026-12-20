import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Annotated
from dotenv import load_dotenv

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, StrictInt, StrictStr
import firebase_admin
from firebase_admin import credentials, firestore
from google.api_core import exceptions as gcp_exceptions

from app.forecaster import (
    HISTORY_DAYS,
    RETRYABLE_FALLBACKS,
    build_forecast,
    is_chronos_configured,
    receipt_amount,
)
from app.email_receipts import (
    body_lines,
    empty_receipt,
    gmail_parts,
    has_amount,
    parse_email_body,
    pick_source,
)
from app.pdf_parser import extract_pdf_receipt
from app.receipt_parser import parse_paddle_markdown
from app.retention import cleanup_expired, receipt_expire_at, receipts_window_start, short_expire_at, year_start

load_dotenv()

app = FastAPI(title="RupeeFlow Receipt Extractor")

BACKEND_API_SECRET = os.getenv("BACKEND_API_SECRET")
EXTRACTION_LIMIT = 999


def verify_backend_api_secret(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    if not BACKEND_API_SECRET:
        if os.getenv("VERCEL"):
            raise HTTPException(
                status_code=503,
                detail="Backend API secret is not configured.",
            )
        return

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")

    token = authorization.removeprefix("Bearer ")
    if not secrets.compare_digest(token, BACKEND_API_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized")


frontend_origins = os.getenv("FRONTEND_ORIGINS")
if frontend_origins:
    origins = [o.strip() for o in frontend_origins.split(",") if o.strip()]
else:
    origins = ["http://localhost:3000"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Firebase
try:
    cred_path = os.getenv("FIREBASE_CREDENTIALS_PATH", "./firebase-credentials.json")
    firebase_creds_json = os.getenv("FIREBASE_CREDENTIALS_JSON")
    if firebase_creds_json:
        cred_dict = json.loads(firebase_creds_json)
        cred = credentials.Certificate(cred_dict)
        firebase_admin.initialize_app(cred)
        db = firestore.client()
    elif os.path.exists(cred_path):
        cred = credentials.Certificate(cred_path)
        firebase_admin.initialize_app(cred)
        db = firestore.client()
    else:
        print(f"⚠️  Firebase credentials not found. Set FIREBASE_CREDENTIALS_JSON or provide a file at {cred_path}")
        db = None
except Exception as e:
    print(f"⚠️  Firebase initialization failed: {e}")
    db = None

# Receipt image extraction: PaddleOCR-VL (Hugging Face Space)
# MVP: calls Baidu's hosted PaddleOCR-VL demo Space, which returns the receipt as
# Markdown with HTML tables; app/receipt_parser.py turns that into structured
# fields with rules. Self-hosting the model is out of scope for the MVP.
OCR_TIMEOUT_SECONDS = 120
OCR_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
PDF_TYPE = "application/pdf"
MAX_PDF_BYTES = 10 * 1024 * 1024
UNSUPPORTED_FILE_ERROR = "Only receipt images (JPG, PNG, WEBP) and PDFs can be imported."
SCANNED_PDF_ERROR = (
    "This PDF has no readable text (it looks like a scan or photo). "
    "Please upload a photo or screenshot of the receipt instead."
)
PDF_READ_ERROR = "Couldn't read this PDF. Please upload a photo or screenshot of the receipt instead."


class ReceiptFileError(Exception):
    """A receipt file that cannot be extracted; the message is shown to the user."""


def _is_pdf(mime_type: str, file_name: str | None = None) -> bool:
    return mime_type == PDF_TYPE or (file_name or "").lower().endswith(".pdf")


async def _extract_pdf(file_content: bytes) -> dict:
    """Digital PDFs: text read directly (app/pdf_parser.py), no OCR and no extraction quota."""
    if len(file_content) > MAX_PDF_BYTES:
        raise ReceiptFileError("This PDF is too large (max 10 MB).")
    loop = asyncio.get_running_loop()
    try:
        extracted = await loop.run_in_executor(None, extract_pdf_receipt, file_content)
    except Exception as e:  # encrypted, corrupt, not really a PDF...
        print(f"PDF extraction error: {e}")
        raise ReceiptFileError(PDF_READ_ERROR)
    if extracted is None:
        raise ReceiptFileError(SCANNED_PDF_ERROR)
    return extracted

_ocr_client = None


def _is_ocr_configured() -> bool:
    return bool(os.getenv("OCR_SPACE"))


def _get_ocr_client():
    global _ocr_client
    if _ocr_client is None:
        from gradio_client import Client

        _ocr_client = Client(
            os.getenv("OCR_SPACE"),
            token=os.getenv("HF_TOKEN") or None,
            verbose=False,
        )
    return _ocr_client


async def _extract_with_paddle_ocr(file_content: bytes, suffix: str) -> dict:
    import tempfile
    from gradio_client import handle_file

    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(file_content)
        tmp.flush()

        def _predict():
            # /parse_doc(file, chart_parsing, unwarping, doc_orientation) -> (markdown, html, code)
            markdown, _, _ = _get_ocr_client().predict(
                handle_file(tmp.name), False, False, False, api_name="/parse_doc"
            )
            return markdown

        loop = asyncio.get_running_loop()
        markdown = await asyncio.wait_for(
            loop.run_in_executor(None, _predict),
            timeout=OCR_TIMEOUT_SECONDS,
        )

    return parse_paddle_markdown(markdown)


def _usage_key() -> str:
    now = datetime.utcnow()
    return f"{now.year}-{now.month:02d}"


def _check_and_increment_usage() -> bool:
    """Atomically checks the monthly limit and increments. Returns False if limit reached."""
    if not db:
        return True

    usage_ref = db.collection("app_usage").document(_usage_key())

    try:
        @firestore.transactional
        def _run(transaction, ref):
            snapshot = ref.get(transaction=transaction)
            count = (snapshot.get("extraction_count") if snapshot.exists else None) or 0
            if count >= EXTRACTION_LIMIT:
                return False
            transaction.set(ref, {"extraction_count": count + 1}, merge=True)
            return True

        return _run(db.transaction(), usage_ref)
    except Exception as e:
        print(f"Usage tracking error: {e}")
        return True  # fail open on DB errors so extraction still works


# ── Gmail webhook ────────────────────────────────────────────────────────────

PENDING_RECEIPT_CAP = 20
RECEIPT_JOB_ACTIVE_CAP = 3
RECEIPT_JOB_STALE_SECONDS = 300


EMAIL_NO_RECEIPT_NOTE = "No receipt was found in this email. Enter the details manually."
EMAIL_READ_ERROR_NOTE = "Couldn't read this email automatically. Enter the details manually."
EMAIL_QUOTA_NOTE = "The monthly scanning limit is reached, so the attached image was not scanned. Enter the details manually."


def _received_date(msg: dict) -> str:
    """Date the email arrived (Sri Lanka time), as YYYY-MM-DD."""
    try:
        received = datetime.utcfromtimestamp(int(msg.get("internalDate", 0)) / 1000)
        return (received + timedelta(hours=5, minutes=30)).date().isoformat()
    except (TypeError, ValueError):
        return ""


async def _extract_email_receipt(gmail, msg: dict) -> tuple[dict, str | None]:
    """(extracted receipt, note for the user or None) for one email.

    Source order: PDF attachment (text, no OCR) > image attachment (OCR) >
    email body (HTML/text parsed like PDF text). When nothing usable is found
    the receipt is left blank with a note, so the user can enter it manually.
    """
    received = _received_date(msg)
    kind, part = pick_source(gmail_parts(gmail, msg))

    if kind == "pdf":
        try:
            extracted = await _extract_pdf(part.data)
        except ReceiptFileError as e:
            return empty_receipt(date=received), f"Attached PDF: {e}"
    elif kind == "image":
        if not _is_ocr_configured():
            extracted = FAKE_EXTRACTED_RECEIPT  # local development without OCR
        elif not _check_and_increment_usage():
            return empty_receipt(date=received), EMAIL_QUOTA_NOTE
        else:
            extracted = await _extract_with_paddle_ocr(part.data, "." + part.mime_type.split("/")[-1])
    elif kind in ("html", "text"):
        extracted = parse_email_body(body_lines(kind, part), received)
    else:
        return empty_receipt(date=received), EMAIL_NO_RECEIPT_NOTE

    if not has_amount(extracted):
        # No total and no priced items: probably not a receipt (or one we cannot read).
        return empty_receipt(date=extracted.get("date") or received), EMAIL_NO_RECEIPT_NOTE
    return {**extracted, "date": extracted.get("date") or received}, None


def _get_gmail_service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = Credentials(
        token=None,
        refresh_token=os.getenv("GMAIL_REFRESH_TOKEN"),
        client_id=os.getenv("GMAIL_CLIENT_ID"),
        client_secret=os.getenv("GMAIL_CLIENT_SECRET"),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
    )
    creds.refresh(Request())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _verify_pubsub_jwt(authorization: str | None) -> bool:
    if not authorization or not authorization.startswith("Bearer "):
        return False
    token = authorization.removeprefix("Bearer ")
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as grequests

        audience = os.getenv("GMAIL_WEBHOOK_URL", "")
        claim = id_token.verify_oauth2_token(token, grequests.Request(), audience=audience or None)
        return claim.get("iss") in ("accounts.google.com", "https://accounts.google.com")
    except Exception as e:
        print(f"Pub/Sub JWT verification failed: {e}")
        return False


def _extract_email_address(header: str) -> str:
    match = re.search(r"<(.+?)>", header)
    return match.group(1).strip().lower() if match else header.strip().lower()


@app.post("/gmail-webhook")
async def gmail_webhook(
    request: Request,
    token: str = Query(default=""),
) -> dict:
    # 1. URL secret check
    webhook_secret = os.getenv("GMAIL_WEBHOOK_SECRET", "")
    if webhook_secret and not secrets.compare_digest(token, webhook_secret):
        raise HTTPException(status_code=401, detail="Unauthorized")

    # 2. Pub/Sub OIDC JWT verification
    if not _verify_pubsub_jwt(request.headers.get("Authorization")):
        raise HTTPException(status_code=401, detail="Invalid Pub/Sub token")

    # 3. Decode Pub/Sub message
    try:
        body = await request.json()
    except Exception:
        return {"status": "ok"}

    message = body.get("message", {})
    data_b64 = message.get("data", "")
    pubsub_message_id = message.get("messageId", "")

    if not data_b64 or not db:
        return {"status": "ok"}

    try:
        data = json.loads(base64.b64decode(data_b64).decode("utf-8"))
    except Exception:
        return {"status": "ok"}

    history_id = str(data.get("historyId", ""))
    if not history_id:
        return {"status": "ok"}

    # 4. Fetch new messages from Gmail API
    try:
        gmail = _get_gmail_service()

        meta_ref = db.collection("app_config").document("gmail")
        meta_doc = meta_ref.get()
        last_history_id = (meta_doc.get("last_history_id") if meta_doc.exists else None) or history_id

        history_result = gmail.users().history().list(
            userId="me",
            startHistoryId=last_history_id,
            historyTypes=["messageAdded"],
        ).execute()

        meta_ref.set({"last_history_id": history_id}, merge=True)

        new_message_ids: list[str] = []
        for record in history_result.get("history", []):
            for msg in record.get("messagesAdded", []):
                new_message_ids.append(msg["message"]["id"])

        for gmail_msg_id in new_message_ids:
            # 5. Dedup: skip already-processed messages
            if db.collection("processed_emails").document(gmail_msg_id).get().exists:
                continue

            # 6. Get the full message (headers, body and attachment references)
            msg = gmail.users().messages().get(
                userId="me",
                id=gmail_msg_id,
                format="full",
            ).execute()

            headers = {
                h["name"]: h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }
            from_email = _extract_email_address(headers.get("From", ""))
            subject = headers.get("Subject", "No Subject")

            # 7. From: must match a registered user
            user_doc = db.collection("users").document(from_email).get()
            if not user_doc.exists:
                db.collection("processed_emails").document(gmail_msg_id).set(
                    {"status": "unknown_user", "from": from_email, "created_at": datetime.utcnow().isoformat(), "expire_at": short_expire_at()}
                )
                continue

            # 8. Rate limit: cap pending receipts per user
            pending_count = sum(
                1 for _ in db.collection("users")
                .document(from_email)
                .collection("pending_receipts")
                .where("status", "==", "pending")
                .limit(PENDING_RECEIPT_CAP + 1)
                .stream()
            )
            if pending_count >= PENDING_RECEIPT_CAP:
                db.collection("processed_emails").document(gmail_msg_id).set(
                    {"status": "rate_limited", "from": from_email, "created_at": datetime.utcnow().isoformat(), "expire_at": short_expire_at()}
                )
                continue

            # 9. Show the email in pending receipts right away ("processing")
            _, job_ref = db.collection("users").document(from_email).collection("pending_receipts").add({
                "source": "email",
                "from_email": from_email,
                "subject": subject,
                "gmail_message_id": gmail_msg_id,
                "status": "processing",
                "created_at": datetime.utcnow().isoformat(),
                "expire_at": short_expire_at(),
            })

            # 10. Mark the message as processed before the (possibly slow) extraction,
            # so a Pub/Sub redelivery during OCR does not import it twice.
            db.collection("processed_emails").document(gmail_msg_id).set({
                "status": "processed",
                "from": from_email,
                "created_at": datetime.utcnow().isoformat(),
                "expire_at": short_expire_at(),
            })

            # 11. Extract the receipt and make it ready for review
            try:
                extracted, note = await _extract_email_receipt(gmail, msg)
            except Exception as e:  # OCR timeout, Gmail attachment error, parser bug...
                print(f"Email receipt extraction error ({gmail_msg_id}): {e!r}")
                extracted, note = empty_receipt(date=_received_date(msg)), EMAIL_READ_ERROR_NOTE
            update = {
                "status": "pending",
                "extracted_data": extracted,
                "completed_at": datetime.utcnow().isoformat(),
            }
            if note:
                update["extraction_note"] = note
            _update_job_if_exists(job_ref, update)

    except Exception as e:
        print(f"Gmail webhook processing error: {e}")
        # Return 200 so Pub/Sub does not retry endlessly

    return {"status": "ok"}


@app.get("/pending-receipts")
async def get_pending_receipts(
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse({"error": "Firebase not initialized", "pending_receipts": []}, status_code=500)

    if not userEmail:
        return JSONResponse({"error": "User email required", "pending_receipts": []}, status_code=400)

    try:
        docs = (
            _pending_receipts_ref(userEmail)
            .where("status", "in", ["pending", "processing", "failed"])
            .stream()
        )

        receipts = []
        for doc in docs:
            data = doc.to_dict()
            data.pop("expire_at", None)
            data["id"] = doc.id

            # A job whose worker died (timeout, redeploy) would stay "processing"
            # forever: mark it failed so the user can dismiss or retry.
            if data.get("status") == "processing" and _is_job_stale(data):
                data["status"] = "failed"
                data["error"] = "Receipt scanning did not finish. Please try again."
                doc.reference.update({"status": "failed", "error": data["error"]})

            receipts.append(data)

        receipts.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return {"pending_receipts": receipts}
    except Exception as e:
        print(f"Error fetching pending receipts: {e}")
        return JSONResponse({"error": str(e), "pending_receipts": []}, status_code=500)


# ── Background receipt import jobs ───────────────────────────────────────────
# Upload flow: POST /receipt-jobs creates a "processing" entry in the user's
# pending_receipts (shown in the notifications bell). The caller then runs
# POST /receipt-jobs/{id}/process with the file in the background, which
# stores the result as "pending" (ready for review) or "failed".

def _pending_receipts_ref(user_email: str):
    return db.collection("users").document(user_email).collection("pending_receipts")


def _is_job_stale(data: dict) -> bool:
    try:
        started = datetime.fromisoformat(data.get("created_at", ""))
    except ValueError:
        return True
    return (datetime.utcnow() - started).total_seconds() > RECEIPT_JOB_STALE_SECONDS


def _update_job_if_exists(ref, data: dict) -> bool:
    """Update a job unless the user dismissed (deleted) it while it was running."""
    try:
        ref.update(data)
        return True
    except gcp_exceptions.NotFound:
        return False


@app.post("/receipt-jobs")
async def create_receipt_job(
    userEmail: Annotated[str, Form()],
    fileName: Annotated[str, Form()] = "receipt",
    mimeType: Annotated[str, Form()] = "",
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse({"error": "Firebase not initialized"}, status_code=500)

    if not userEmail:
        return JSONResponse({"error": "User email required"}, status_code=400)

    mime_type = mimeType.lower()
    is_pdf = _is_pdf(mime_type, fileName)
    if _is_ocr_configured() and not is_pdf and mime_type not in OCR_IMAGE_TYPES:
        return JSONResponse({"error": UNSUPPORTED_FILE_ERROR}, status_code=415)

    active_jobs = sum(
        1 for _ in _pending_receipts_ref(userEmail)
        .where("status", "==", "processing")
        .limit(RECEIPT_JOB_ACTIVE_CAP + 1)
        .stream()
    )
    if active_jobs >= RECEIPT_JOB_ACTIVE_CAP:
        return JSONResponse(
            {"error": "Too many receipts are importing right now. Wait for one to finish."},
            status_code=429,
        )

    # PDFs are read without OCR, so they do not use the monthly OCR quota.
    if _is_ocr_configured() and not is_pdf and not _check_and_increment_usage():
        return JSONResponse(
            {"error": "Monthly extraction limit reached. No credits remaining for this month. Please try again next month."},
            status_code=429,
        )

    _, ref = _pending_receipts_ref(userEmail).add({
        "source": "upload",
        "file_name": fileName or "receipt",
        "status": "processing",
        "created_at": datetime.utcnow().isoformat(),
        "expire_at": short_expire_at(),
    })
    return {"jobId": ref.id, "status": "processing"}


@app.post("/receipt-jobs/{job_id}/process")
async def process_receipt_job(
    job_id: str,
    file: Annotated[UploadFile, File()],
    userEmail: Annotated[str, Form()],
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse({"error": "Firebase not initialized"}, status_code=500)

    ref = _pending_receipts_ref(userEmail).document(job_id)
    snapshot = ref.get()
    if not snapshot.exists:
        return JSONResponse({"error": "Import job not found"}, status_code=404)
    if snapshot.to_dict().get("status") != "processing":
        return JSONResponse({"error": "Import job already finished"}, status_code=409)

    try:
        file_content = await file.read()
        mime_type = (file.content_type or "").lower()
        if _is_pdf(mime_type, file.filename):
            extracted = await _extract_pdf(file_content)
        elif _is_ocr_configured():
            suffix = "." + mime_type.split("/")[-1]
            extracted = await _extract_with_paddle_ocr(file_content, suffix)
        else:
            extracted = FAKE_EXTRACTED_RECEIPT
    except ReceiptFileError as e:
        error = str(e)
        _update_job_if_exists(ref, {"status": "failed", "error": error})
        return {"jobId": job_id, "status": "failed", "error": error}
    except asyncio.TimeoutError:
        print(f"PaddleOCR extraction timed out (job {job_id})")
        error = "Receipt scanning took too long. Please try again or enter details manually."
        _update_job_if_exists(ref, {"status": "failed", "error": error})
        return {"jobId": job_id, "status": "failed", "error": error}
    except Exception as e:
        print(f"PaddleOCR extraction error (job {job_id}): {e}")
        error = "Failed to extract receipt. Please try again or enter details manually."
        _update_job_if_exists(ref, {"status": "failed", "error": error})
        return {"jobId": job_id, "status": "failed", "error": error}

    updated = _update_job_if_exists(ref, {
        "status": "pending",
        "extracted_data": extracted,
        "completed_at": datetime.utcnow().isoformat(),
    })
    return {"jobId": job_id, "status": "pending" if updated else "dismissed"}


@app.delete("/pending-receipts/{receipt_id}")
async def dismiss_pending_receipt(
    receipt_id: str,
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse({"error": "Firebase not initialized", "dismissed": False}, status_code=500)

    if not userEmail:
        return JSONResponse({"error": "User email required", "dismissed": False}, status_code=400)

    try:
        ref = (
            db.collection("users")
            .document(userEmail)
            .collection("pending_receipts")
            .document(receipt_id)
        )
        if not ref.get().exists:
            return JSONResponse({"error": "Pending receipt not found", "dismissed": False}, status_code=404)

        ref.delete()
        return {"dismissed": True, "receipt_id": receipt_id}
    except Exception as e:
        print(f"Error dismissing pending receipt: {e}")
        return JSONResponse({"error": str(e), "dismissed": False}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────

class ReceiptItem(BaseModel):
    item: str
    quantity: str
    amount: str


class ReceiptTotals(BaseModel):
    subtotal: str
    discount: str
    tax: str
    serviceCharge: str
    deliveryFee: str
    total: str


class SaveReceiptRequest(BaseModel):
    userEmail: str
    storeName: str
    items: list[ReceiptItem]
    totals: ReceiptTotals
    created_at: str | None = None


class SaveAccountRequest(BaseModel):
    userEmail: str
    monthly_budget: float | None = None
    # Day of month the user is paid (1-31), "last" (last working day) or "none" (no regular salary).
    salary_day: StrictInt | StrictStr | None = None  # strict: true/false are not days


def _valid_salary_day(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 1 <= value <= 31
    return value in ("last", "none")


FAKE_EXTRACTED_RECEIPT = {
    "storeName": "Keells Super",
    "items": [
        {"item": "Basmati rice 5kg", "quantity": "1", "amount": "3250"},
        {"item": "Fresh milk 1L", "quantity": "2", "amount": "1080"},
        {"item": "Vegetables bundle", "quantity": "1", "amount": "1450"},
        {"item": "Dishwashing liquid", "quantity": "1", "amount": "720"},
    ],
    "totals": {
        "subtotal": "6500",
        "discount": "250",
        "tax": "0",
        "serviceCharge": "0",
        "deliveryFee": "0",
        "total": "6250",
    },
}


@app.get("/forecast")
async def get_forecast(
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    """12-month spending forecast from up to the last 6 months of receipts."""
    if not db:
        return JSONResponse({"error": "Firebase not initialized"}, status_code=500)
    if not userEmail:
        return JSONResponse({"error": "User email required"}, status_code=400)

    try:
        user_ref = db.collection("users").document(userEmail)
        receipts_ref = user_ref.collection("receipts")
        today = date.today()
        window_start = (today - timedelta(days=HISTORY_DAYS + 1)).isoformat()

        receipts = [
            doc.to_dict()
            for doc in receipts_ref.where("created_at", ">=", window_start).stream()
        ]
        first = list(receipts_ref.order_by("created_at").limit(1).stream())
        if first:
            # Only its date matters (to trim days before the first receipt).
            receipts.append({**first[0].to_dict(), "total_amount_value": 0})

        # Reuse today's forecast unless the receipts changed.
        fingerprint = sorted(
            (str(r.get("created_at", ""))[:10], receipt_amount(r)) for r in receipts
        )
        user_data = user_ref.get().to_dict() or {}
        salary_day = user_data.get("salary_day")  # payday factor; None = default (25th)
        cache_key = hashlib.sha1(
            json.dumps(["v8", today.isoformat(), is_chronos_configured(), salary_day, fingerprint]).encode()
        ).hexdigest()
        cached = user_data.get("forecast_cache") or {}
        if cached.get("key") == cache_key:
            return {**cached["result"], "cached": True}

        result = build_forecast(receipts, today, salary_day=salary_day)
        result["generated_at"] = datetime.utcnow().isoformat()

        # Don't cache a fallback caused by a Space failure, so the next visit retries Chronos-2.
        if result.get("fallback_reason") not in RETRYABLE_FALLBACKS:
            user_ref.set({"forecast_cache": {"key": cache_key, "result": result}}, merge=True)

        return {**result, "cached": False}
    except Exception as e:
        print(f"Error building forecast: {e}")
        return JSONResponse({"error": "Unable to build forecast"}, status_code=500)


def verify_cron_secret(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Vercel cron sends "Authorization: Bearer <CRON_SECRET>" when CRON_SECRET is set."""
    cron_secret = os.getenv("CRON_SECRET")
    if not cron_secret:
        if os.getenv("VERCEL"):
            raise HTTPException(status_code=503, detail="Cron secret is not configured.")
        return  # local development
    if not authorization or not secrets.compare_digest(authorization, f"Bearer {cron_secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/cron/cleanup")
def cron_cleanup(
    dry_run: bool = Query(False),
    _: Annotated[None, Depends(verify_cron_secret)] = None,
) -> dict:
    """Daily deletion of expired receipts, pending receipts and processed emails (see app/retention.py)."""
    if not db:
        return JSONResponse({"error": "Firebase not initialized"}, status_code=500)
    try:
        result = cleanup_expired(db, dry_run=dry_run)
        print(f"Cleanup: {result}")
        return result
    except Exception as e:
        print(f"Cleanup failed: {e}")
        return JSONResponse({"error": "Cleanup failed"}, status_code=500)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/extract-receipt")
async def extract_receipt(
    files: Annotated[list[UploadFile] | None, File()] = None,
    emailBody: Annotated[str, Form()] = "",
    userEmail: Annotated[str, Form()] = "",
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    uploaded_files = files or []

    if len(uploaded_files) > 1:
        return JSONResponse(
            {"error": "Only one receipt can be uploaded at a time."},
            status_code=400,
        )

    if _is_ocr_configured():
        if not uploaded_files:
            return JSONResponse(
                {"error": "A receipt file is required. Please upload an image."},
                status_code=400,
            )

        file = uploaded_files[0]
        mime_type = (file.content_type or "").lower()
        if _is_pdf(mime_type, file.filename):
            try:
                extracted = await _extract_pdf(await file.read())
            except ReceiptFileError as e:
                return JSONResponse({"error": str(e)}, status_code=422)
            return {
                "status": "extracted",
                "userEmail": userEmail,
                "receiptName": file.filename or "receipt",
                "extractedReceipt": extracted,
            }
        if mime_type not in OCR_IMAGE_TYPES:
            return JSONResponse({"error": UNSUPPORTED_FILE_ERROR}, status_code=415)

        if not _check_and_increment_usage():
            return JSONResponse(
                {
                    "error": "Monthly extraction limit reached. No credits remaining for this month. Please try again next month."
                },
                status_code=429,
            )

        try:
            file_content = await file.read()
            suffix = "." + mime_type.split("/")[-1]
            extracted = await _extract_with_paddle_ocr(file_content, suffix)

            return {
                "status": "extracted",
                "userEmail": userEmail,
                "receiptName": file.filename or "receipt",
                "extractedReceipt": extracted,
            }
        except asyncio.TimeoutError:
            print("PaddleOCR extraction timed out")
            return JSONResponse(
                {"error": "Receipt scanning took too long. Please try again or enter details manually."},
                status_code=504,
            )
        except Exception as e:
            print(f"PaddleOCR extraction error: {e}")
            return JSONResponse(
                {"error": "Failed to extract receipt. Please try again or enter details manually."},
                status_code=500,
            )

    # Dev / fake-data fallback when OCR is not configured
    for file in uploaded_files:
        await file.read()

    return {
        "status": "extracted",
        "userEmail": userEmail,
        "receiptName": uploaded_files[0].filename if uploaded_files else "Email Receipt",
        "emailBody": {
            "received": bool(emailBody.strip()),
            "characterCount": len(emailBody),
            "preview": emailBody[:300],
        },
        "extractedReceipt": FAKE_EXTRACTED_RECEIPT,
    }


@app.post("/receipts")
async def save_receipt(
    receipt: SaveReceiptRequest,
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse(
            {"error": "Firebase not initialized", "saved_to_firestore": False},
            status_code=500,
        )

    if not receipt.userEmail:
        return JSONResponse(
            {"error": "User email required", "saved_to_firestore": False},
            status_code=400,
        )

    receipt_items = [item.model_dump() for item in receipt.items]
    receipt_totals = receipt.totals.model_dump()
    total_amount_value = parse_amount(receipt_totals["total"])
    receipt_data = {
        "status": "saved",
        "userEmail": receipt.userEmail,
        "items": receipt_items,
        "totals": receipt_totals,
        "created_at": receipt.created_at or datetime.utcnow().isoformat(),
        "store_name": receipt.storeName,
        "type": "Receipt",
        "total_amount": receipt_totals["total"],
        "total_amount_value": total_amount_value,
    }
    # Firestore TTL deletes the receipt once it leaves the 13-month window.
    expire_at = receipt_expire_at(receipt_data["created_at"])

    try:
        db.collection("users").document(receipt.userEmail).collection("receipts").add(
            {**receipt_data, "expire_at": expire_at}
        )
        db.collection("users").document(receipt.userEmail).set(
            {"total_spent": firestore.Increment(total_amount_value)},
            merge=True,
        )
        receipt_data["saved_to_firestore"] = True
        return receipt_data
    except Exception as e:
        print(f"Error saving to Firestore: {e}")
        return JSONResponse(
            {
                "error": str(e),
                "saved_to_firestore": False,
            },
            status_code=500,
        )


def parse_amount(value: str) -> float:
    try:
        return float(value.replace(",", "").strip())
    except ValueError:
        return 0


@app.get("/account")
async def get_account(
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse(
            {"error": "Firebase not initialized", "onboarded": False},
            status_code=500,
        )

    if not userEmail:
        return JSONResponse(
            {"error": "User email required", "onboarded": False},
            status_code=400,
        )

    try:
        user_doc = db.collection("users").document(userEmail).get()

        if not user_doc.exists:
            return {
                "exists": False,
                "onboarded": False,
                "monthly_budget": None,
                "salary_day": None,
            }

        user_data = user_doc.to_dict() or {}
        monthly_budget = user_data.get("monthly_budget")
        salary_day = user_data.get("salary_day")

        return {
            "exists": True,
            # Onboarding asks for both; users from before the salary-day question see it once.
            "onboarded": monthly_budget is not None and salary_day is not None,
            "monthly_budget": monthly_budget,
            "salary_day": salary_day,
        }
    except Exception as e:
        print(f"Error fetching account: {e}")
        return JSONResponse(
            {"error": str(e), "onboarded": False},
            status_code=500,
        )


@app.post("/account")
async def save_account(
    account: SaveAccountRequest,
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse(
            {"error": "Firebase not initialized", "saved": False},
            status_code=500,
        )

    if not account.userEmail:
        return JSONResponse(
            {"error": "User email required", "saved": False},
            status_code=400,
        )

    if account.monthly_budget is None and account.salary_day is None:
        return JSONResponse(
            {"error": "Nothing to save", "saved": False},
            status_code=400,
        )

    if account.monthly_budget is not None and account.monthly_budget <= 0:
        return JSONResponse(
            {"error": "Monthly budget must be greater than zero", "saved": False},
            status_code=400,
        )

    if account.salary_day is not None and not _valid_salary_day(account.salary_day):
        return JSONResponse(
            {"error": "Salary day must be 1-31, \"last\" or \"none\"", "saved": False},
            status_code=400,
        )

    try:
        user_ref = db.collection("users").document(account.userEmail)
        update: dict = {}
        if account.monthly_budget is not None:
            update["monthly_budget"] = account.monthly_budget
        if account.salary_day is not None:
            update["salary_day"] = account.salary_day
        user_data = user_ref.get().to_dict() or {}
        if not user_data.get("onboarded_at"):
            update["onboarded_at"] = datetime.utcnow().isoformat()
        user_ref.set(update, merge=True)

        merged = {**user_data, **update}
        return {
            "saved": True,
            "onboarded": merged.get("monthly_budget") is not None and merged.get("salary_day") is not None,
            "monthly_budget": merged.get("monthly_budget"),
            "salary_day": merged.get("salary_day"),
        }
    except Exception as e:
        print(f"Error saving account: {e}")
        return JSONResponse(
            {"error": str(e), "saved": False},
            status_code=500,
        )


@app.delete("/receipts/{receipt_id}")
async def delete_receipt(
    receipt_id: str,
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse(
            {"error": "Firebase not initialized", "deleted": False},
            status_code=500,
        )

    if not userEmail:
        return JSONResponse(
            {"error": "User email required", "deleted": False},
            status_code=400,
        )

    try:
        receipt_ref = (
            db.collection("users")
            .document(userEmail)
            .collection("receipts")
            .document(receipt_id)
        )
        receipt_doc = receipt_ref.get()

        if not receipt_doc.exists:
            return JSONResponse(
                {"error": "Receipt not found", "deleted": False},
                status_code=404,
            )

        receipt_data = receipt_doc.to_dict() or {}
        total_amount_value = receipt_data.get("total_amount_value", 0)

        receipt_ref.delete()

        if total_amount_value > 0:
            db.collection("users").document(userEmail).set(
                {"total_spent": firestore.Increment(-total_amount_value)},
                merge=True,
            )

        return {"deleted": True, "receipt_id": receipt_id}
    except Exception as e:
        print(f"Error deleting receipt: {e}")
        return JSONResponse(
            {"error": "Unable to delete receipt.", "deleted": False},
            status_code=500,
        )


@app.get("/receipts")
async def get_receipts(
    userEmail: str = Query(...),
    _: Annotated[None, Depends(verify_backend_api_secret)] = None,
) -> dict:
    if not db:
        return JSONResponse(
            {"error": "Firebase not initialized", "receipts": []}, status_code=500
        )

    if not userEmail:
        return JSONResponse(
            {"error": "User email required", "receipts": []}, status_code=400
        )

    try:
        today = date.today()
        # Only the retention window (this month + the 12 before it) is read.
        receipts_ref = (
            db.collection("users")
            .document(userEmail)
            .collection("receipts")
            .where("created_at", ">=", receipts_window_start(today))
            .order_by("created_at", direction="DESCENDING")
            .stream()
        )

        receipts = []
        for doc in receipts_ref:
            receipt = doc.to_dict()
            receipt.pop("expire_at", None)
            receipt["id"] = doc.id
            receipts.append(receipt)

        # Total spent this calendar year.
        start_of_year = year_start(today)
        total_spent = round(
            sum(
                receipt_amount(r)
                for r in receipts
                if str(r.get("created_at", ""))[:10] >= start_of_year
            ),
            2,
        )

        return {
            "status": "success",
            "count": len(receipts),
            "receipts": receipts,
            "total_spent": total_spent,
            "total_spent_year": today.year,
            "retention_start": receipts_window_start(today),
        }
    except Exception as e:
        print(f"Error fetching receipts: {e}")
        return JSONResponse(
            {"error": str(e), "receipts": []}, status_code=500
        )
