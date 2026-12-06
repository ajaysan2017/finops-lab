# FinOps experiment dataset (final version, 12 November 2026)

Hourly cloud cost of two small apps running on AWS, driven by 36 real traffic patterns. It is built for one question: **can we forecast cost from early usage, and does a forecast-based budget decision beat a fixed threshold?** Written for Ajay's MSc dissertation (NCI). Read this file first, then the handover document ("FinOps forecasting project: data handover and next steps"). Where the two differ, this file is newer and wins.

## 1. What one row means

Each run deployed one app on AWS and played one traffic pattern against it for **14 simulated days = 336 simulated hours** (1 simulated hour = 1 real minute, about 5.6 real hours per run). One row of `cost_timeseries_long.csv` is **the cost, in US dollars, of one resource in one simulated hour of one run**. Cost = measured usage multiplied by AWS public list prices. It is not the AWS bill (it was checked against the real bill, see section 7).

## 2. What is in this folder

| File | What it is |
| --- | --- |
| `cost_timeseries_long.csv` | **The main table.** 49 runs x 336 hours x 6 resources = 98,784 rows |
| `runs_summary.csv` | One row per run: workload, traffic class, curve, requests sent and refused, total cost |
| `list_cost_by_tick.csv` | The same costs in wide form (one row per run and hour) **plus the usage behind them** (requests, compute seconds, database units, S3 writes) |
| `ticks.csv` | Traffic and results per hour: planned, attempted and successful requests, errors, response times. Sorted by run and hour number |
| `suggested_split.csv` | A suggested train/test split by traffic curve (section 6) |
| `all_runs/` | **Everything**, including the runs left out of the files above (section 8) |

Every file above this line contains only the 49 runs that are meant for modelling.

## 3. The 49 runs

| Workload | steady | mid | volatile |
| --- | --- | --- | --- |
| Shop (`ecommerce`) | 12 | 12 | 12 |
| Encyclopedia, 48 KB articles | 4 | 4 | 4 |
| Encyclopedia, 12 KB articles | 0 | 1 | 0 |

- **Shop:** visitors browse products and place orders. Database units are *estimated* (1 write per order, 0.5 read per successful request).
- **Encyclopedia:** visitors read, search and edit articles. Database units are *measured* from AWS. With 48 KB articles the database is the biggest of the four usage-priced costs (about 45%); in the shop it is about 10%.
- **Traffic class** (`steady`, `mid`, `volatile`) says how spiky the hourly traffic is. **Seed** (1 to 12) picks which real curve of that class was used. `traffic_curve` is the id of the real hourly curve (Azure Functions 2019 trace).
- Every run sends about 200,000 requests in total. Runs differ in the **shape** over time, not in total volume.

## 4. Quick start (tested on this data, pandas 3)

```python
import pandas as pd

# 1. Load the main table and attach the suggested train/test split
df = pd.read_csv("cost_timeseries_long.csv", parse_dates=["timestamp"])
split = pd.read_csv("suggested_split.csv")
df = df.merge(split[["traffic_curve", "split"]], on="traffic_curve", how="left")

# 2. Optional: main experiments use only the 48 KB encyclopedia runs (drop the single 12 KB run)
main = df[(df.workload == "ecommerce") | (df.article_kb == 48)]

# 3. One hourly series: one run, one resource (336 points)
run = main.run_id.iloc[0]
db_series = (main[(main.run_id == run) & (main.resource == "db")]
             .sort_values("timestamp").set_index("timestamp")["cost_usd"])
print(len(db_series), "hours")

# 4. One table per run: 336 hours x 6 resources, plus a total of the four usage-priced resources
wide = main.pivot_table(index=["run_id", "timestamp"], columns="resource", values="cost_usd")
wide["usage_total"] = wide[["function", "api", "db", "storage"]].sum(axis=1)
print(wide.shape)

# 5. The usage behind the cost (for "forecast usage first, then price it")
usage = pd.read_csv("list_cost_by_tick.csv").sort_values(["run_id", "tick"])

# 6. Sanity checks: these should pass
assert df.run_id.nunique() == 49 and len(df) == 98784
assert (df.groupby("run_id").size() == 336 * 6).all()
```

## 5. Columns of the main table

| Column | Meaning |
| --- | --- |
| `timestamp` | Simulated hour (UTC). Every run starts on Monday 5 Jan 2026 00:00, so hour of day and day of week mean something, but the dates are not real |
| `account` | Anonymised AWS account id (a short hash) |
| `workload` | `ecommerce` (shop) or `encyclopedia` |
| `resource` | `function` (code that runs on demand, AWS Lambda), `api` (the front door, API Gateway), `db` (database, DynamoDB), `storage` (files, S3), `vm` (the server that plays the traffic, EC2), `disk` (that server's disk, EBS) |
| `cost_usd` | Cost of that resource in that hour, in dollars |
| `traffic_class`, `seed`, `traffic_curve` | How spiky the traffic was, which curve of the class, and the id of that real curve |
| `traffic_source` | `azure_curve` for all runs in this folder |
| `code_version` | Version of the experiment software that made the run |
| `run_id` | Unique run id |
| `run_status` | `complete` for all runs in this folder |
| `aws_service` | The AWS service behind the resource |
| `article_kb` | Encyclopedia only: article size (12 or 48). Empty for the shop |
| `refused_pct` | Share of requests AWS refused during the run (section 7) |
| `use_for_modelling` | `yes` for every row in this folder |

`runs_summary.csv` repeats the run-level columns and adds `requests_attempted`, `requests_refused`, `total_cost_usd`, `hours_recorded` and `hours_planned`.

## 6. Rules that keep the results honest

1. **Split by whole traffic curve, across both workloads.** The shop and the encyclopedia re-use the same 12 curves (seeds 1 to 4 of each class). If a shop run of curve X is in training and an encyclopedia run of curve X is in test, the model has already seen the shape of the test traffic. `suggested_split.csv` holds out seeds 4, 8 and 12 of every class: 9 curves (25%), which gives **37 training runs and 12 test runs**. Change it if you have a reason, but keep one split file and do not change it after you have seen results.
2. **Do not mix article sizes.** Keep the 12 KB run out of the main experiments (quick start, step 2), or treat it as a separate extra.
3. **Score resources separately.** `vm` and `disk` are flat lines (a full hour is charged for every simulated hour) and together make up about 85 to 90% of a run's total. A total that includes them hides the real errors. Report the four usage-priced resources (`function`, `api`, `db`, `storage`) on their own and totals with and without `vm` and `disk`.
4. **Each run is short.** 336 hours is only 14 days. Week 1 to week 2 gives just 168 hours of history for one run. Pooling the runs and testing on held-out curves is the way around this.
5. **Test several horizons**, 24 to 168 hours (1 to 7 days), and find the point where forecasts stop being useful. The supervisor asked for exactly this.

## 7. What to know about the quality of the data

- **Refused requests.** At the time of the runs the AWS account allowed only 10 Lambdas to run at once, so when many runs overlapped AWS refused some requests. `refused_pct` says how many. Among the 49 runs here: 26 lost under 1%, 5 lost 1 to 2%, 11 lost 2 to 3%, and **7 lost 3.1 to 3.9%** (6 mid and 1 steady shop run). The shop average is 1.7% and every encyclopedia run lost under 0.7%. Losses fall mostly in the busiest hours, so peaks are slightly flattened. Refused requests are not charged as Lambda use in these costs. **Report results with all 49 runs, and again without the 7 runs above 3%** (`refused_pct >= 3` in `runs_summary.csv`).
- **Replaced runs.** The first runs of 10 volatile shop curves lost 5 to 9% of their requests. Each was run again with no lost requests, and only the re-run is in this folder.
- **Costs are list-price costs, not the AWS bill.** Compared with the real bill (Cost Explorer, credits excluded), API Gateway, DynamoDB and S3 agreed. The real Lambda cost was hidden by the AWS free tier, so Lambda was checked against CloudWatch instead (the difference is now under 0.2% on runs with refused requests). The `vm` and `disk` cost is modelled as a full hour per simulated hour; the real VM ran for about 6 real hours per run.
- **Simulated time.** One real minute stands for one simulated hour. AWS delays such as cold starts are not scaled. Call it "accelerated simulated time" in the report.
- **Not in the cost:** monitoring, the collector, Cost Explorer calls and public IP addresses. These are experiment overhead, not app cost, and were left out on purpose.

## 8. The `all_runs/` folder

It holds the same seven files for all **63 runs**: the 49 in this folder, plus the 10 original volatile runs that were re-run, 2 early runs with formula traffic and 2 partial runs. Rows there have `use_for_modelling = no` and a `note` saying why (in `runs_summary.csv`). It also has `list_cost_by_run.csv` (per-run totals and a check against CloudWatch), `runs.csv` and `resources.csv` (the settings and AWS resources of each run). Use it to compare an original with its re-run (same `workload` and `traffic_curve`), which makes a ready-made check of how much lost requests matter. `ticks.csv` there is sorted as text (tick 10 before tick 2), so sort by `run_id` and numeric `tick` before use.

## 9. Where this came from

Terraform-deployed apps on AWS (API Gateway, Lambda, DynamoDB, S3), a Locust load driver on a small VM, and a collector that uploads usage every 10 minutes. The cost is calculated by `scripts/list_cost.py` and the tables by `scripts/make_long_table.py` in the project code; prices are in `pricing/aws_list_prices.csv`. Questions about the data go to Ajay Santhosh Kumar.
