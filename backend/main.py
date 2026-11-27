"""EdgeVolt REST API (FastAPI).

Endpoints: /health  /nodes  /latest/{node}  /history/{node}
           /predict/{node}  /cost/{node}

If InfluxDB is empty or unreachable, every endpoint transparently falls
back to the synthetic benchmark CSV so the whole stack can be demoed
without hardware — responses then carry "source": "synthetic-demo".

Run:  uvicorn backend.main:app --host 0.0.0.0 --port 8000
"""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from influxdb_client import InfluxDBClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))
from features_1min import build  # noqa: E402

INFLUX_URL    = os.getenv("INFLUX_URL", "http://localhost:8086")
INFLUX_TOKEN  = os.getenv("INFLUX_TOKEN", "edgevolt-token-123456")
INFLUX_ORG    = os.getenv("INFLUX_ORG", "edgevolt")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "edgevolt")

MODEL_PATH    = ROOT / "ml" / "xgboost_model.joblib"
FEATURES_PATH = ROOT / "ml" / "feature_names.joblib"
CONFIG_PATH   = ROOT / "ml" / "deploy_config.json"
DEMO_CSV      = ROOT / "ml" / "data" / "synthetic_1min.csv"

app = FastAPI(title="EdgeVolt API", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

try:
    model = joblib.load(MODEL_PATH)
    feature_names = joblib.load(FEATURES_PATH)
except Exception:
    model, feature_names = None, None

try:
    import json
    THRESHOLD = float(json.loads(CONFIG_PATH.read_text())["threshold"])
except Exception:
    THRESHOLD = 0.5


# ------------------------------------------------------------------ data
def influx_frame(node: str, mins: int, end: Optional[datetime] = None):
    """`mins` minutes of data for one node from InfluxDB, or None.

    If `end` is given the window is anchored to that time (replay mode).
    """
    if end is None:
        rng = f' |> range(start: -{int(mins)}m)'
    else:
        rng = (f' |> range(start: time(v: "{(end - timedelta(minutes=mins)).isoformat()}"),'
               f' stop: time(v: "{end.isoformat()}"))')
    q = (f'from(bucket: "{INFLUX_BUCKET}")' + rng +
         f' |> filter(fn: (r) => r._measurement == "grid_reading" and r.node == "{node}")')
    try:
        with InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN,
                            org=INFLUX_ORG, timeout=3000) as c:
            dfs = c.query_api().query_data_frame(q)
        if isinstance(dfs, list):
            df = pd.concat(dfs, ignore_index=True) if dfs else None
        else:
            df = dfs
        if df is None or df.empty:
            return None
        out = (df.pivot_table(index="_time", columns="_field",
                              values="_value", aggfunc="mean").sort_index())
        out.index = pd.to_datetime(out.index, utc=True)
        return out
    except Exception:
        return None


def demo_frame(mins: int, end: Optional[datetime] = None):
    if not DEMO_CSV.exists():
        return None
    df = pd.read_csv(DEMO_CSV, parse_dates=["ts"], index_col="ts")
    df.index = df.index.tz_localize("UTC")
    if end is not None:  # anchor window to `end`
        end = pd.Timestamp(end)
        if end.tzinfo is None:
            end = end.tz_localize("UTC")
        df = df[df.index <= end]
    return df.tail(int(mins)).copy()


def get_frame(node: str, mins: int, end: Optional[datetime] = None):
    df = influx_frame(node, mins, end)
    if df is not None and len(df) >= 5:
        return df, "influxdb"
    df = demo_frame(mins, end)
    return (df, "synthetic-demo") if df is not None else (None, None)


def resample_1min(df: pd.DataFrame) -> pd.DataFrame:
    cols = [c for c in ("v_rms", "i_rms", "freq", "power_va", "temp", "hum")
            if c in df.columns]
    return df[cols].resample("1min").mean().ffill(limit=5)


# -------------------------------------------------------------- endpoints
@app.get("/health")
def health():
    db = "up"
    try:
        with InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN,
                            org=INFLUX_ORG, timeout=2000) as c:
            if not c.ping():
                db = "down (demo mode)"
    except Exception:
        db = "down (demo mode)"
    return {"status": "ok", "influxdb": db,
            "model": "loaded" if model is not None else "missing",
            "threshold": THRESHOLD,
            "demo_csv": DEMO_CSV.exists()}


@app.get("/nodes")
def nodes():
    q = ('from(bucket: "%s") |> range(start: -1d)'
         ' |> filter(fn: (r) => r._measurement == "grid_reading")'
         ' |> group(columns: ["node"]) |> distinct(column: "node")' % INFLUX_BUCKET)
    found = []
    try:
        with InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN,
                            org=INFLUX_ORG, timeout=3000) as c:
            dfs = c.query_api().query_data_frame(q)
        if isinstance(dfs, list):
            dfs = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        if not dfs.empty and "node" in dfs.columns:
            found = sorted(dfs["node"].dropna().unique().tolist())
    except Exception:
        pass
    if found:
        return {"nodes": found, "source": "influxdb"}
    return {"nodes": ["node1"], "source": "synthetic-demo"}


@app.get("/latest/{node}")
def latest(node: str):
    df, source = get_frame(node, 5)
    if df is None:
        raise HTTPException(503, "no data (InfluxDB down and demo CSV missing)")
    row = df.iloc[-1]
    return {"node": node, "source": source, "timestamp": str(df.index[-1]),
            **{k: (None if pd.isna(v) else round(float(v), 3))
               for k, v in row.items()}}


@app.get("/history/{node}")
def history(node: str, mins: int = Query(180, ge=10, le=1440)):
    df, source = get_frame(node, mins)
    if df is None:
        raise HTTPException(503, "no data (InfluxDB down and demo CSV missing)")
    d1 = resample_1min(df).dropna(how="all")
    return {"node": node, "source": source, "points": [
        {"ts": str(ts), **{k: (None if pd.isna(v) else round(float(v), 3))
                           for k, v in row.items()}}
        for ts, row in d1.iterrows()]}


@app.get("/predict/{node}")
def predict(node: str, mins: int = Query(120, ge=60, le=1440),
            at: Optional[str] = Query(None,
            description="ISO timestamp (UTC) to replay, e.g. 2026-10-30T20:50:00")):
    """P(load-shedding onset within the next 30 minutes).

    Fetches 120 minutes (not 20!) because the feature set needs a
    60-minute rolling window plus 30-minute lags. Optional `at` replays
    the prediction at a historical moment (demo / viva).
    """
    end = None
    if at:
        try:
            end = pd.Timestamp(at)
        except ValueError:
            raise HTTPException(400, f"bad timestamp: {at}")
    df, source = get_frame(node, mins, end)
    if df is None or len(df) < 35:
        raise HTTPException(409, "insufficient history before the requested time")
    if model is None:
        raise HTTPException(503, "model not trained — run ml/train_xgboost.py first")
    d1 = resample_1min(df)
    X, _ = build(d1)
    if len(X) == 0:
        raise HTTPException(409, "insufficient history for feature lags")
    x = X.iloc[[-1]].reindex(columns=feature_names)
    proba = float(model.predict_proba(x)[0, 1])
    v_now = float(d1["v_rms"].iloc[-1])
    level = 2 if v_now < 170 else (1 if v_now < 198 else 0)
    return {
        "node": node,
        "source": source,
        "timestamp": str(d1.index[-1]),
        "v_rms": round(v_now, 2),
        "probability_outage_30min": round(proba, 4),
        "alert": proba >= THRESHOLD,
        "threshold": THRESHOLD,
        "level": level,  # 0 normal, 1 sag/pre-outage, 2 outage (edge rules)
    }


@app.get("/cost/{node}")
def cost(node: str, tariff: float = Query(7.0, gt=0, le=50),
         mins: int = Query(1440, ge=60, le=1440)):
    """BDT economic impact of outages over the window.

    Outage minutes are counted from 1-minute resampled data (v < 180 V),
    not from raw 1 Hz samples.
    """
    df, source = get_frame(node, mins)
    if df is None:
        raise HTTPException(503, "no data (InfluxDB down and demo CSV missing)")
    d1 = resample_1min(df)
    outage_min = int((d1["v_rms"] < 180).sum())
    if "power_va" in d1:
        live = d1.loc[d1["power_va"] > 0, "power_va"]
    else:
        live = pd.Series(dtype=float)
    load_va = float(live.median()) if len(live) else 0.0
    energy_kwh = load_va / 1000.0 * outage_min / 60.0
    return {"node": node, "source": source,
            "window_min": int(len(d1)),
            "outage_min": outage_min,
            "avg_live_load_va": round(load_va, 1),
            "energy_not_served_kwh": round(energy_kwh, 3),
            "tariff_bdt_per_kwh": tariff,
            "estimated_loss_bdt": round(energy_kwh * tariff, 2)}
