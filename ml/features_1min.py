"""Feature engineering for 1-minute resolution grid data.

build(df) -> (X, y)
  X : rolling statistics / derivatives / lags / cyclical time encodings
  y : 1 if a load-shedding event STARTS within the next 30 minutes

Design notes (leakage prevention):
  * Rows already inside an outage are EXCLUDED - the model must learn
    "will it go out", not "is it out".
  * Windows and lags are in MINUTES (1 row = 1 minute), matching the
    30-minute prediction horizon of the proposal.
"""
import numpy as np
import pandas as pd

HORIZON = 30  # minutes


def build(df: pd.DataFrame, horizon: int = HORIZON):
    o = pd.DataFrame(index=df.index)
    for c in ("v_rms", "i_rms", "freq"):
        for w in (5, 15, 60):                                   # minutes
            r = df[c].rolling(w)
            o[f"{c}_mean{w}"] = r.mean()
            o[f"{c}_std{w}"] = r.std()
            o[f"{c}_min{w}"] = r.min()
            o[f"{c}_max{w}"] = r.max()
        o[f"{c}_d1"] = df[c].diff()
        o[f"{c}_d2"] = df[c].diff().diff()
        for lag in (1, 5, 10, 15, 30):                          # minutes
            o[f"{c}_lag{lag}"] = df[c].shift(lag)
    o["temp"], o["hum"] = df["temp"], df["hum"]

    h = df.index.hour + df.index.minute / 60
    o["hour_sin"] = np.sin(2 * np.pi * h / 24)
    o["hour_cos"] = np.cos(2 * np.pi * h / 24)
    o["dow_sin"] = np.sin(2 * np.pi * df.index.dayofweek / 7)
    o["dow_cos"] = np.cos(2 * np.pi * df.index.dayofweek / 7)

    out = df["v_rms"] < 180
    start = (out & ~out.shift(fill_value=False)).astype(int)
    y = (start[::-1].rolling(horizon, min_periods=1).sum()[::-1]
         .shift(-1).gt(0).astype(int))
    keep = ~out                        # never train on in-outage rows
    X = o[keep].dropna()
    return X, y[X.index]
