"""Spending forecast: up to the last 6 months of spending -> next 12 months.

Models, tried in order (all on the Hugging Face Space FORECAST_SPACE):
1. Chronos-2 with Sri Lankan calendar factors per week (Poya days, festive
   days, payday week). Best foundation model in the evaluation on real bank
   data (docs/forecasting-notes.md, entry 16).
2. Chronos-Bolt small, no factors (if Chronos-2 errors).
3. Mean-based baseline (Space not configured, asleep, failing or too slow,
   or history too short).

Models are fed WEEKLY totals (up to 26 weeks in, ~56 weeks out). 26 weeks of
context beat 13 in the real-data evaluation (docs/forecasting-notes.md, entry 16);
no forecast is shown below MIN_HISTORY_DAYS (13 weeks): with less history
Chronos-2 was less accurate than a plain average (entry 20). Daily input was tried first and
dropped: ~40% of days have no spending, so daily p10 was 0 (monthly p10 = 0)
and summed daily medians fell well below the real monthly total.
Weekly totals are rarely zero, and 56 weeks fits Chronos-Bolt's native
64-step horizon (no autoregressive roll-out).

Monthly ranges: the expected value (p50) is the sum of the weekly p50s (weeks
split across months by days). The spread is combined in QUADRATURE:
sqrt(sum of squared weekly spreads), treating weeks as independent. Adding the
weekly p10/p90 directly (the first version) made bands 2-3x too wide (97-99%
coverage vs an 80% target). Quadrature gave 80-86% in the evaluation notebook
(docs/forecasting-notes.md, entries 12-13). Chronos returns quantiles,
not samples, so exact monthly quantiles cannot be recovered.
"""

import calendar
import json
import math
import os
import statistics
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, datetime, timedelta

HISTORY_DAYS = 182  # 26 full weeks (about 6 months)
# No forecast below 13 weeks (91 days, ~3 months): at 4-8 weeks Chronos-2 was
# less accurate than a plain average (docs/forecasting-notes.md, entry 20), and
# 3 months matches the interim report. The baseline is only a backup when the
# Space is unavailable, never a stand-in for short history.
MIN_HISTORY_DAYS = 91
FORECAST_MONTHS = 12
DAILY_MONTHS = 3  # daily p50 is returned for the rest of this month + this many months (dashboard chart)
FORECAST_TIMEOUT_SECONDS = 60
CHRONOS2_MODEL = "amazon/chronos-2"
BOLT_MODEL = "amazon/chronos-bolt-small"
Z_90 = 1.2816  # z-score of the 90th percentile
MIN_PROFILE_WEEKS = 4  # weekday shaping of the dashboard line needs this much history
PROFILE_SHRINK = 0.2  # blend of the weekday profile with an even split

# ---- Sri Lankan calendar factors (known in advance, counted per week) ----
PAYDAY_DOM = 25  # default salary day when the user has not set one (typical in Sri Lanka)
FESTIVE_DAYS = {(4, 13), (4, 14), (12, 24), (12, 25), (12, 31), (1, 1)}  # Avurudu, Christmas, New Year
SYNODIC_MONTH = 29.530588853
REF_NEW_MOON = datetime(2000, 1, 6, 18, 14)  # UTC
SL_OFFSET = timedelta(hours=5, minutes=30)

# Fallback reasons caused by a temporary Space problem: such results are not
# cached, so the next visit retries the better model.
SPACE_UNAVAILABLE = "Chronos Space unavailable"
CHRONOS2_UNAVAILABLE = "Chronos-2 unavailable"
RETRYABLE_FALLBACKS = {SPACE_UNAVAILABLE, CHRONOS2_UNAVAILABLE}

_forecast_client = None


def is_chronos_configured() -> bool:
    return bool(os.getenv("FORECAST_SPACE"))


def _get_forecast_client():
    global _forecast_client
    if _forecast_client is None:
        from gradio_client import Client

        _forecast_client = Client(
            os.getenv("FORECAST_SPACE"),
            token=os.getenv("HF_TOKEN") or None,
        )
    return _forecast_client


def receipt_amount(receipt: dict) -> float:
    value = receipt.get("total_amount_value")
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(receipt.get("total_amount", "0")).replace(",", ""))
    except ValueError:
        return 0.0


def receipt_date(receipt: dict) -> date | None:
    try:
        return date.fromisoformat(str(receipt.get("created_at", ""))[:10])
    except ValueError:
        return None


def build_daily_history(
    receipts: list[dict], today: date, first_receipt: date | None
) -> list[float]:
    """Daily totals for up to the last 182 days (26 weeks), ending yesterday.

    Days before the user's first receipt are left out: they mean "no data",
    not "spent nothing", and would drag the forecast towards zero.
    """
    end = today - timedelta(days=1)
    start = end - timedelta(days=HISTORY_DAYS - 1)
    if first_receipt and first_receipt > start:
        start = first_receipt
    if start > end:
        return []

    totals: dict[date, float] = {}
    for receipt in receipts:
        day = receipt_date(receipt)
        if day and start <= day <= end:
            totals[day] = totals.get(day, 0.0) + receipt_amount(receipt)

    days = (end - start).days + 1
    return [round(totals.get(start + timedelta(days=i), 0.0), 2) for i in range(days)]


def to_weekly(daily: list[float]) -> list[float]:
    """Full 7-day totals ending yesterday (oldest partial week dropped)."""
    weeks = len(daily) // 7
    tail = daily[len(daily) - weeks * 7:]
    return [round(sum(tail[i * 7:(i + 1) * 7]), 2) for i in range(weeks)]


def forecast_months(today: date) -> list[tuple[str, int, int]]:
    """The next 12 full calendar months as (YYYY-MM, start offset, length).

    Offsets count days from tomorrow (offset 0 = the first forecast day).
    """
    tomorrow = today + timedelta(days=1)
    year, month = today.year, today.month
    months = []
    for _ in range(FORECAST_MONTHS):
        month += 1
        if month > 12:
            year, month = year + 1, 1
        first = date(year, month, 1)
        length = calendar.monthrange(year, month)[1]
        months.append((f"{year:04d}-{month:02d}", (first - tomorrow).days, length))
    return months


def poya_days_between(start: date, end: date) -> set[date]:
    """Full-moon (Poya) days in Sri Lanka time between start and end, inclusive.

    Astronomical mean full moon; the officially declared Poya can differ by
    about a day, which does not matter at weekly resolution.
    """
    origin = datetime(start.year, start.month, start.day)
    k = int((origin - REF_NEW_MOON).days / SYNODIC_MONTH) - 1
    out = set()
    while True:
        local = (REF_NEW_MOON + timedelta(days=(k + 0.5) * SYNODIC_MONTH) + SL_OFFSET).date()
        if local > end:
            return out
        if local >= start:
            out.add(local)
        k += 1


def is_payday(day: date, salary_day) -> bool:
    """Whether `day` is the user's payday.

    salary_day: 1-31 (a day past the month's end means its last day, e.g. 31 ->
    28 Feb), "last" (last working day: last weekday of the month), or None (the
    default, PAYDAY_DOM).
    """
    last = calendar.monthrange(day.year, day.month)[1]
    if salary_day == "last":
        payday = date(day.year, day.month, last)
        while payday.weekday() >= 5:  # Saturday / Sunday
            payday -= timedelta(days=1)
        return day == payday
    target = salary_day if isinstance(salary_day, int) and 1 <= salary_day <= 31 else PAYDAY_DOM
    return day.day == min(target, last)


def week_factors(week_ends: list[date], salary_day=None) -> dict[str, list[int]]:
    """Per-week factors for weeks ending on each date (the week = end-6 .. end).

    salary_day "none" (no regular salary) leaves the payday factor out entirely.
    """
    poya = poya_days_between(min(week_ends) - timedelta(days=6), max(week_ends))
    factors = {"poya_days": [], "festive_days": []}
    use_payday = salary_day != "none"
    if use_payday:
        factors["payday_week"] = []
    for end in week_ends:
        days = [end - timedelta(days=i) for i in range(7)]
        factors["poya_days"].append(sum(d in poya for d in days))
        factors["festive_days"].append(sum((d.month, d.day) in FESTIVE_DAYS for d in days))
        if use_payday:
            factors["payday_week"].append(int(any(is_payday(d, salary_day) for d in days)))
    return factors


def baseline_daily(history: list[float], horizon: int) -> dict[str, list[float]]:
    """Mean daily spend, flat across the horizon.

    Its spread is the daily standard deviation. It is converted to a monthly
    range in _monthly() via the sqrt-of-days rule, so it does not inflate the
    way summed daily quantiles do.
    """
    mean = statistics.fmean(history)
    return {"mean": [mean] * horizon, "std": statistics.pstdev(history)}


def _check_shape(result, horizon: int) -> dict:
    if isinstance(result, str):
        result = json.loads(result)
    if not all(len(result.get(k, [])) == horizon for k in ("p10", "p50", "p90")):
        raise ValueError("Forecast Space returned an unexpected shape")
    return result


def _chronos2_weekly(weekly: list[float], today: date, horizon: int, salary_day=None) -> dict[str, list[float]]:
    """Chronos-2 with calendar factors. Weekly history ends yesterday."""
    yesterday = today - timedelta(days=1)
    past_ends = [yesterday - timedelta(days=7 * (len(weekly) - 1 - i)) for i in range(len(weekly))]
    future_ends = [yesterday + timedelta(days=7 * (i + 1)) for i in range(horizon)]
    payload = {
        "target": weekly,
        "past_covariates": week_factors(past_ends, salary_day),
        "future_covariates": week_factors(future_ends, salary_day),
    }
    result = _get_forecast_client().predict(json.dumps(payload), api_name="/forecast_covariates")
    return _check_shape(result, horizon)


def _bolt_weekly(weekly: list[float], horizon: int) -> dict[str, list[float]]:
    result = _get_forecast_client().predict(json.dumps(weekly), horizon, api_name="/forecast")
    return _check_shape(result, horizon)


def _aggregate(pred: dict, model: str, offset: int, length: int) -> tuple[float, float, float]:
    """Expected value plus squared low/high spreads for days [offset, offset+length).

    Spreads are returned squared so periods can be combined in quadrature
    (a year = sqrt of the summed squared spreads of its months).
    """
    if model == "baseline":
        p50 = sum(pred["mean"][offset:offset + length])
        spread_sq = (Z_90 * pred["std"]) ** 2 * length  # daily std, independent days
        return p50, spread_sq, spread_sq
    p50 = lo_sq = hi_sq = 0.0
    for week in range(offset // 7, (offset + length - 1) // 7 + 1):
        days = min(offset + length, week * 7 + 7) - max(offset, week * 7)
        weight = days / 7  # share of this week inside the period
        p50 += weight * pred["p50"][week]
        lo_sq += (weight * (pred["p50"][week] - pred["p10"][week])) ** 2
        hi_sq += (weight * (pred["p90"][week] - pred["p50"][week])) ** 2
    return p50, lo_sq, hi_sq


def _range(p50: float, lo_sq: float, hi_sq: float) -> dict:
    return {
        "p10": round(max(0.0, p50 - math.sqrt(lo_sq))),
        "p50": round(p50),
        "p90": round(p50 + math.sqrt(hi_sq)),
    }


def _monthly(pred: dict, months: list[tuple[str, int, int]], model: str) -> tuple[list[dict], dict]:
    """Monthly ranges plus the 12-month total (spreads combined in quadrature)."""
    rows, total = [], [0.0, 0.0, 0.0]
    for key, offset, length in months:
        p50, lo_sq, hi_sq = _aggregate(pred, model, offset, length)
        rows.append({"month": key, **_range(p50, lo_sq, hi_sq)})
        total = [total[0] + p50, total[1] + lo_sq, total[2] + hi_sq]
    return rows, _range(*total)


def weekday_profile(history: list[float], today: date) -> list[float] | None:
    """Share of a typical week's spending that falls on each weekday (Mon=0 .. Sun=6).

    Learned from the daily history (which ends yesterday). Returns None, meaning
    "split weeks evenly", when there are fewer than MIN_PROFILE_WEEKS of history.
    The profile is shrunk slightly towards an even split (PROFILE_SHRINK), so a
    weekday with no spending in the history still gets a small share.
    """
    if len(history) < MIN_PROFILE_WEEKS * 7 or sum(history) <= 0:
        return None
    yesterday = today - timedelta(days=1)
    totals, counts = [0.0] * 7, [0] * 7
    for i, value in enumerate(history):
        weekday = (yesterday - timedelta(days=len(history) - 1 - i)).weekday()
        totals[weekday] += value
        counts[weekday] += 1
    means = [totals[w] / counts[w] if counts[w] else 0.0 for w in range(7)]
    week = sum(means)
    if week <= 0:
        return None
    return [(1 - PROFILE_SHRINK) * m / week + PROFILE_SHRINK / 7 for m in means]


def _daily_expected(
    pred: dict, model: str, today: date, days: int, profile: list[float] | None
) -> list[dict]:
    """Expected (p50) spend per day from tomorrow, for the dashboard's forecast line.

    The models forecast weekly totals. Each forecast week holds every weekday
    once, so it is split across its days by the user's weekday profile (or
    evenly without one). Weekly and monthly totals are unchanged; only the
    pattern inside the week is shaped. The daily values are a display of the
    weekly forecast, not daily forecasts.
    """
    tomorrow = today + timedelta(days=1)
    rows = []
    for offset in range(days):
        day = tomorrow + timedelta(days=offset)
        week_total = pred["mean"][offset] * 7 if model == "baseline" else pred["p50"][offset // 7]
        share = profile[day.weekday()] if profile else 1 / 7
        rows.append({"date": day.isoformat(), "p50": round(week_total * share, 2)})
    return rows


def build_forecast(receipts: list[dict], today: date | None = None, salary_day=None) -> dict:
    """Return the 12-month forecast for one user's receipts.

    salary_day (from the user's profile) sets the payday factor for Chronos-2.
    """
    today = today or date.today()
    dated = [d for d in (receipt_date(r) for r in receipts) if d]
    first_receipt = min(dated) if dated else None
    history = build_daily_history(receipts, today, first_receipt)

    base = {
        "history_days": len(history),
        "history_total": round(sum(history)),
        "min_history_days": MIN_HISTORY_DAYS,
    }
    if len(history) < MIN_HISTORY_DAYS or sum(history) <= 0:
        return {**base, "status": "insufficient_data", "model": None, "months": []}

    months = forecast_months(today)
    horizon = months[-1][1] + months[-1][2]
    weekly = to_weekly(history)

    model, fallback_reason = CHRONOS2_MODEL, None
    if not is_chronos_configured():
        model, fallback_reason = "baseline", "FORECAST_SPACE not configured"
    else:
        horizon_weeks = math.ceil(horizon / 7)
        deadline = datetime.now() + timedelta(seconds=FORECAST_TIMEOUT_SECONDS)
        try:
            pred = _run_with_timeout(lambda: _chronos2_weekly(weekly, today, horizon_weeks, salary_day), FORECAST_TIMEOUT_SECONDS)
        except FutureTimeout:
            # Same Space, so Bolt would time out too (asleep / GPU queue): go to the baseline.
            print("Chronos-2 forecast timed out, using baseline")
            model, fallback_reason = "baseline", SPACE_UNAVAILABLE
        except Exception as e:  # endpoint missing, bad response, model error...
            print(f"Chronos-2 forecast failed, trying Chronos-Bolt: {e}")
            remaining = (deadline - datetime.now()).total_seconds()
            try:
                if remaining < 5:
                    raise FutureTimeout()
                pred = _run_with_timeout(lambda: _bolt_weekly(weekly, horizon_weeks), remaining)
                model, fallback_reason = BOLT_MODEL, CHRONOS2_UNAVAILABLE
            except Exception as e2:  # Space asleep, rate limited, bad response...
                print(f"Chronos-Bolt forecast failed, using baseline: {e2!r}")
                model, fallback_reason = "baseline", SPACE_UNAVAILABLE

    if model == "baseline":
        pred = baseline_daily(history, horizon)

    rows, annual = _monthly(pred, months, model)
    profile = weekday_profile(history, today)
    daily_days = months[DAILY_MONTHS - 1][1] + months[DAILY_MONTHS - 1][2]
    return {
        **base,
        "status": "ok",
        "model": model,
        "fallback_reason": fallback_reason,
        "months": rows,
        "daily": _daily_expected(pred, model, today, daily_days, profile),
        "daily_shape": "weekday profile" if profile else "even",
        "annual": annual,
    }


def _run_with_timeout(fn, seconds: float):
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(fn).result(timeout=seconds)
    finally:
        pool.shutdown(wait=False)
