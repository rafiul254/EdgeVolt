"""Train the server-side XGBoost load-shedding predictor.

Chronological 70/15/15 split - NO shuffling (rolling-window rows leak
into their neighbours). Reports accuracy, precision, recall and PR-AUC
(outages are rare, so accuracy alone is misleading).

Run:   python ml/train_xgboost.py
Out:   ml/xgboost_model.joblib, ml/feature_names.joblib, ml/metrics.json
"""
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import (accuracy_score, average_precision_score,
                             classification_report, f1_score,
                             precision_score, recall_score)

from features_1min import build

ML = Path(__file__).resolve().parent
df = pd.read_csv(ML / "data" / "synthetic_1min.csv", parse_dates=["ts"], index_col="ts")
X, y = build(df)

a, b = int(len(X) * .70), int(len(X) * .85)          # chronological split
Xtr, ytr, Xva, yva, Xte, yte = X[:a], y[:a], X[a:b], y[a:b], X[b:], y[b:]

m = xgb.XGBClassifier(
    n_estimators=400, max_depth=5, learning_rate=0.05,
    subsample=0.8, colsample_bytree=0.8,
    scale_pos_weight=(ytr == 0).sum() / max(1, (ytr == 1).sum()),
    eval_metric="aucpr", early_stopping_rounds=30,
)
m.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)

# ---- decision threshold tuned on the validation set (max F1) ----
pv = m.predict_proba(Xva)[:, 1]
ths = np.linspace(0.05, 0.95, 181)
f1s = [f1_score(yva, (pv > t).astype(int), zero_division=0) for t in ths]
best_th = float(ths[int(np.argmax(f1s))])

p = m.predict_proba(Xte)[:, 1]
pred = (p > best_th).astype(int)
acc = accuracy_score(yte, pred)
prauc = average_precision_score(yte, p)
prec = precision_score(yte, pred, zero_division=0)
rec = recall_score(yte, pred, zero_division=0)

# ---- second operating point: fixed 0.5 threshold (for comparison) ----
pred50 = (p > 0.5).astype(int)
acc50 = accuracy_score(yte, pred50)
prec50 = precision_score(yte, pred50, zero_division=0)
rec50 = recall_score(yte, pred50, zero_division=0)

print(f"rows={len(X)}  train={a}  val={b - a}  test={len(Xte)}  "
      f"positives_train={int(ytr.sum())} ({ytr.mean():.2%})")
print(f"tuned threshold={best_th:.2f}")
print(f"@tuned : Accuracy: {acc:.4f}  PR-AUC: {prauc:.4f}  "
      f"Precision: {prec:.4f}  Recall: {rec:.4f}")
print(f"@0.500 : Accuracy: {acc50:.4f}  Precision: {prec50:.4f}  Recall: {rec50:.4f}")
print(classification_report(yte, pred, digits=3))

joblib.dump(m, ML / "xgboost_model.joblib")
joblib.dump(list(X.columns), ML / "feature_names.joblib")
(ML / "metrics.json").write_text(json.dumps({
    "rows": int(len(X)), "train": a, "val": b - a, "test": int(len(Xte)),
    "test_positives": int(yte.sum()),
    "positives_train": int(ytr.sum()), "positive_rate_train": round(float(ytr.mean()), 5),
    "threshold": best_th,
    "accuracy": round(float(acc), 4), "prauc": round(float(prauc), 4),
    "precision": round(float(prec), 4), "recall": round(float(rec), 4),
    "acc_at_050": round(float(acc50), 4),
    "precision_at_050": round(float(prec50), 4),
    "recall_at_050": round(float(rec50), 4),
    "best_iteration": int(getattr(m, "best_iteration", 0) or 0),
}, indent=2))
(ML / "deploy_config.json").write_text(json.dumps({"threshold": best_th}, indent=2))
print("saved: xgboost_model.joblib, feature_names.joblib, metrics.json, deploy_config.json")
