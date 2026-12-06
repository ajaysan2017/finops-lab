"""Run SARIMA and Auto-ARIMA on the friend's split, same protocol as the notebook:
settings fixed/tuned on the 6 training validation curves, then scored once on the 12 test runs."""
import sys, json, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finlib as F

DATA = Path(sys.argv[1]); PKG_OUT = Path(sys.argv[2]); OUT = Path(sys.argv[3]); OUT.mkdir(parents=True, exist_ok=True)
primary = F.init(DATA)
manifest = pd.read_csv(PKG_OUT / "split_manifest.csv")
val_ids = manifest[manifest.role == "training_validation_curve"].run_id.tolist()
test_ids = manifest[manifest.role == "final_test_once"].run_id.tolist()
assert len(val_ids) == 12 and len(test_ids) == 12

t0 = time.time(); val_rows = []
# SARIMA has one fixed setting; Auto-ARIMA has nothing to tune (it searches on each series), so only SARIMA is scored on validation.
s = F.score_val_config("SARIMA", F.SARIMA_CFG, val_ids)
val_rows.append({"model": "SARIMA", "setting": json.dumps(F.SARIMA_CFG, sort_keys=True, default=str), "validation_mean_MAE": s})
val_rows.append({"model": "AutoARIMA", "setting": "per-series search, nothing tuned on validation", "validation_mean_MAE": float("nan")})
print("SARIMA validation MAE", s, "elapsed %.0fs" % (time.time() - t0), flush=True)
pd.DataFrame(val_rows).to_csv(OUT / "sarima_auto_validation_scores.csv", index=False)

settings = {"SARIMA": F.SARIMA_CFG, "AutoARIMA": {"m": 24, "seasonal": True, "weekly_blend": 0.0}}
rows = []
for i, rid in enumerate(test_ids):
    rows += F.predict_run(rid, ["SARIMA", "AutoARIMA"], settings, phase="test")
    print("test run", i + 1, "/ 12 elapsed %.0fs" % (time.time() - t0), flush=True)
pred = pd.DataFrame(rows); pred.to_csv(OUT / "test_predictions_hourly_sarima_auto.csv", index=False)
m, d = F.metrics_from_predictions(pred)
m.to_csv(OUT / "test_metrics_per_run_sarima_auto.csv", index=False)
d.to_csv(OUT / "test_day_by_day_per_run_sarima_auto.csv", index=False)
pd.DataFrame(F.fit_failures).to_csv(OUT / "sarima_auto_fit_failures.csv", index=False)
print("fit failures:", len(F.fit_failures), "| done %.0fs" % (time.time() - t0))
