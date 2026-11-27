"""Train the cloud XGBoost load-shedding predictor (30-min horizon).
   python -m ml.train --days 14 --tune 0      (quick)     |   --tune 20 (Bayesian/TPE tuning with Optuna)
Validation = StratifiedGroupKFold by (node, day) -> no leakage between neighbouring samples.
Final test  = last 20 % of days of every node (temporal hold-out, never seen in training/tuning).
Serving uses the 5 fold-models as an ensemble: mean = probability, spread = uncertainty band.
"""
import argparse, json, time
from pathlib import Path
import numpy as np, pandas as pd, xgboost as xgb
from sklearn.metrics import accuracy_score, balanced_accuracy_score, precision_recall_fscore_support, roc_auc_score, confusion_matrix
from sklearn.model_selection import StratifiedGroupKFold
from ml.features import build_features, FEATURE_NAMES, RAW
from ml.synth import make_dataset

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
BASE = dict(n_estimators=400, max_depth=6, learning_rate=0.08, subsample=0.8, colsample_bytree=0.8,
            min_child_weight=3, tree_method="hist", n_jobs=-1, eval_metric="logloss")


def build_xy(df, days):
    X, y, g, test = [], [], [], []
    for node, d in df.groupby("node", sort=False):
        f = build_features(d[RAW])
        keep = (~d["outage"].values) & f["voltage_lag_30m"].notna().values   # drop outage rows + warm-up rows
        dayno = np.asarray((d.index - d.index[0]).days)
        X.append(f[keep]); y.append(d["label"].values[keep])
        g.append(np.array([f"{node}_{k}" for k in dayno[keep]])); test.append(dayno[keep] >= int(days * 0.8))
    return pd.concat(X), np.concatenate(y), np.concatenate(g), np.concatenate(test)


def tune(X, y, g, n_trials):
    import optuna
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    cv = list(StratifiedGroupKFold(3, shuffle=True, random_state=1).split(X, y, g))
    def obj(tr):
        p = dict(BASE, n_estimators=200, max_depth=tr.suggest_int("max_depth", 3, 9),
                 learning_rate=tr.suggest_float("learning_rate", 0.03, 0.3, log=True),
                 min_child_weight=tr.suggest_int("min_child_weight", 1, 10),
                 subsample=tr.suggest_float("subsample", 0.6, 1.0), colsample_bytree=tr.suggest_float("colsample_bytree", 0.5, 1.0))
        s = []
        for a, b in cv:
            m = xgb.XGBClassifier(**p).fit(X.iloc[a], y[a]); s.append(roc_auc_score(y[b], m.predict_proba(X.iloc[b])[:, 1]))
        return float(np.mean(s))
    st = optuna.create_study(direction="maximize"); st.optimize(obj, n_trials=n_trials)
    print("best AUC", round(st.best_value, 4), st.best_params)
    return st.best_params


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--days", type=int, default=14); ap.add_argument("--tune", type=int, default=0)
    a = ap.parse_args(); t0 = time.time(); MODELS.mkdir(exist_ok=True)
    df = make_dataset(a.days)
    X, y, g, is_test = build_xy(df, a.days)
    Xtr, ytr, gtr, Xte, yte = X[~is_test], y[~is_test], g[~is_test], X[is_test], y[is_test]
    print(f"rows train={len(Xtr):,} test={len(Xte):,} features={X.shape[1]} positive rate={y.mean():.3f}")
    params = dict(BASE)
    if a.tune:
        params.update(tune(Xtr, ytr, gtr, a.tune))
    oof, fold_models = np.zeros(len(Xtr)), []
    for k, (tr, va) in enumerate(StratifiedGroupKFold(5, shuffle=True, random_state=0).split(Xtr, ytr, gtr)):
        m = xgb.XGBClassifier(**params, early_stopping_rounds=30).fit(Xtr.iloc[tr], ytr[tr], eval_set=[(Xtr.iloc[va], ytr[va])], verbose=False)
        oof[va] = m.predict_proba(Xtr.iloc[va])[:, 1]; m.save_model(MODELS / f"xgb_fold{k}.json"); fold_models.append(m)
        print(f"fold{k} acc@0.5={accuracy_score(ytr[va], oof[va] > .5):.4f} auc={roc_auc_score(ytr[va], oof[va]):.4f}")
    ths = np.arange(0.10, 0.90, 0.02)                      # decision threshold chosen on OOF data only (imbalanced classes!)
    thr = float(ths[int(np.argmax([precision_recall_fscore_support(ytr, oof > t_, average="binary", zero_division=0)[2] for t_ in ths]))])
    pr = np.mean([m.predict_proba(Xte)[:, 1] for m in fold_models], axis=0); yh = pr > thr
    p, r, f1, _ = precision_recall_fscore_support(yte, yh, average="binary", zero_division=0)
    res = dict(threshold=thr, always_no_baseline_accuracy=float(1 - yte.mean()), cv_accuracy=float(accuracy_score(ytr, oof > thr)), cv_auc=float(roc_auc_score(ytr, oof)),
               test_accuracy=float(accuracy_score(yte, yh)), test_balanced_accuracy=float(balanced_accuracy_score(yte, yh)),
               test_precision=float(p), test_recall=float(r), test_f1=float(f1), test_auc=float(roc_auc_score(yte, pr)),
               confusion=confusion_matrix(yte, yh).tolist(), positive_rate=float(y.mean()), n_features=int(X.shape[1]),
               params={k: v for k, v in params.items() if k != "eval_metric"},
               note="SYNTHETIC data: numbers reflect the simulator assumptions, not real-grid performance")
    (MODELS / "feature_names.json").write_text(json.dumps(FEATURE_NAMES))
    (MODELS / "metrics.json").write_text(json.dumps(res, indent=2))
    print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in res.items() if k != "params"}, indent=1))
    try:
        import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 2, figsize=(12, 4.5))
        imp = pd.Series(np.mean([m.feature_importances_ for m in fold_models], axis=0), index=FEATURE_NAMES).nlargest(15)[::-1]
        ax[0].barh(imp.index, imp.values); ax[0].set_title("XGBoost feature importance (top 15)")
        cm = np.array(res["confusion"]); ax[1].imshow(cm, cmap="Blues")
        for (i, j), v in np.ndenumerate(cm):
            ax[1].text(j, i, f"{v:,}", ha="center", va="center")
        ax[1].set_xticks([0, 1]); ax[1].set_yticks([0, 1]); ax[1].set_xlabel("predicted"); ax[1].set_ylabel("actual"); ax[1].set_title("Hold-out confusion matrix")
        plt.tight_layout(); plt.savefig(MODELS / "report.png", dpi=130)
    except Exception as e:
        print("plot skipped:", e)
    print(f"done in {time.time()-t0:.0f}s -> {MODELS}")


if __name__ == "__main__":
    main()
