"""Phase B: static vs predictive budget guardrail, decided at hour 168 for every run, using OPA.
Usage: phaseB.py DATA_DIR CV_DIR OUT_DIR OPA_BINARY RESULTS_FORECASTER[,more]
Forecasts are the out-of-fold cross-validation forecasts (each run is forecast by models that never saw its curve)."""
import sys, json, subprocess
from pathlib import Path
import numpy as np, pandas as pd
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finlib as F

DATA, CV, OUT, OPA = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
HEADLINE = sys.argv[5].split(",") if len(sys.argv) > 5 else ["XGBoost", "weekly_seasonal"]
POLICY_DIR = Path(__file__).resolve().parent
OUT.mkdir(parents=True, exist_ok=True)

MARGINS = [0.95, 1.00, 1.02, 1.05, 1.10, 1.20]   # budget = margin x the typical estimate
STATIC_BIAS = [1.0, 1.1]                          # static estimate = typical estimate x bias

primary = F.init(DATA)
man = pd.read_csv(CV / "cv_fold_manifest.csv"); fold_of = man.set_index("traffic_curve").fold.to_dict()
primary["fold"] = primary.traffic_curve.map(fold_of)
primary["actual"] = [F.series_by_run[r]["total_usage_priced"][168:].sum() for r in primary.run_id]

files = sorted(CV.glob("cv_pred_fold*.csv"))
P = pd.concat([pd.read_csv(f) for f in files])
P = P[P.resource == "total_usage_priced"]
fc = P.groupby(["run_id", "model"]).forecast_usd.sum().unstack()
runs = primary[primary.run_id.isin(fc.index)].copy()
print("runs with forecasts:", len(runs), "of 48 | folds:", sorted(runs.fold.unique()))

# typical (pre-deployment) estimate: mean week-2 usage cost of the same app in OTHER folds
def typical(r):
    pool = primary[(primary.workload == r.workload) & (primary.fold != r.fold)]
    return pool.actual.mean()
runs["typical"] = runs.apply(typical, axis=1)

cases = []
for _, r in runs.iterrows():
    for m in MARGINS:
        budget = m * r.typical
        for b in STATIC_BIAS:
            cases.append({"id": f"{r.run_id}|{m}|static_x{b}", "run_id": r.run_id, "margin": m, "arm": f"static_x{b}",
                          "projected_cost": b * r.typical, "budget": budget})
        for model in fc.columns:
            cases.append({"id": f"{r.run_id}|{m}|pred_{model}", "run_id": r.run_id, "margin": m, "arm": f"predictive_{model}",
                          "projected_cost": float(fc.loc[r.run_id, model]), "budget": budget})
        cases.append({"id": f"{r.run_id}|{m}|oracle", "run_id": r.run_id, "margin": m, "arm": "oracle_perfect_forecast",
                      "projected_cost": float(r.actual), "budget": budget})

inp = {"cases": [{k: c[k] for k in ("id", "projected_cost", "budget")} for c in cases]}
(OUT / "opa_input.json").write_text(json.dumps(inp))
ut = subprocess.run([str(OPA), "test", str(POLICY_DIR / "finops_budget.rego"), str(POLICY_DIR / "finops_budget_test.rego"), "-v"],
                    capture_output=True, text=True)
(OUT / "opa_unit_tests.txt").write_text(ut.stdout + ut.stderr)
print(ut.stdout.strip().splitlines()[-1] if ut.stdout.strip() else ut.stderr)
res = subprocess.run([str(OPA), "eval", "-d", str(POLICY_DIR / "finops_budget.rego"), "-i", str(OUT / "opa_input.json"),
                      "data.finops.budget.decisions", "--format", "json"], capture_output=True, text=True, check=True)
dec = json.loads(res.stdout)["result"][0]["expressions"][0]["value"]

df = pd.DataFrame(cases)
df["decision"] = df.id.map(dec)
df = df.merge(runs[["run_id", "workload", "traffic_class", "actual", "typical"]], on="run_id")
df["overrun"] = df.actual > df.budget
df["stop"] = df.decision == "stop"
df["correct"] = df.stop == df.overrun
df["wrong_stop"] = df.stop & ~df.overrun
df["missed_overrun"] = ~df.stop & df.overrun
df["missed_overrun_usd"] = np.where(df.missed_overrun, df.actual - df.budget, 0.0)
df.drop(columns=["projected_cost"]).assign(projected_cost=df.projected_cost).to_csv(OUT / "phaseB_decisions.csv", index=False)

def summarise(g):
    n = len(g); ov = int(g.overrun.sum())
    return pd.Series({"runs": n, "real_overruns": ov, "correct": int(g.correct.sum()), "correct_pct": 100 * g.correct.mean(),
                      "wrong_stops": int(g.wrong_stop.sum()), "missed_overruns": int(g.missed_overrun.sum()),
                      "missed_overrun_usd": g.missed_overrun_usd.sum()})
S_all = df.groupby(["margin", "arm"]).apply(summarise, include_groups=False).reset_index()
S_cls = df.groupby(["traffic_class", "margin", "arm"]).apply(summarise, include_groups=False).reset_index()
S_all.to_csv(OUT / "phaseB_summary_overall.csv", index=False)
S_cls.to_csv(OUT / "phaseB_summary_by_class.csv", index=False)

# diagnostics: how well does each projection track the real week-2 usage cost (before any budget is applied)?
diag = []
base = runs.set_index("run_id")
for name, proj in [("static_x1.0 (typical estimate)", base.typical)] + [(f"predictive_{m}", fc.loc[base.index, m]) for m in fc.columns]:
    err = (proj - base.actual)
    row = {"projection": name, "mean_abs_error_pct_of_actual": 100 * (err.abs() / base.actual).mean(),
           "bias_pct": 100 * (err / base.actual).mean(),
           "correlation_with_actual": np.corrcoef(proj, base.actual)[0, 1] if proj.std() > 0 else np.nan,
           "spearman_with_actual": pd.Series(proj).rank().corr(base.actual.rank()) if proj.std() > 0 else np.nan}
    for cls in ["steady", "mid", "volatile"]:
        idx = base.index[base.traffic_class == cls]
        row[f"mean_abs_error_pct_{cls}"] = 100 * (err[idx].abs() / base.actual[idx]).mean()
    diag.append(row)
diag = pd.DataFrame(diag).sort_values("mean_abs_error_pct_of_actual")
diag.to_csv(OUT / "phaseB_projection_accuracy.csv", index=False)
print("\nHow close is each projection to the real week-2 usage cost?"); print(diag.round(2).to_string(index=False))

# figure: errors per budget margin for the headline arms
arms = ["static_x1.0", "static_x1.1"] + [f"predictive_{m}" for m in HEADLINE] + ["oracle_perfect_forecast"]
fig, axes = plt.subplots(1, 3, figsize=(17, 4.8), constrained_layout=True)
w = 0.8 / len(arms)
for ax, col, title in zip(axes, ["correct_pct", "wrong_stops", "missed_overruns"],
                          ["Correct decisions (%)", "Wrong stops (stopped, but cost stayed in budget)", "Missed overruns (kept, but cost went over budget)"]):
    for i, a in enumerate(arms):
        d = S_all[S_all.arm == a].sort_values("margin")
        ax.bar(np.arange(len(d)) + i * w, d[col], width=w, label=a)
    ax.set_xticks(np.arange(len(MARGINS)) + 0.4 - w / 2); ax.set_xticklabels([f"{m:.2f}x" for m in MARGINS])
    ax.set_xlabel("Budget as a multiple of the typical estimate"); ax.set_title(title)
axes[2].legend(bbox_to_anchor=(1.02, 1), loc="upper left", title="Arm")
fig.savefig(OUT / "phaseB_static_vs_predictive.png", dpi=200, bbox_inches="tight")
print(S_all[S_all.arm.isin(arms)].pivot(index="arm", columns="margin", values="correct_pct").round(1).to_string())
print("real overruns by margin:", S_all[S_all.arm == "oracle_perfect_forecast"].set_index("margin").real_overruns.to_dict())
