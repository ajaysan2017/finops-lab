#!/usr/bin/env python3
"""Turn the raw batches in the central bucket into clean CSV tables.

    aws s3 sync s3://<central-bucket>/raw ./raw
    python3 scripts/build_dataset.py --raw ./raw --out ./dataset

Tables written (columns documented in docs/SCHEMA.md):
    runs, resources, ticks, metrics, ec2_inventory, cost_explorer_latest, cost_explorer_history

Raw batches are idempotent snapshots, so duplicates are expected: the newest
copy (by received_at) of each logical row wins. Cost Explorer is kept twice:
`latest` has one row per day/service/usage type, `history` keeps every snapshot
so you can study how estimates and lag evolve.
"""
import argparse
import csv
import glob
import json
import os
import sys

KEYS = {
    "runs": ["run_id"],
    "resources": ["run_id", "resource_id"],
    "ticks": ["run_id", "tick"],
    "metrics": ["run_id", "wall_ts", "namespace", "resource", "metric", "stat", "period_s"],
    "cost_explorer": ["account_hash", "usage_date", "service", "usage_type", "pulled_at"],
    "ec2_inventory": ["run_id", "instance_id", "pulled_at"],
}
LEAD = ["account_hash", "run_id"]


def read_batches(raw_dir):
    pattern = os.path.join(raw_dir, "dataset=*", "account=*", "run=*", "*.json")
    for path in sorted(glob.glob(pattern)):
        with open(path) as f:
            yield json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    tables = {name: {} for name in KEYS}
    columns = {}
    # Oldest first; ties broken by batch id so "r2-final" beats "r1-start".
    for doc in sorted(read_batches(args.raw), key=lambda d: (d.get("received_at", 0), d["batch_id"])):
        name = doc["dataset"]
        cols = doc["columns"]
        known = columns.setdefault(name, [])
        known.extend(c for c in cols if c not in known)  # runs made with older versions have fewer columns
        for row in doc["rows"]:
            rec = dict(zip(cols, row))
            rec["account_hash"] = doc["account_hash"]
            rec["run_id"] = doc["run_id"]
            rec["module_version"] = doc.get("module_version", "")
            rec["received_at"] = doc.get("received_at", 0)
            key = tuple(rec.get(k) for k in KEYS[name])
            old = tables[name].get(key)
            if old is None or rec["received_at"] >= old["received_at"]:
                tables[name][key] = rec

    os.makedirs(args.out, exist_ok=True)
    manifest = {}

    def write(fname, name, records):
        cols = LEAD + [c for c in columns.get(name, []) if c not in LEAD] + ["module_version", "received_at"]
        records = sorted(records, key=lambda r: tuple(str(r.get(c, "")) for c in LEAD + columns.get(name, [])[:2]))
        with open(os.path.join(args.out, fname), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(records)
        manifest[fname] = len(records)

    for name in ("runs", "resources", "ticks", "metrics", "ec2_inventory"):
        write(f"{name}.csv", name, tables[name].values())

    ce_all = list(tables["cost_explorer"].values())
    write("cost_explorer_history.csv", "cost_explorer", ce_all)
    latest = {}
    for rec in ce_all:
        k = (rec["account_hash"], rec["usage_date"], rec["service"], rec["usage_type"])
        if k not in latest or rec["pulled_at"] >= latest[k]["pulled_at"]:
            latest[k] = rec
    write("cost_explorer_latest.csv", "cost_explorer", latest.values())

    with open(os.path.join(args.out, "MANIFEST.json"), "w") as f:
        json.dump(manifest, f, indent=2)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
