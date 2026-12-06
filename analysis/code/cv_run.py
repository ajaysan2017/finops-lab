"""Grouped cross-validation by traffic curve. 36 curves -> 6 folds (2 curves per class in each fold).
For each fold: tune ETS/ARIMA/Prophet/XGBoost on inner validation curves taken from the fold's training curves
(same rule as the notebook: 2 curves per class with the lowest seeds), refit, then forecast week 2 of every
run in the held-out curves. SARIMA uses its fixed order, Auto-ARIMA its full search. GRU is not cross-validated.
Usage: cv_run.py DATA_DIR OUT_DIR FOLDS(comma list)"""
import sys, json, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finlib as F

DATA = Path(sys.argv[1]); OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
FOLDS = [int(x) for x in sys.argv[3].split(",")]
NFOLDS = 6
primary = F.init(DATA)

curves = (primary.groupby("traffic_curve").agg(traffic_class=("traffic_class", "first"), seed=("seed", "min"),
                                               n_runs=("run_id", "size")).reset_index()
          .sort_values(["traffic_class", "seed", "traffic_curve"]))
curves["fold"] = curves.groupby("traffic_class").cumcount() % NFOLDS
assert curves.traffic_curve.nunique() == 36 and (curves.groupby("fold").size() == 6).all()
curves.to_csv(OUT / "cv_fold_manifest.csv", index=False)
fold_of = curves.set_index("traffic_curve").fold.to_dict()
primary["fold"] = primary.traffic_curve.map(fold_of)

MODELS = ["last_value", "daily_seasonal", "weekly_seasonal", "mean_24h", "ETS", "ARIMA", "SARIMA", "AutoARIMA", "Prophet", "XGBoost"]
t0 = time.time()
for k in FOLDS:
    F.fit_failures.clear()
    test_meta = primary[primary.fold == k]; train_meta = primary[primary.fold != k]
    val_curves = set()
    for cls, g in train_meta.groupby("traffic_class"):
        val_curves.update(g[["traffic_curve", "seed"]].drop_duplicates().sort_values(["seed", "traffic_curve"]).head(2).traffic_curve)
    val_ids = train_meta[train_meta.traffic_curve.isin(val_curves)].run_id.tolist()
    fit_ids = train_meta[~train_meta.traffic_curve.isin(val_curves)].run_id.tolist()
    assert not set(train_meta.traffic_curve) & set(test_meta.traffic_curve)
    tuning_rows = []; settings = {}
    for name in ["ETS", "ARIMA", "Prophet"]:
        settings[name] = F.tune(name, val_ids, tuning_rows)
        print("fold", k, name, "selected", settings[name], "elapsed %.0fs" % (time.time() - t0), flush=True)
    settings["SARIMA"] = F.SARIMA_CFG
    settings["AutoARIMA"] = {"m": 24, "seasonal": True, "weekly_blend": 0.0}
    settings["XGBoost"] = F.tune_xgb(fit_ids, val_ids, n_jobs=1, tuning_rows=tuning_rows)
    print("fold", k, "XGBoost selected", settings["XGBoost"], "elapsed %.0fs" % (time.time() - t0), flush=True)
    xgb_models = {res: F.fit_xgb(train_meta.run_id.tolist(), settings["XGBoost"], res, n_jobs=1) for res in F.MODEL_RESOURCES}
    rows = []
    for rid in test_meta.run_id:
        rows += F.predict_run(rid, MODELS, settings, xgb_models, phase="cv_test")
    pred = pd.DataFrame(rows); pred.insert(0, "fold", k)
    pred.to_csv(OUT / ("cv_pred_fold%d.csv" % k), index=False)
    (OUT / ("cv_settings_fold%d.json" % k)).write_text(json.dumps(settings, indent=1, default=str))
    pd.DataFrame(tuning_rows).assign(fold=k).to_csv(OUT / ("cv_tuning_fold%d.csv" % k), index=False)
    pd.DataFrame(F.fit_failures).to_csv(OUT / ("cv_failures_fold%d.csv" % k), index=False)
    print("fold", k, "DONE: test runs", len(test_meta), "failures", len(F.fit_failures), "elapsed %.0fs" % (time.time() - t0), flush=True)
