"""Generate 60 days of 1-minute synthetic grid data with load-shedding events.

~70% of events carry a gradual voltage precursor (learnable), ~30% are
sudden (hard), which stops the model from scoring a fake 100%.

Run:   python ml/make_synthetic.py
Out:   ml/data/synthetic_1min.csv
"""
from pathlib import Path

import numpy as np
import pandas as pd

rng = np.random.default_rng(42)
OUT = Path(__file__).resolve().parent / "data" / "synthetic_1min.csv"

idx = pd.date_range("2026-09-01", periods=60 * 24 * 60, freq="1min")
n = len(idx)
h = idx.hour.values + idx.minute.values / 60

# ---- baseline grid + residential load ----
v = rng.normal(228, 2.5, n) - 8 * np.exp(-((h - 19.5) ** 2) / 6)    # evening dip
i = np.clip(2 + 1.5 * np.exp(-((h - 20) ** 2) / 8) + rng.normal(0, .3, n), .2, None)
f = rng.normal(50, .08, n)
t = 29 + 4 * np.sin((h - 15) / 24 * 2 * np.pi) + rng.normal(0, .3, n)
hm = 70 - 8 * np.sin((h - 15) / 24 * 2 * np.pi) + rng.normal(0, 1, n)

# ---- load-shedding events ----
events = []
for d in range(60):
    for _ in range(rng.integers(1, 4)):                     # 1-3 events/day
        hr = rng.choice([8, 11, 13, 17, 18, 19, 20, 21, 22],
                        p=[.05, .1, .1, .1, .15, .2, .2, .07, .03])
        s = d * 1440 + int(hr * 60 + rng.integers(0, 60))
        dur = int(rng.integers(30, 90))
        if s + dur >= n or any(abs(s - e0) < 150 for e0, _ in events):
            continue
        events.append((s, dur))
        if rng.random() < 0.7:                              # gradual precursor
            L = int(rng.integers(15, 35))
            k = np.arange(L)
            v[s - L:s] -= 12 * k / L + rng.normal(0, 1.5, L)
            f[s - L:s] -= 0.25 * k / L
            i[s - L:s] *= (1 + 0.15 * k / L)
            sag = int(rng.integers(3, 9))                   # deep sag before outage
            v[s - sag:s] = rng.uniform(182, 198, sag)       # 170-198 V sag band
            i[s - sag:s] *= 1.25
        v[s:s + dur] = rng.normal(5, 3, dur).clip(0)        # outage
        i[s:s + dur] = 0
        f[s:s + dur] = 0

df = pd.DataFrame({"ts": idx, "v_rms": v, "i_rms": i, "freq": f,
                   "temp": t, "hum": hm, "power_va": v * i}).set_index("ts")
OUT.parent.mkdir(parents=True, exist_ok=True)
df.to_csv(OUT)
print(f"saved {OUT}  rows={len(df)}  events={len(events)}")
