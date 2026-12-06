# FinOps Lab: predictive vs static cloud cost governance

Code and data for the MSc dissertation *Autonomous FinOps Governance Through Usage Forecasting: Predictive vs Static Threshold Enforcement* (Ajay Santhosh Kumar, National College of Ireland, 2026).

The study asks whether a keep-or-stop budget rule that uses a forecast of next week's cost makes better decisions than the same rule using a fixed estimate made before deployment.

## What is in this repository

| Folder | What it holds |
|---|---|
| `infrastructure/` | The FinOps Lab: Terraform for one run (API Gateway, Lambda, DynamoDB, S3, an EC2 load generator with Locust) and for the central collection stack, the application code, the collector, scripts, tests and the AWS list-price table. See `infrastructure/README.md` and `infrastructure/docs/RUNBOOK.md`. |
| `analysis/data/` | The dataset: hourly cost of 49 runs x 336 simulated hours x 6 resources (98,784 rows), plus run summaries, usage and traffic per hour. `analysis/data/all_runs/` has all 63 runs, including re-run originals and early runs. Start with `analysis/data/README.md`. |
| `analysis/code/` | Forecasting (10 methods), 6-fold cross-validation by traffic curve, the OPA/Rego budget policy and its tests, and the static vs predictive comparison. |
| `analysis/final_results/` | The results used in the dissertation, including the hourly out-of-fold forecasts for all 48 runs (`cv_predictions/`) and the budget decisions (`phaseB/`). |

## Reproduce the results

See `analysis/README.md`. In short:

```bash
cd analysis
pip install -r requirements.txt          # Python 3.10+; also install OPA 1.x for the budget test
python code/cv_run.py data final_results/cv_predictions 0,1,2,3,4,5
python code/cv_summarise.py data final_results/cv_predictions final_results
python code/phaseB.py data final_results/cv_predictions final_results/phaseB /path/to/opa AutoARIMA,XGBoost,weekly_seasonal
```

## Notes

- Costs are measured usage multiplied by AWS public list prices, checked against the AWS bill. They are not the bill itself.
- Traffic shapes come from the public Azure Functions 2019 trace (https://github.com/Azure/AzurePublicDataset).
- The first version of the forecasting notebook (`analysis/FinOps_Forecasting_Analysis.ipynb`) was written by a fellow student, who asked not to be named. The cross-validation, SARIMA and Auto-ARIMA runs and the budget test were added afterwards.
- No keys, Terraform state or account details are included. To run the lab you create your own central stack (`infrastructure/central`), which generates its own key.
