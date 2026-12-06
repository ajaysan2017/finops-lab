"""Combine cross-validation folds into metrics, stable rankings and a few tables.
Usage: cv_summarise.py DATA_DIR CV_DIR OUT_DIR"""
import sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finlib as F

DATA, CV, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]); OUT.mkdir(parents=True, exist_ok=True)
primary = F.init(DATA)
files = sorted(CV.glob("cv_pred_fold*.csv"))
pred = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
print("folds:", sorted(pred.fold.unique()), "runs:", pred.run_id.nunique())
pred.drop(columns=["fold"]).to_csv(OUT / "cv_predictions_hourly.csv", index=False)
fold_of = pred.drop_duplicates("run_id").set_index("run_id").fold.to_dict()
met, day = F.metrics_from_predictions(pred.drop(columns=["fold"]))
met["fold"] = met.run_id.map(fold_of); day["fold"] = day.run_id.map(fold_of)
curve_of = primary.set_index("run_id").traffic_curve.to_dict(); met["curve"] = met.run_id.map(curve_of)
met.to_csv(OUT / "cv_metrics_per_run.csv", index=False); day.to_csv(OUT / "cv_day_by_day_per_run.csv", index=False)

T = met[met.resource == "total_usage_priced"]
LAB = {"ARIMA": "ARIMA + weekly blend", "weekly_seasonal": "weekly_rule"}
T = T.assign(model=T.model.replace(LAB))
order = T[T.horizon == 168].groupby("model").MAE.mean().sort_values().index.tolist()

# 1. headline table: MAE x1e-4 by horizon, all out-of-fold runs, with the standard error over runs
g = T.groupby(["model", "horizon"]).MAE
tab = (g.mean().unstack() * 1e4).loc[order]
se = (g.std().unstack() / np.sqrt(g.count().unstack())).loc[order] * 1e4
tab.round(2).to_csv(OUT / "cv_table_mae_by_horizon.csv"); se.round(2).to_csv(OUT / "cv_table_mae_se_by_horizon.csv")
print("\nMAE x1e-4 by horizon (all out-of-fold runs)"); print(tab.round(2).to_string())
print("\nstandard error over runs (x1e-4)"); print(se.round(2).to_string())

# 2. horizon-average MAE and sMAPE and MASE
avg = T.groupby("model").agg(MAE=("MAE", "mean"), sMAPE=("sMAPE_pct", "mean"), MASE=("MASE_daily", "mean")).loc[order]
avg["MAE"] *= 1e4
print("\nAverage over all horizons (MAE x1e-4, sMAPE %, MASE)"); print(avg.round(2).to_string())
avg.round(3).to_csv(OUT / "cv_table_average_over_horizons.csv")

# 3. fold-by-fold: does the ranking hold in every fold? (MAE averaged over horizons, x1e-4)
fo = (T.groupby(["model", "fold"]).MAE.mean().unstack() * 1e4).loc[order]
print("\nMAE x1e-4 by fold (each fold = 6 held-out curves)"); print(fo.round(2).to_string())
rk = fo.rank(); rk["mean_rank"] = rk.mean(axis=1); rk["best_in_folds"] = (rk.drop(columns="mean_rank") == 1).sum(axis=1)
print("\nrank within each fold (1 = best)"); print(rk.round(1).to_string())
fo.round(3).to_csv(OUT / "cv_table_mae_by_fold.csv"); rk.round(2).to_csv(OUT / "cv_table_rank_by_fold.csv")

# 4. cluster bootstrap by curve: difference to the weekly rule (negative = better than the weekly rule)
rng = np.random.default_rng(0)
pw = T.groupby(["curve", "model"]).MAE.mean().unstack()           # mean over horizons and runs of the curve
curves = pw.index.to_numpy(); rows = []
for m in [c for c in pw.columns if c != "weekly_rule"]:
    d = (pw[m] - pw["weekly_rule"]).to_numpy()
    boot = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(5000)]
    rows.append({"model": m, "mean_diff_x1e-4": d.mean() * 1e4, "ci_low_x1e-4": np.percentile(boot, 2.5) * 1e4,
                 "ci_high_x1e-4": np.percentile(boot, 97.5) * 1e4, "better_on_curves": int((d < 0).sum()), "curves": len(d)})
bs = pd.DataFrame(rows).sort_values("mean_diff_x1e-4")
bs["clear_difference"] = (bs["ci_low_x1e-4"] > 0) | (bs["ci_high_x1e-4"] < 0)
print("\nDifference to the weekly rule (MAE x1e-4, averaged over horizons; resampling the 36 curves)"); print(bs.round(2).to_string(index=False))
bs.round(3).to_csv(OUT / "cv_table_difference_to_weekly_rule.csv", index=False)

# 5. by traffic class at 1 and 7 days, and by cost type at 7 days
for h in (24, 168):
    c = (T[T.horizon == h].groupby(["model", "traffic_class"]).MAE.mean().unstack()[["steady", "mid", "volatile"]] * 1e4).loc[order]
    print(f"\nMAE x1e-4 by traffic class, horizon {h}"); print(c.round(2).to_string()); c.round(3).to_csv(OUT / f"cv_table_by_class_h{h}.csv")
R = met[(met.horizon == 168) & met.resource.isin(F.MODEL_RESOURCES)]
R = R.assign(model=R.model.replace(LAB))
r = (R.groupby(["model", "resource"]).MAE.mean().unstack() * 1e5).loc[order]
print("\nMAE x1e-5 by cost type at 7 days"); print(r.round(2).to_string()); r.round(3).to_csv(OUT / "cv_table_by_resource_h168.csv")
