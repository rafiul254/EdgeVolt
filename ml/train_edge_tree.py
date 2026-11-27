"""Train the depth-3 edge decision tree (firmware-deployable rules).

Features are exactly the three quantities the ESP32 computes from its
60-sample (1-minute) ring buffer: instantaneous RMS voltage, the
1-minute mean, and the 1-minute voltage change. The printed thresholds
are pasted into firmware/src/main.cpp (struct EdgeTree).

Run:   python ml/train_edge_tree.py
Out:   ml/edge_tree.txt
"""
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.tree import DecisionTreeClassifier, export_text

ML = Path(__file__).resolve().parent
df = pd.read_csv(ML / "data" / "synthetic_1min.csv", parse_dates=["ts"], index_col="ts")

fe = pd.DataFrame({
    "v_now":      df["v_rms"],
    "v_avg_1min": df["v_rms"].rolling(2, min_periods=1).mean(),
    "dv_1min":    df["v_rms"].diff(),
})
# 0 = normal, 1 = sag / pre-outage, 2 = outage
y = np.where(df["v_rms"] < 170, 2, np.where(df["v_rms"] < 198, 1, 0))
mask = fe.notna().all(axis=1)

t = DecisionTreeClassifier(max_depth=3, class_weight="balanced")
t.fit(fe[mask], y[mask])

txt = export_text(t, feature_names=list(fe.columns))
print(txt)
print(f"train accuracy: {t.score(fe[mask], y[mask]):.4f}")
(ML / "edge_tree.txt").write_text(txt + f"\ntrain accuracy: {t.score(fe[mask], y[mask]):.4f}\n")
print("saved: edge_tree.txt")
