# RupeeFlow

**Intelligent expense tracking and budget forecasting, without bank integration.**

RupeeFlow is a web application for personal spending in Sri Lanka. It captures expenses from manual entry, receipt photos, digital PDF receipts and forwarded e-mails, and forecasts the next twelve months of spending with a time-series foundation model that understands the local calendar (Poya days, festivals and the user's payday).

Live app: https://expense-tracker-six-rouge-49.vercel.app/login
(Google sign-in is currently restricted to an approved account, so visitors can see the landing page but cannot create an account.)

## Features

- **Expense capture without a bank connection**
  - Manual entry with line items, discount, tax, service charge and delivery fee
  - Receipt photos read by [PaddleOCR-VL](https://huggingface.co/PaddlePaddle/PaddleOCR-VL) and a rule-based parser (store, date, items, totals)
  - Digital PDF receipts read directly with `pdfplumber`, with no OCR needed
  - Forwarded e-mails (PDF attachment, image attachment or message body), via Gmail and Pub/Sub. *Built and tested, but delivery to the deployed backend is not yet working.*
  - Every import is reviewed and edited by the user before it is saved
- **Dashboard**: monthly budget, amount spent, budget utilisation ("Near limit" above 80%), predicted month-end total, and a cumulative spending chart with the forecast to month end
- **12-month forecast** with a likely range (10th–90th percentile) on the Report page
- **Expenses list** with store search, month/year/date filters and deletion
- **Profile settings** for the monthly budget and salary day
- **Data retention**: receipts are kept for 13 months; pending imports and processed e-mail records for 30 days. A daily cron job deletes expired data.

## Architecture

```
Browser ── Next.js 16 / React 19 (frontend/)
              │  server-side API routes, Google OAuth (PKCE)
              ▼
           FastAPI (backend/) ──── Firebase Firestore
              │
              ├── Hugging Face Space: PaddleOCR-VL       (receipt photos)
              └── Hugging Face Space: forecast-space/    (Chronos-2, Chronos-Bolt)
```

The frontend and backend are deployed as **one Vercel project** (`vercel.json`, `experimentalServices`): the frontend is served at `/` and the backend at `/_/backend`. The AI models are too large for a Vercel function, so they run on Hugging Face Spaces and are called with `gradio_client`.

## Forecasting

- Spending is aggregated into **weekly totals** from up to 26 weeks of history. No forecast is shown before 13 weeks of data.
- The primary model is **Chronos-2** with three weekly calendar factors: Poya days, festive days and the user's payday week.
- Fallback chain within a 60-second budget: Chronos-2 with factors, then **Chronos-Bolt small**, then the **historical mean**, so a forecast is always shown.
- Weekly ranges are combined into monthly ranges **in quadrature**, which keeps them realistic.
- On the dashboard, each weekly forecast is spread over its days using the user's weekday spending profile.

### Evaluation

The approach was evaluated with a rolling-origin backtest on MoneyData (Firat et al., 2023), a public dataset of seven years of transactions from one bank account: 71 windows, 12 months ahead, 11 models.

- Chronos-2 with calendar factors was the best foundation model: MAE £1,071, WQL 0.233, 88.1% coverage of the 80% range.
- It beat seasonal naive in 93% of windows, Prophet in 89% and an LSTM in 99% (Wilcoxon p < 0.001), and Chronos-2 without factors in 76% (MAE) and 80% (WQL).
- The plain mean was equally accurate on this stable account, which is why it is kept as the final fallback.

## Repository layout

| Path | Contents |
|---|---|
| `frontend/` | Next.js app: pages, API routes, Google OAuth, charts (MUI X Charts) |
| `backend/app/main.py` | FastAPI app and REST endpoints |
| `backend/app/receipt_parser.py` | Rule-based parser for OCR text |
| `backend/app/pdf_parser.py` | Text extraction for digital PDFs |
| `backend/app/email_receipts.py` | Gmail / Pub/Sub e-mail import |
| `backend/app/forecaster.py` | Weekly aggregation, calendar factors, model fallback chain, monthly ranges |
| `backend/app/retention.py` | Expiry rules and the cleanup job |
| `backend/scripts/backfill_expiry.py` | One-off script that set expiry dates on existing documents |
| `forecast-space/` | Hugging Face Space serving Chronos-2 and Chronos-Bolt (see `SETUP.md`) |
| `vercel.json` | Vercel services and the daily cron schedule |

## Backend API

Endpoints require the `BACKEND_API_SECRET` bearer token, except `/health`, `/cron/cleanup` (checked against `CRON_SECRET`) and `/gmail-webhook` (checked against `GMAIL_WEBHOOK_SECRET` and the Pub/Sub token). The frontend calls the backend server-side.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Health check |
| POST | `/extract-receipt` | Extract a receipt from an uploaded image or PDF |
| POST | `/receipt-jobs` | Start a background import |
| POST | `/receipt-jobs/{job_id}/process` | Process a queued import |
| GET | `/pending-receipts` | Imports waiting for review |
| DELETE | `/pending-receipts/{receipt_id}` | Dismiss a pending import |
| GET / POST | `/receipts` | List / save receipts |
| DELETE | `/receipts/{receipt_id}` | Delete a receipt |
| GET / POST | `/account` | Read / update budget and salary day |
| GET | `/forecast` | 12-month forecast (cached per user per day) |
| GET | `/cron/cleanup` | Daily retention job (requires `CRON_SECRET`) |
| POST | `/gmail-webhook` | Pub/Sub push endpoint for forwarded e-mails |

## Running locally

Requirements: Node.js 20+, Python 3.11+, a Firebase project with Firestore, and a Google OAuth client.

### Backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# put firebase-credentials.json in backend/ and create backend/app/.env (see below)
uvicorn app.main:app --reload --port 8000
```

### Frontend

```bash
cd frontend
npm install
# create frontend/.env.local (see below)
npm run dev
```

Open http://localhost:3000.

### Forecast Space

Create a Gradio Space on Hugging Face (ZeroGPU) from `forecast-space/app.py` and `forecast-space/requirements.txt`, following `forecast-space/SETUP.md`, then set `FORECAST_SPACE` to its name. Without it, the backend uses the historical-mean forecast.

## Environment variables

Never commit secrets: `.env` files and `firebase-credentials.json` are git-ignored.

**Backend** (`backend/app/.env` locally, Vercel environment variables in production)

| Variable | Purpose |
|---|---|
| `BACKEND_API_SECRET` | Shared secret the frontend sends as a bearer token |
| `FIREBASE_CREDENTIALS_PATH` / `FIREBASE_CREDENTIALS_JSON` | Service account file path (local) or JSON (production) |
| `OCR_SPACE` | Hugging Face Space for PaddleOCR-VL |
| `FORECAST_SPACE` | Hugging Face Space for the forecast models |
| `HF_TOKEN` | Hugging Face read token (uses your own ZeroGPU quota) |
| `CRON_SECRET` | Secret Vercel Cron sends to `/cron/cleanup` |
| `FRONTEND_ORIGINS` | Allowed CORS origins (local development) |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `GMAIL_WEBHOOK_URL`, `GMAIL_WEBHOOK_SECRET` | E-mail import |

**Frontend** (`frontend/.env.local`)

| Variable | Purpose |
|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | Google OAuth sign-in |
| `AUTH_SESSION_SECRET` | Signs the session cookie |
| `ALLOWED_EMAILS` | Optional comma-separated sign-in allowlist |
| `BACKEND_API_SECRET` | Same value as the backend |
| `RECEIPT_EXTRACTOR_API_URL` | Backend extract endpoint, e.g. `http://localhost:8000/extract-receipt` |
| `NEXT_PUBLIC_APP_URL` | Public URL of the app |
| `USE_FAKE_DATA` | `true` serves sample data without a backend |

## Limitations

- Forecasting was evaluated on one public account; receipt extraction has no labelled accuracy test set yet.
- E-mail import is not yet working in the deployed system.
- Automatic categorisation, alerts and reminders, and bill splitting are not implemented. The Budgets page is a placeholder; one monthly budget is set in Profile settings.

## Author

Mohammed Arshad Hannan. Final-year project, Design Workshop module.
