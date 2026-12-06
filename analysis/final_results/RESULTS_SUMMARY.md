# Results summary (plain words)

## Forecasting (Phase A) - 6-fold cross-validation, all 48 runs forecast by models that never saw their curve
Average error over horizons 1-7 days, usage-priced total (MAE in dollars per hour, x 1e-4; lower is better):

| Method | MAE | sMAPE % | MASE |
|---|---|---|---|
| Auto-ARIMA | 3.31 | 21.4 | 0.97 |
| ETS | 3.68 | 29.8 | 1.06 |
| daily_seasonal (same hour yesterday) | 3.76 | 24.3 | 1.14 |
| XGBoost | 3.77 | 24.0 | 1.10 |
| weekly rule (same hour last week) | 3.91 | 25.1 | 1.22 |
| ARIMA + weekly blend | 4.24 | 27.5 | 1.24 |
| mean of last 24 h | 4.54 | 29.5 | 1.32 |
| Prophet | 4.89 | 38.9 | 1.60 |
| last value | 4.96 | 33.7 | 1.55 |
| SARIMA | 5.89 | 47.6 | 1.94 |

What it says:
- Auto-ARIMA is best on average, but its lead over the weekly rule, XGBoost and ETS is smaller than the spread between runs. Only SARIMA is clearly worse than the weekly rule.
- The ranking changes from fold to fold (Auto-ARIMA is 1st in 3 folds and 6th in one; the weekly rule is 1st in 2 folds and 10th in one). So the earlier "XGBoost is best" came from the small 12-run test and does not hold.
- GRU with attention was not cross-validated (run time).

## Budget decision (Phase B) - OPA, decided at hour 168, all 48 runs
Correct decisions (%) by budget (budget = multiple of the typical estimate):

| Approach | 0.95 | 1.00 | 1.02 | 1.05 | 1.10 | 1.20 |
|---|---|---|---|---|---|---|
| Perfect forecast (upper bound) | 100 | 100 | 100 | 100 | 100 | 100 |
| Static (typical estimate) | 83.3 | 62.5 | 81.2 | 91.7 | 95.8 | 95.8 |
| Static, 10% cautious | 83.3 | 37.5 | 18.8 | 8.3 | 95.8 | 95.8 |
| Predictive Auto-ARIMA | 77.1 | 62.5 | 72.9 | 85.4 | 91.7 | 100 |
| Predictive XGBoost | 66.7 | 50.0 | 66.7 | 83.3 | 89.6 | 95.8 |
| Predictive weekly rule | 83.3 | 43.8 | 50.0 | 72.9 | 89.6 | 95.8 |

Real overruns (out of 48): 40, 18, 9, 4, 2, 2 for the six budgets.

What it says:
- The predictive approach does NOT beat the static one here. The static estimate is already very close: its error on the week-2 total is 4.6%, against 7-9% for the best forecasts.
- Why: every run sends about the same number of requests, so the week-2 total is almost the same in every run (actual / typical has a spread of only 10%). Also, in this data a busy week 1 means a quieter week 2, so forecasts based on week 1 can point the wrong way (weekly rule and XGBoost correlate negatively with the real week-2 total).
- The static approach gives the same answer for every run at a budget (all keep or all stop). Its score is high when nearly all runs fall on one side of the budget, so "correct %" flatters it. Ranking power (AUC for finding overruns): Auto-ARIMA 0.59 to 1.00, weekly rule 0.35 to 0.00 (below chance), static has none.
- Honest reading: with controlled volume, a good fixed estimate is hard to beat. The case for forecasts would need workloads whose total volume changes.
