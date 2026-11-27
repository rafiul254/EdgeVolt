"""Shared temporal feature pipeline (exactly 85 features).
Used by training, the FastAPI backend and the dashboard so train/serve never drift apart.

Input : DataFrame on a regular STEP_S grid, DatetimeIndex (LOCAL time, Asia/Dhaka), columns = RAW
Output: DataFrame[float32] with FEATURE_NAMES columns
"""
import numpy as np
import pandas as pd

STEP_S = 10
RAW = ["voltage", "current", "pf", "freq", "power", "temp", "hum"]          # 7
ROLL_SIGNALS = ["voltage", "current", "freq", "power", "pf"]                  # 5 x 3 windows x 4 stats = 60
WINDOWS_MIN = [1, 5, 15]
STATS = ["mean", "std", "min", "max"]
ROC_SIGNALS = ["voltage", "current", "freq"]                                  # velocity + acceleration = 6
LAG_SIGNALS = ["voltage", "freq"]                                             # 2 x 5 lags = 10
LAGS_MIN = [1, 5, 10, 15, 30]
# + hour_sin, hour_cos = 2  ->  7 + 60 + 6 + 2 + 10 = 85

FEATURE_NAMES = (
    RAW
    + [f"{c}_{s}_{w}m" for c in ROLL_SIGNALS for w in WINDOWS_MIN for s in STATS]
    + [f"{c}_{k}" for c in ROC_SIGNALS for k in ("roc", "acc")]
    + ["hour_sin", "hour_cos"]
    + [f"{c}_lag_{l}m" for c in LAG_SIGNALS for l in LAGS_MIN]
)
assert len(FEATURE_NAMES) == 85


def _n(minutes, step_s):
    return max(1, int(round(minutes * 60 / step_s)))


def build_features(df: pd.DataFrame, step_s: int = STEP_S) -> pd.DataFrame:
    idx = df.index
    cols = {c: df[c] for c in RAW}
    for c in ROLL_SIGNALS:
        for w in WINDOWS_MIN:
            n = _n(w, step_s)
            r = df[c].rolling(n, min_periods=max(2, n // 2))
            cols[f"{c}_mean_{w}m"] = r.mean()
            cols[f"{c}_std_{w}m"] = r.std()
            cols[f"{c}_min_{w}m"] = r.min()
            cols[f"{c}_max_{w}m"] = r.max()
    k = _n(1, step_s)
    for c in ROC_SIGNALS:
        roc = df[c].diff(k)                    # change per minute  (velocity)
        cols[f"{c}_roc"] = roc
        cols[f"{c}_acc"] = roc.diff(k)         # change of velocity (acceleration)
    hour = np.asarray(idx.hour + idx.minute / 60 + idx.second / 3600)
    cols["hour_sin"] = pd.Series(np.sin(2 * np.pi * hour / 24), index=idx)
    cols["hour_cos"] = pd.Series(np.cos(2 * np.pi * hour / 24), index=idx)
    for c in LAG_SIGNALS:
        for l in LAGS_MIN:
            cols[f"{c}_lag_{l}m"] = df[c].shift(_n(l, step_s))
    return pd.DataFrame(cols, index=idx)[FEATURE_NAMES].astype("float32")
