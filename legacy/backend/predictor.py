"""Loads the 5 XGBoost fold models (ensemble) and predicts load-shedding probability from a raw 10 s frame."""
import json
from pathlib import Path
import numpy as np, pandas as pd, xgboost as xgb
from ml.features import build_features, RAW

ROOT = Path(__file__).resolve().parents[1]
DHAKA_OFFSET = pd.Timedelta(hours=6)       # Bangladesh: UTC+6, no DST


def to_frame(rows):
    """rows: list of dict(ts=epoch_s, voltage=..., ...) -> 10 s grid in LOCAL time (carry-forward max 60 s)."""
    df = pd.DataFrame(rows)
    df.index = pd.to_datetime(df.pop("ts"), unit="s") + DHAKA_OFFSET
    return df[RAW].sort_index().resample("10s").mean().ffill(limit=6)


class Predictor:
    def __init__(self, model_dir=ROOT / "models"):
        self.models = []
        for p in sorted(Path(model_dir).glob("xgb_fold*.json")):
            m = xgb.XGBClassifier(); m.load_model(p); self.models.append(m)
        mp = Path(model_dir) / "metrics.json"
        self.threshold = json.loads(mp.read_text()).get("threshold", 0.5) if mp.exists() else 0.5
        self.ready = bool(self.models)

    def predict_grid(self, grid: pd.DataFrame) -> dict:
        """grid: 10 s regular frame, newest row last. Needs >=30 min history for all lags (otherwise 'warming_up')."""
        if not self.ready:
            return dict(status="no_model", prob=None)
        x = build_features(grid.dropna(how="all")).iloc[[-1]]
        mins = len(grid) * 10 / 60
        ps = np.array([m.predict_proba(x)[0, 1] for m in self.models])
        sd = float(ps.std(ddof=1)) if len(ps) > 1 else 0.0
        mean = float(ps.mean())
        return dict(status="ok" if mins >= 31 else "warming_up", prob=mean, low=max(0.0, mean - 1.96 * sd), high=min(1.0, mean + 1.96 * sd),
                    alarm=bool(mean >= self.threshold), threshold=self.threshold, history_min=round(mins, 1))

    def predict_rows(self, rows):
        return self.predict_grid(to_frame(rows[-260:]))     # last ~43 min at 10 s
