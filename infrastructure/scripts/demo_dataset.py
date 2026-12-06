#!/usr/bin/env python3
"""Make a small MADE-UP dataset so you can try the dashboard before any real data exists.

    python3 scripts/demo_dataset.py --out ./dataset-demo
    DATASET_DIR=../dataset-demo python3 viewer/app.py

Three fake accounts (steady, mid, volatile) with the same shape as real data. The traffic comes from the
real workload profiles; the VM is shown as stopped for one hour after every 240 simulated hours (a lab
session ending) and costs are computed by the real scripts/list_cost.py. Everything is labelled `demo`.
"""
import argparse
import csv
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambda"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import list_cost  # noqa: E402
from profiles import planned_requests, sim_time  # noqa: E402

LEAD = ["account_hash", "run_id"]
TAIL = ["module_version", "received_at"]
TICK_COLS = ["tick", "sim_ts", "sim_day", "sim_hour", "sim_dow", "profile", "planned", "attempted", "attempt", "ok",
             "http_429", "http_5xx", "http_4xx", "conn_err", "receipts_flagged", "receipts_ok", "p50_ms", "p95_ms",
             "wall_start", "wall_end", "ec2_state", "ec2_running"]
RUN_COLS = ["profile", "seed", "assignment_source", "region", "total_sim_hours", "sim_hours_per_tick", "sim_start_utc",
            "base_requests_per_sim_hour", "load_scale", "receipt_fraction", "status", "created_wall_utc", "finished_wall_utc"]
RES_COLS = ["resource_id", "service", "resource_type", "role_in_experiment", "region", "config_json"]
MET_COLS = ["wall_ts", "namespace", "resource", "metric", "stat", "period_s", "value"]
EC2_COLS = ["pulled_at", "instance_id", "name", "region", "az", "state", "instance_type", "vcpus", "memory_gib", "network",
            "arch", "platform", "ami_id", "ami_name", "storage_gib", "volume_types", "launch_time"]


def write(path, cols, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(LEAD + cols + TAIL)
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "dataset-demo"))
    ap.add_argument("--hours", type=int, default=336)
    ap.add_argument("--instance-type", default="t3.micro")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    runs, res, ticks, mets, vms = [], [], [], [], []
    for i, (profile, seed) in enumerate((("steady", 1), ("mid", 1), ("volatile", 1)), start=1):
        h = hashlib.sha256(f"demo-{i}".encode()).hexdigest()[:12]
        run_id = f"{h}-{1790000000 + i * 1000}"
        lead = [h, run_id]
        runs.append(lead + [profile, seed, "demo", "us-east-1", args.hours, 1, "2026-01-05T00:00:00Z", 600, 1, 0.2, "done",
                            "2026-10-23T10:00:00Z", "2026-10-23T15:40:00Z", "demo", 0])
        fn = f"finops-lab-api-{i}"
        table = f"finops-lab-orders-{i}"
        api = f"demo{i}api"
        cfg = {"memory_mb": 512, "runtime": "python3.12", "arch": "x86_64", "timeout_s": 10}
        res += [lead + [f"i-0demo{i:011d}", "ec2", f"ec2.{args.instance_type}.linux.x86_64", "workload", "us-east-1",
                        json.dumps({"instance_type": args.instance_type, "root_volume_gb": 8, "root_volume_type": "gp3"}), "demo", 0],
                lead + [fn, "lambda", "lambda.python3.12.x86_64.512MB", "workload", "us-east-1", json.dumps(cfg), "demo", 0],
                lead + [api, "apigateway", "apigateway.http", "workload", "us-east-1", "{}", "demo", 0],
                lead + [table, "dynamodb", "dynamodb.on-demand", "workload", "us-east-1", "{}", "demo", 0],
                lead + [f"finops-lab-data-{i}", "s3", "s3.standard", "workload", "us-east-1", "{}", "demo", 0]]
        total_ok = 0
        for t in range(args.hours):
            n = int(planned_requests(profile, seed, t, args.hours, 600.0, 1.0))
            n = min(n, 3600)
            when = sim_time(t)
            stopped = t > 0 and t % 240 == 0
            ticks.append(lead + [t, when.strftime("%Y-%m-%dT%H:%M:%SZ"), t // 24 + 1, when.hour, when.weekday(), profile, n, n, 1, n,
                                 0, 0, 0, 0, round(n * 0.2), round(n * 0.2), 60, 140, 1790000000 + t * 60, 1790000045 + t * 60,
                                 "stopped>starting" if stopped else "running", 0 if stopped else 1])
            total_ok += n
        for name, ns, resource, value in (("Invocations", "AWS/Lambda", fn, total_ok), ("Duration", "AWS/Lambda", fn, total_ok * 60.0),
                                          ("Count", "AWS/ApiGateway", f"apigateway:{api}", total_ok),
                                          ("ConsumedWriteCapacityUnits", "AWS/DynamoDB", table, total_ok)):
            mets.append(lead + ["2026-10-23T12:00:00Z", ns, resource, name, "Sum", 60, value, "demo", 0])
        vms.append(lead + ["2026-10-23T15:40:00Z", f"i-0demo{i:011d}", "finops-lab-vm", "us-east-1", "us-east-1a", "running",
                           args.instance_type, 2, 1.0, "Up to 5 Gigabit", "x86_64", "Linux/UNIX", "ami-0demo", "al2023-ami-demo",
                           8, "gp3", "2026-10-23T10:00:00Z", "demo", 0])
    write(os.path.join(args.out, "runs.csv"), RUN_COLS, runs)
    write(os.path.join(args.out, "resources.csv"), RES_COLS, res)
    write(os.path.join(args.out, "ticks.csv"), TICK_COLS, ticks)
    write(os.path.join(args.out, "metrics.csv"), MET_COLS, mets)
    write(os.path.join(args.out, "ec2_inventory.csv"), EC2_COLS, vms)
    prices = os.path.join(ROOT, "pricing", "aws_list_prices.csv")
    return list_cost.main(["--dataset", args.out, "--prices", prices, "--out", args.out])


if __name__ == "__main__":
    raise SystemExit(main())
