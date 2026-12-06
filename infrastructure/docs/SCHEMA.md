# Dataset schema

Every table has `account_hash` (first 12 hex characters of SHA-256 of the AWS account id, so accounts are
pseudonymous) and `run_id` (`<account_hash>-<unix start time>`). All times are UTC. Files are CSV, one header row.
`module_version` and `received_at` (unix seconds, when the central store got the batch) are on every row.

There are two clocks. **Simulated time** (`sim_*`) is what the workload represents: tick 0 is Monday
2026-01-05 00:00 UTC and one tick is one simulated hour. **Wall time** (`wall_*`, `wall_ts`) is when it really
happened, and is what AWS metered.

## runs (one row per run)

| Column | Meaning |
| --- | --- |
| profile | `steady`, `mid` or `volatile` |
| seed | integer; (profile, seed) fully determines the planned demand curve |
| assignment_source | `central` (balanced assignment), `hash` (fallback if the store was unreachable) or `param` (chosen by hand) |
| demand_source | which curve the plan follows: `azure2019:<id>` (a real curve from the Azure Functions 2019 trace, see below) or `formula` (fallback) |
| load_driver | `locust` (shoppers on the VM); runs made by version 0.2.x have `lambda` or an empty value |
| environment | where the run happened: `learner_lab` (a student's lab account, billed at $0, cost = metered usage x list price) or `personal_account` (a normal AWS account run by the project owner; real bills exist there, but this dataset still prices usage at list price so both kinds are comparable). Runs made before version 0.3.1 have no value and are `learner_lab` |
| workload | which application ran: `ecommerce` (the shop: cheap on the database, busy on Lambda and API Gateway) or `encyclopedia` (database-heavy reading site, version 0.4.0). Runs made before 0.4.0 have no value and are `ecommerce` |
| region | AWS region of the run |
| total_sim_hours, sim_hours_per_tick | length of the run; 1 simulated hour per tick |
| sim_start_utc | simulated time of tick 0 |
| base_requests_per_sim_hour, load_scale, receipt_fraction | workload parameters |
| status | `running` or `done` |
| created_wall_utc, finished_wall_utc | real start and end |

## resources (the configuration of what ran; the "instance type" table)

| Column | Meaning |
| --- | --- |
| resource_id | function, table, API or bucket name |
| service | `ec2`, `lambda`, `apigateway`, `dynamodb`, `s3` |
| resource_type | pricing-relevant configuration, e.g. `lambda.python3.12.x86_64.512MB`, `dynamodb.on-demand`, `apigateway.http`, `s3.standard`, `ec2.t3.micro.linux.x86_64` |
| role_in_experiment | `workload` (what is being priced, including the VM) or `overhead` (the conductor and collector functions and the control table) |
| config_json | full settings (memory, runtime, architecture, throttle, ...) |

Cost Explorer cannot split usage by resource, so `role_in_experiment` is how overhead is separated out.

## ticks (one row per simulated hour; the workload ground truth)

| Column | Meaning |
| --- | --- |
| tick, sim_ts, sim_day, sim_hour, sim_dow | position in simulated time (`sim_dow` 0 = Monday) |
| planned | requests the demand curve asked for this simulated hour (after the cap) |
| users | how many simulated shoppers the driver set active at the start of the hour |
| visits | shopper visits started during the hour |
| attempted | requests the shoppers actually made (any kind); close to `planned`, not equal, because behaviour is random |
| attempt | 1 normally; above 1 means the hour was replayed after the lab stopped mid-hour (earlier partial traffic is in the metrics but not in this row) |
| ok, orders_ok, views_ok | successful requests: all, `POST /order`, `GET /order/<id>` (ok = orders_ok + views_ok). Runs from version 0.2.x have no orders_ok and views_ok |
| http_429, http_5xx, http_4xx, conn_err | outcomes (throttled; server error; other client error; no response) |
| db_read_units, db_write_units | Encyclopedia workload only (empty for the shop): the database capacity the app's requests really used in that hour, summed from what DynamoDB reports for each request (`ReturnConsumedCapacity`). Written as text with two decimals. `list_cost.py` charges these instead of its two assumptions (one write unit per order, half a read unit per success) when they are present. In the encyclopedia, "orders_ok" counts article edits and "views_ok" counts reads (article, random, search) |
| receipts_flagged, receipts_ok | orders asked to store an S3 receipt, and how many succeeded |
| p50_ms, p95_ms, p99_ms | latency of successful requests as seen by the shoppers (p99 is new in 0.3.0) |
| wall_start, wall_end | unix seconds of the real hour |
| ec2_state, ec2_running | In 0.3.0 the hours are played by a program on the VM, so every recorded hour has `running` and 1 (simulated time does not pass while the VM is off). In 0.2.x these recorded the VM's state at the start of the hour (including `stopped>starting`); that is why the column is kept. The VM is charged on `ec2_running` |

## metrics (CloudWatch, one-minute resolution unless `period_s` says otherwise)

| Column | Meaning |
| --- | --- |
| wall_ts | start of the minute |
| namespace, resource, metric, stat, period_s, value | e.g. `AWS/Lambda`, function name, `Invocations`, `Sum`, 60, 31 |

Only minutes with data are present; a missing minute means zero. API Gateway is queried under two dimension
sets (`apigateway:<id>` and `apigateway:<id>:$default`); use whichever has rows. S3 storage metrics are daily.

To relate a metric to a tick, use the tick's `wall_start` and `wall_end`.

## ec2_inventory (the VM, one snapshot per hour of open lab)

| Column | Meaning |
| --- | --- |
| pulled_at | when the snapshot was taken (UTC) |
| instance_id, name, region, az | identity and placement |
| state | EC2 state at that moment |
| instance_type, vcpus, memory_gib, network, arch | the "VM type" facts, from `describe_instance_types` |
| platform, ami_id, ami_name | operating system image |
| storage_gib, volume_types | total size and type of attached EBS volumes |
| launch_time | when the instance was launched |

Only the stack's own VM is read, never the rest of the account. Public and private IP addresses are deliberately
not recorded, so the table can be published. The VM is a small, always-on machine whose cost does not depend on
traffic, which makes it the classic keep-or-kill candidate. From 0.3.0 it also runs the load driver, so its CPU
metrics (`AWS/EC2` in `metrics`) describe the load tool, not the application; do not use them as application CPU.

## The demand curves (`lambda/data/demand_series.csv`)

Real traffic shapes, not a formula. Source: the Azure Functions 2019 trace (Shahrad et al., USENIX ATC 2020; CC-BY 4.0),
HTTP-triggered apps only, per-minute invocation counts of 14 days (15-28 July 2019, starting on a Monday) added up to hours.
Apps are usable if they have all 14 days, at least 100 requests an hour on average, at most 6 zero hours and a peak below
6 times their average. The usable apps are ranked by `cv_hourly` (standard deviation of the hourly counts divided by their
mean) and 12 evenly spread curves are taken from each band: `steady` (calmest 2-25%), `mid` (40-60%) and
`volatile` (75-97%). Columns: `class, rank, source_id` (a shortened hash from the trace), `mean_per_hour`, `cv_hourly`,
`cv_daily_total`, `peak_over_mean`, then `h000 ... h335`, each hour as a multiple of that curve's own average. The experiment
multiplies the curve by `base_requests_per_sim_hour` (default 600) and `load_scale`. Seed `n` uses curve `((n - 1) mod 12) + 1` of
its class, ordered by `source_id`. The `steady` class is essentially flat (typical of monitoring or health-check traffic); `mid`
includes some curves with long flat stretches and step changes, which is what such traffic is like. Rebuild with
`scripts/make_demand_series.py`.

## cost_explorer_latest / cost_explorer_history

| Column | Meaning |
| --- | --- |
| usage_date, service, usage_type | AWS's own grouping |
| usage_quantity, usage_unit | metered usage |
| unblended_cost, cost_unit | **$0 in Learner Lab accounts** |
| estimated | 1 while AWS still marks the day as an estimate |
| pulled_at | when this snapshot was taken |

`history` keeps every snapshot, so the lag and revision of Cost Explorer data can be studied. `latest` keeps the newest per day/service/usage type.

## prices (`pricing/aws_list_prices.csv`)

`price_id, service, unit, unit_size, usd, region, free_tier_note, source, accessed, verification`.
Price per single unit = `usd / unit_size`. The `verification` column says what was actually checked.

## Derived ground truth (`scripts/list_cost.py`)

`list_cost_by_tick.csv` has per simulated hour: Lambda requests and GB-seconds, API requests, DynamoDB write and
read units, S3 PUTs and GB-hours, VM running hours, and cost per service (`cost_ec2`, `cost_ebs` included) plus `cost_total`.
`list_cost_by_run.csv` has the totals and a reconciliation of the tick log against CloudWatch
(`*_diff_pct`; near zero is good).

Assumptions: API Gateway bills requests that reached it (attempted minus throttled and connection errors);
Lambda bills runs that executed (successes plus 5xx); one successful order is one write unit, and every successful request (order or look-up) is half a read unit;
Lambda duration is the run's mean from CloudWatch (60 ms if absent); S3 storage is charged on simulated hours.
The VM is charged one instance-hour for every simulated hour in which `ec2_running` is 1 (in 0.3.0 that is every hour played), and its root volume is
charged every simulated hour (gp3, 730 hours per month). The VM uses `standard` CPU credits, so no surplus-credit charges can occur unseen. Prices are the us-east-1 list prices in `pricing/`.
Costs of the conductor and collector functions, the control table, the VM's package downloads and the monitoring calls are overhead and are not in these totals.

## Known gaps

* No licence chosen yet for code or data.
* The VM prices come from a third-party page (see the `verification` column); confirm in the AWS Pricing Calculator before citing.
* Locust shoppers are random: the demand curve is reproducible, the exact request counts per hour are not (they are recorded).
* The lab's `LabInstanceProfile` must be attachable to the VM and the VM must be able to install packages (internet); both are untested until the first lab deployment.
* The traffic follows real *shapes*, scaled to our size; absolute volumes are not those of the original apps.
* Prices marked "re-confirm" in the `verification` column were checked earlier but their pages were not recorded.
