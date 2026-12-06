# Analysis: forecasting and budget decisions

## Folders

| Path | Contents |
|---|---|
| `data/` | The dataset used in the dissertation (49 runs). Read `data/README.md` first. `data/all_runs/` holds all 63 runs. |
| `code/finlib.py` | Shared code: data loading, scaling, the 10 forecasting methods, tuning grids, safeguards and metrics. |
| `code/cv_run.py` | 6-fold cross-validation by traffic curve. Every one of the 48 runs is forecast by models that never saw its curve. |
| `code/cv_summarise.py` | Builds the cross-validation tables in `final_results/`. |
| `code/finops_budget.rego`, `code/finops_budget_test.rego` | The OPA budget rule (stop if projected cost > budget, else keep) and its 5 unit tests. |
| `code/phaseB.py` | Static vs predictive budget decisions at hour 168, evaluated with OPA. |
| `code/run_sarima_auto.py` | SARIMA and Auto-ARIMA on the earlier single split of 12 test runs. |
| `FinOps_Forecasting_Analysis.ipynb` | The original notebook: single split (36 training, 12 test runs), including the GRU with attention. |
| `view_saved_results.ipynb`, `view_final_results.ipynb` | Read the saved results and draw the figures; nothing is re-run. |
| `final_results/` | Cross-validation tables, `cv_predictions/` (hourly out-of-fold forecasts, chosen settings and tuning scores per fold) and `phaseB/` (budget decisions). `RESULTS_SUMMARY.md` explains them in plain words. |
| `results_csv/` | The main numbers as simple CSV files, including predicted against actual week-2 cost for each of the 48 runs. |
| `notebook_outputs/`, `view_figures/`, `view_figures_final/` | Outputs and figures of the notebooks. |
| `tables_for_supervisor/` | The two summary tables (forecasting models; budget decisions). |

## How to reproduce

Python 3.10 or newer. For the budget test, install Open Policy Agent 1.x (https://www.openpolicyagent.org/docs).

```bash
pip install -r requirements.txt

# 1. Cross-validation (several hours on a laptop; folds can run in parallel, e.g. 0,1,2 and 3,4,5)
python code/cv_run.py data final_results/cv_predictions 0,1,2,3,4,5

# 2. Tables
python code/cv_summarise.py data final_results/cv_predictions final_results

# 3. Budget decisions with OPA (uses the saved forecasts in final_results/cv_predictions)
python code/phaseB.py data final_results/cv_predictions final_results/phaseB /path/to/opa AutoARIMA,XGBoost,weekly_seasonal

# 4. Single split (optional): run FinOps_Forecasting_Analysis.ipynb, then
python code/run_sarima_auto.py data notebook_outputs final_results
```

The random seed is 42. The settings chosen in each fold are in `final_results/cv_predictions/cv_settings_fold*.json`.

## Notes on the original package

The original notebook package said that SARIMA and Auto-ARIMA were skipped and reported a single split of 12 test runs. Both were later run, and the dissertation uses the 6-fold cross-validation above. The original package text follows for reference.

### FinOps cloud cost forecasting

This package evaluates 48 complete eligible runs: 36 training and 12 held-out test runs, using the supplied curve-level split. A single 12 KB encyclopedia run is excluded as specified in the dataset guide.

#### Run

Install requirements and run all cells in `FinOps_Forecasting_Analysis.ipynb` from this package directory. Outputs are written to `notebook_outputs/`. The notebook contains embedded outputs from the included executed run.

#### Models

ETS, ARIMA, Prophet, XGBoost and pooled GRU-Attention are trained/tuned using training runs only. ARIMA now combines its forecast with the same-hour-last-week forecast; the blend weight is selected using whole-curve validation data from the training split. The 12 test runs are reserved for the final score.

The GRU uses 168-hour inputs, per-run first-week scaling, time/app/traffic features, attention and whole-curve validation early stopping. XGBoost forecasts function, API, database and storage separately, then sums them for total priced usage. The weekly seasonal baseline remains in comparison plots.

SARIMA and seasonal Auto-ARIMA (`m=24`) implementations remain in the notebook but their tuning and scoring cells are intentionally skipped in this run. Their outputs are marked not evaluated.

The output folder includes hourly test predictions, run-weighted and app-separated metrics, day 1–7 errors, all-48 untuned baseline scores, failure counts and four PNG plots.

### What was added after the friend's package

- `final_results/` - 6-fold cross-validation tables (all 48 runs), Phase B (OPA budget decisions) tables and chart, and `RESULTS_SUMMARY.md` (plain-words summary).
- `code/` - scripts for SARIMA / Auto-ARIMA (`run_sarima_auto.py`), cross-validation (`cv_run.py`, `cv_summarise.py`), shared functions (`finlib.py`), the OPA policy and tests (`finops_budget.rego`, `finops_budget_test.rego`) and the budget comparison (`phaseB.py`).
- `report_sections/` - LaTeX drafts of Sections 3, 4 and 5.
- `notebook_outputs/*_sarima_auto.csv` - SARIMA and Auto-ARIMA scores on the friend's single split; `view_saved_results.ipynb` picks them up.
- To look at the results: open `view_saved_results.ipynb` (friend's single-split results) and `view_final_results.ipynb` (cross-validation and OPA results). Both only read saved files, nothing is re-run.
