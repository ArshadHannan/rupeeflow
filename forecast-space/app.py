"""RupeeFlow spending forecast Space.

Two endpoints, both called from the RupeeFlow backend with gradio_client:

/forecast_covariates  (primary) Chronos-2 with external factors.
    Client(space).predict(json.dumps(payload), api_name="/forecast_covariates")
    payload = {
        "target": [weekly totals, oldest first],
        "past_covariates": {"poya_days": [...], ...},     # one value per history week
        "future_covariates": {"poya_days": [...], ...},   # one value per forecast week
    }
    The horizon is the length of the future covariates.

/forecast  (fallback) Chronos-Bolt, no factors.
    Client(space).predict(json.dumps(history), horizon, api_name="/forecast")

Both return {"model", "p10", "p50", "p90"}: one value per forecast step.
"""

import json

import gradio as gr
import pandas as pd
import torch
from chronos import BaseChronosPipeline

try:  # Hugging Face ZeroGPU: a GPU is attached only while a @spaces.GPU function runs
    import spaces

    DEVICE = "cuda"
    gpu = spaces.GPU(duration=20)  # short duration = higher queue priority, less quota used
except ImportError:  # local run / CPU hardware
    DEVICE = "cpu"

    def gpu(fn):
        return fn

BOLT_MODEL_ID = "amazon/chronos-bolt-small"
CHRONOS2_MODEL_ID = "amazon/chronos-2"
QUANTILES = [0.1, 0.5, 0.9]
MIN_HISTORY = 7
MAX_HISTORY = 512
MAX_HORIZON = 400

bolt = BaseChronosPipeline.from_pretrained(BOLT_MODEL_ID, device_map=DEVICE, torch_dtype=torch.float32)
chronos2 = BaseChronosPipeline.from_pretrained(CHRONOS2_MODEL_ID, device_map=DEVICE)


def _result(model: str, rows: list[list[float]]) -> dict:
    """rows: [steps][3] quantiles; spending can't be negative."""
    return {
        "model": model,
        "p10": [round(max(0.0, r[0]), 2) for r in rows],
        "p50": [round(max(0.0, r[1]), 2) for r in rows],
        "p90": [round(max(0.0, r[2]), 2) for r in rows],
    }


@gpu
def forecast(history_json: str, horizon: float) -> dict:
    try:
        history = [float(v) for v in json.loads(history_json)]
    except (TypeError, ValueError):
        raise gr.Error("history must be a JSON list of numbers")
    if len(history) < MIN_HISTORY:
        raise gr.Error(f"history needs at least {MIN_HISTORY} values")
    horizon = int(horizon)
    if not 1 <= horizon <= MAX_HORIZON:
        raise gr.Error(f"horizon must be between 1 and {MAX_HORIZON}")

    context = torch.tensor(history[-MAX_HISTORY:], dtype=torch.float32)
    quantiles, _mean = bolt.predict_quantiles(context, prediction_length=horizon, quantile_levels=QUANTILES)
    return _result(BOLT_MODEL_ID, quantiles[0].float().cpu().tolist())


@gpu
def forecast_covariates(payload_json: str) -> dict:
    try:
        payload = json.loads(payload_json)
        target = [float(v) for v in payload["target"]][-MAX_HISTORY:]
        past = {k: [float(v) for v in vals][-len(target):] for k, vals in (payload.get("past_covariates") or {}).items()}
        future = {k: [float(v) for v in vals] for k, vals in (payload.get("future_covariates") or {}).items()}
    except (TypeError, ValueError, KeyError, AttributeError):
        raise gr.Error("payload must be JSON with target, past_covariates and future_covariates")

    if len(target) < MIN_HISTORY:
        raise gr.Error(f"target needs at least {MIN_HISTORY} values")
    if set(past) != set(future):
        raise gr.Error("past_covariates and future_covariates must have the same names")
    if any(len(v) != len(target) for v in past.values()):
        raise gr.Error("each past covariate needs one value per target value")
    horizon = len(next(iter(future.values()))) if future else int(payload.get("horizon", 0))
    if not 1 <= horizon <= MAX_HORIZON or any(len(v) != horizon for v in future.values()):
        raise gr.Error(f"future covariates must all have the same length (1-{MAX_HORIZON})")

    # Chronos-2 only needs a regular time index; a weekly grid stands in for the
    # real week-end dates (the factors already carry the calendar information).
    grid = pd.date_range(end="2030-12-29", periods=len(target) + horizon, freq="W-SUN")
    history = pd.DataFrame({"id": 0, "timestamp": grid[: len(target)], "target": target, **past})
    future_df = pd.DataFrame({"id": 0, "timestamp": grid[len(target):], **future})

    kwargs = dict(
        prediction_length=horizon,
        quantile_levels=QUANTILES,
        id_column="id",
        timestamp_column="timestamp",
        target="target",
    )
    if future:
        kwargs["future_df"] = future_df
    out = chronos2.predict_df(history, **kwargs).sort_values("timestamp")
    cols = sorted((c for c in out.columns if str(c) in {str(q) for q in QUANTILES}), key=lambda c: float(c))
    return _result(CHRONOS2_MODEL_ID, out[cols].to_numpy(dtype=float).tolist())


with gr.Blocks(title="RupeeFlow forecast") as demo:
    gr.Markdown("# RupeeFlow forecast\nChronos-2 with external factors (primary) and Chronos-Bolt (fallback).")
    with gr.Tab("Chronos-2 + factors"):
        payload_in = gr.Textbox(
            label="Payload (JSON)",
            lines=6,
            value=json.dumps({
                "target": [9800, 12400, 8700, 15100, 10200, 11800, 9400, 13300],
                "past_covariates": {"poya_days": [0, 1, 0, 0, 0, 1, 0, 0], "payday_week": [0, 0, 1, 0, 0, 0, 0, 1]},
                "future_covariates": {"poya_days": [0, 1, 0, 0], "payday_week": [0, 0, 0, 1]},
            }),
        )
        out2 = gr.JSON(label="Forecast")
        gr.Button("Forecast").click(forecast_covariates, inputs=payload_in, outputs=out2, api_name="forecast_covariates")
    with gr.Tab("Chronos-Bolt"):
        history_in = gr.Textbox(label="History (JSON list, oldest first)", value="[9800, 12400, 8700, 15100, 10200, 11800, 9400]")
        horizon_in = gr.Number(label="Horizon (steps)", value=8, precision=0)
        out1 = gr.JSON(label="Forecast")
        gr.Button("Forecast").click(forecast, inputs=[history_in, horizon_in], outputs=out1, api_name="forecast")

if __name__ == "__main__":
    demo.launch()
