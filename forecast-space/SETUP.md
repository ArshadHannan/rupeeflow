# Forecast Space setup (Hugging Face)

1. huggingface.co → New Space → SDK: **Gradio**, template: **Blank**,
   hardware: **ZeroGPU (free)**.
   Keep the README.md that Hugging Face generates (it holds the Space config).
2. Files → Add file → Upload `app.py` and `requirements.txt` from this folder.
3. Wait for the build (installs Chronos + downloads the model, a few minutes).
4. Test in the Space UI with the sample input on both tabs:
   - **Chronos-2 + factors** (`/forecast_covariates`, primary): weekly totals
     plus per-week factors (poya_days, festive_days, payday_week).
   - **Chronos-Bolt** (`/forecast`, fallback): weekly totals only.
   The backend calls Chronos-2 first, Bolt if Chronos-2 errors, and the
   baseline if the Space is unreachable or slow.

Updating an existing Space: upload the new `app.py` and `requirements.txt`
over the old ones (Files → Add file → Upload, commit). The rebuild downloads
Chronos-2 (~480 MB) as well. Until it is live, the backend keeps working on
Chronos-Bolt (fallback reason "Chronos-2 unavailable").
5. Backend env (`backend/app/.env` locally, Vercel env vars in production):
   `FORECAST_SPACE=ArshadHannan/rupeeflow-forecast`
   `HF_TOKEN=<read token>` — recommended on ZeroGPU: GPU time is billed to the
   caller's daily quota, and calls with your token use your account's quota
   instead of the small anonymous one shared by Vercel's IPs. Required if the
   Space is private.

ZeroGPU notes:
- `@spaces.GPU(duration=20)` attaches a GPU only while a forecast runs (~1 s).
- If the daily GPU quota runs out, or the Space is asleep (cold start), the call
  fails or times out and the backend falls back to the baseline forecast.
  Forecasts are cached per user per day, so few calls are made.
