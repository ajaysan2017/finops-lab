#!/usr/bin/env python3
"""Ground truth: realized cost at list price, per simulated hour and per run.

    python3 scripts/list_cost.py --dataset ./dataset --prices pricing/aws_list_prices.csv --out ./dataset

Why list price: the Learner Lab reports usage but shows $0 cost, so "realized cost"
is the metered usage multiplied by the published price. Per-tick usage comes from
the tick log. Every successful request is one Lambda run, one API Gateway request and one
DynamoDB read; an order (orders_ok) is also one DynamoDB write, plus an S3 PUT when a receipt was stored.
When a tick carries db_read_units / db_write_units (the encyclopedia workload, which reports the capacity
DynamoDB says each request used), those measured units are charged instead of the two assumptions above.
Runs made before the app had two request types have no orders_ok column: there every success was an order.
The run-level table checks all of this against CloudWatch's own counts.

Assumptions (also in docs/SCHEMA.md):
  * API Gateway bills requests that reached it: attempted minus throttled (429) and connection errors.
  * Lambda bills runs that executed: successes plus 5xx responses.
  * One strongly-written item = 1 write unit; one eventually-consistent read = 0.5 read unit.
  * Lambda GB-seconds use the run's mean billed duration from CloudWatch (fallback 60 ms).
  * S3 storage is charged on simulated time: bytes stored so far x one simulated hour per tick,
    because a compressed run cannot wait weeks for real storage time to pass.
  * The VM is charged on simulated time too: one instance-hour for every simulated hour in which it was
    `running` when the hour started (column ec2_running of the tick log). A VM the lab had stopped, or one
    that was still starting, is not charged. Its root volume exists the whole run, so EBS storage is
    charged every simulated hour whether or not the VM is running.
  * Prices are the us-east-1 list prices in the price file.
"""
import argparse
import csv
import json
import os
from collections import defaultdict

HOURS_PER_MONTH = 730.0


def load_prices(path):
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            out[r["price_id"]] = float(r["usd"]) / float(r["unit_size"])
    return out


def read(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def fnum(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--prices", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--receipt-bytes", type=int, default=2048)
    args = ap.parse_args(argv)

    price = load_prices(args.prices)
    ticks = read(os.path.join(args.dataset, "ticks.csv"))
    metrics = read(os.path.join(args.dataset, "metrics.csv"))
    resources = read(os.path.join(args.dataset, "resources.csv"))

    api_fn = {r["run_id"]: r["resource_id"] for r in resources if r["service"] == "lambda" and r["role_in_experiment"] == "workload"}
    mem_gb = {r["run_id"]: 0.5 for r in resources}
    for r in resources:
        if r["service"] == "lambda" and r["role_in_experiment"] == "workload":
            mem_gb[r["run_id"]] = float(json.loads(r["config_json"]).get("memory_mb", 512)) / 1024
    orders = {r["run_id"]: r["resource_id"] for r in resources if r["service"] == "dynamodb" and r["role_in_experiment"] == "workload"}
    vm_price, vm_gb = {}, {}
    for r in resources:
        if r["service"] == "ec2":
            conf = json.loads(r["config_json"])
            vm_price[r["run_id"]] = price.get(f"ec2.{conf['instance_type']}.linux", 0.0)
            vm_gb[r["run_id"]] = float(conf.get("root_volume_gb", 0))

    # CloudWatch sums per run, used both for mean duration and for reconciliation.
    cw = defaultdict(float)
    for m in metrics:
        run = m["run_id"]
        if m["namespace"] == "AWS/Lambda" and m["resource"] == api_fn.get(run):
            cw[(run, "lambda_invocations" if m["metric"] == "Invocations" else m["metric"])] += fnum(m["value"])
        elif m["namespace"] == "AWS/ApiGateway" and m["metric"] == "Count" and m["resource"].count(":") == 1:
            cw[(run, "apigw_count")] += fnum(m["value"])
        elif m["namespace"] == "AWS/DynamoDB" and m["resource"] == orders.get(run):
            cw[(run, m["metric"])] += fnum(m["value"])

    per_tick, per_run = [], defaultdict(lambda: defaultdict(float))
    stored_bytes = defaultdict(float)
    for t in sorted(ticks, key=lambda r: (r["run_id"], int(r["tick"]))):
        run = t["run_id"]
        attempted, ok = fnum(t["attempted"]), fnum(t["ok"])
        lam = ok + fnum(t["http_5xx"])
        api = attempted - fnum(t["http_429"]) - fnum(t["conn_err"])
        inv = cw.get((run, "lambda_invocations"), 0.0)
        mean_s = (cw.get((run, "Duration"), 0.0) / inv / 1000.0) if inv else 0.06
        gb_s = lam * mean_s * mem_gb[run]
        orders = fnum(t["orders_ok"]) if str(t.get("orders_ok", "")).strip() != "" else ok
        wru, rru, puts = orders, ok * 0.5, fnum(t["receipts_ok"])
        # The encyclopedia app reports the database units each hour really used; use them when present.
        if str(t.get("db_read_units", "")).strip() != "" or str(t.get("db_write_units", "")).strip() != "":
            wru, rru = fnum(t.get("db_write_units")), fnum(t.get("db_read_units"))
        stored_bytes[run] += puts * args.receipt_bytes
        gb_hours = stored_bytes[run] / 1e9
        c_lambda = lam * price["lambda.requests"] + gb_s * price["lambda.duration_x86"]
        c_api = api * price["apigateway.http_requests"]
        c_ddb = wru * price["dynamodb.write_request_unit"] + rru * price["dynamodb.read_request_unit"]
        c_s3 = puts * price["s3.put_copy_post_list"] + gb_hours * price["s3.standard_storage"] / HOURS_PER_MONTH
        vm_hours = 1.0 if fnum(t.get("ec2_running")) >= 1 else 0.0
        c_ec2 = vm_hours * vm_price.get(run, 0.0)
        c_ebs = vm_gb.get(run, 0.0) * price["ebs.gp3_storage"] / HOURS_PER_MONTH
        row = {"run_id": run, "tick": t["tick"], "sim_ts": t["sim_ts"], "lambda_requests": lam, "lambda_gb_seconds": round(gb_s, 6),
               "apigw_requests": api, "ddb_write_units": wru, "ddb_read_units": rru, "s3_puts": puts,
               "s3_gb_hours": round(gb_hours, 9), "cost_lambda": c_lambda, "cost_apigw": c_api,
               "ec2_running_hours": vm_hours, "cost_dynamodb": c_ddb, "cost_s3": c_s3, "cost_ec2": c_ec2,
               "cost_ebs": c_ebs, "cost_total": c_lambda + c_api + c_ddb + c_s3 + c_ec2 + c_ebs}
        per_tick.append(row)
        for k, v in row.items():
            if isinstance(v, (int, float)) and k != "tick":
                per_run[run][k] += v

    run_rows = []
    for run, s in per_run.items():
        def diff(a, b):
            return round(100.0 * (a - b) / b, 2) if b else ""
        run_rows.append({
            "run_id": run, "cost_total": s["cost_total"], "cost_lambda": s["cost_lambda"], "cost_apigw": s["cost_apigw"],
            "cost_dynamodb": s["cost_dynamodb"], "cost_s3": s["cost_s3"], "cost_ec2": s["cost_ec2"],
            "cost_ebs": s["cost_ebs"], "ec2_running_hours": s["ec2_running_hours"],
            "ticks_lambda_requests": s["lambda_requests"], "cloudwatch_lambda_invocations": cw.get((run, "lambda_invocations"), ""),
            "lambda_diff_pct": diff(s["lambda_requests"], cw.get((run, "lambda_invocations"), 0.0)),
            "ticks_apigw_requests": s["apigw_requests"], "cloudwatch_apigw_count": cw.get((run, "apigw_count"), ""),
            "apigw_diff_pct": diff(s["apigw_requests"], cw.get((run, "apigw_count"), 0.0)),
            "ticks_ddb_write_units": s["ddb_write_units"], "cloudwatch_ddb_write_units": cw.get((run, "ConsumedWriteCapacityUnits"), ""),
            "ddb_write_diff_pct": diff(s["ddb_write_units"], cw.get((run, "ConsumedWriteCapacityUnits"), 0.0)),
            "ticks_ddb_read_units": s["ddb_read_units"], "cloudwatch_ddb_read_units": cw.get((run, "ConsumedReadCapacityUnits"), ""),
            "ddb_read_diff_pct": diff(s["ddb_read_units"], cw.get((run, "ConsumedReadCapacityUnits"), 0.0)),
        })

    for fname, rows in (("list_cost_by_tick.csv", per_tick), ("list_cost_by_run.csv", run_rows)):
        with open(os.path.join(args.out, fname), "w", newline="") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
    print(f"wrote {len(per_tick)} tick rows and {len(run_rows)} run rows to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
