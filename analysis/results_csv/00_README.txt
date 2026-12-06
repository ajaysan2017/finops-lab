RESULTS SUMMARY (numbers behind the figures)
Project: Autonomous FinOps Governance Through Usage Forecasting
All numbers are from 48 runs, 6-fold cross-validation by traffic curve (every run is forecast by a model that never saw its traffic curve).
Cost = usage-priced cost only (function + api + db + storage). The flat VM and disk cost is left out.
Week 1 = hours 1-168 (observed). Week 2 = hours 169-336 (forecast). The decision point is hour 168.
All costs are in US dollars. "Error %" = (predicted - actual) / actual x 100, so a negative number means the forecast was too low.

FILES
1_week2_total_predicted_vs_actual_per_run.csv
   One row per run (48 rows). The headline file.
   actual_week2_usage_cost_usd      = the real cost of week 2
   static_typical_estimate_usd      = the fixed estimate (average week-2 cost of the same app in the other folds)
   predicted_<method>               = the forecast of the week-2 total, one column per method
   static_error_pct, error_pct_<method> = how far each one is from the real cost, in %
   fold = which cross-validation fold the run was tested in; refused_pct = share of requests the app refused

2_daily_predicted_vs_actual.csv
   One row per run, method and forecast day (day 1 = first day of week 2). Predicted vs actual cost for that day.

3_forecast_accuracy_summary.csv
   One row per method. Average error over 1-7 days (MAE in dollars per hour, sMAPE in %, MASE), MAE for each day, and the
   mean rank over the 6 folds. This is the table behind Figures 01 and 02.

4_forecast_accuracy_by_traffic_class.csv
   MAE for steady, mid and volatile traffic, at forecast day 1 and forecast day 7. Table behind Figure 03.

5_budget_decisions_summary.csv
   For each approach and each budget level: how many of the 48 runs really went over the budget, how many decisions were
   correct, wrong stops (stopped, but the cost stayed within the budget) and missed overruns (kept, but the cost went over).
   budget_multiple = the budget as a multiple of the typical estimate (1.00 means the budget equals the typical cost).
   Table behind Figure 04(a).

6_budget_decisions_by_traffic_class.csv
   The same, split by traffic class (16 runs per class). Table behind Figure 04(b).

7_budget_decisions_per_run.csv
   One row per run, approach and budget level: the projected cost, the budget, the actual cost, the keep/stop decision made by
   OPA, and whether it was correct. This is the full detail behind files 5 and 6.

8_projection_accuracy_week2_total.csv
   How close each projected week-2 total is to the real week-2 total (average error in %, also by traffic class), and how well
   it follows the real cost (correlation). Table behind Figure 05.

NOTES
- The approaches: "Static" = fixed typical estimate. "Predictive" = forecast made from the run's own week 1.
  "Perfect forecast" = the real cost used as the projection (upper bound).
- "Same hour last week" is a plain rule that copies last week. It is the benchmark, not a trained model.
- In 5-7, the keep/stop decision is made by one OPA rule: stop if projected cost > budget, otherwise keep.
- Results are for controlled traffic volume (every run sends about 200,000 requests), so they should not be read as
  a general statement about all workloads.
