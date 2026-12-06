"""Reads the experiment's dataset (the CSV files built by scripts/build_dataset.py and
scripts/list_cost.py) and shapes it for the dashboard.

This replaces the original aws_client.py. The original logged in to each customer's AWS
account through a cross-account role; Learner Lab accounts cannot create that role, so the
data now comes from the central store instead and nothing here talks to AWS.
"""
import csv
from collections import defaultdict
from pathlib import Path

HOURS_PER_MONTH = 730
PROFILE_ORDER = {"steady": 0, "mid": 1, "volatile": 2}


class Dataset:
    def __init__(self, folder, prices_csv):
        self.folder = Path(folder)
        self.prices_csv = Path(prices_csv)
        self._cache = {}

    def _read(self, path):
        """Rows of a CSV, re-read automatically when the file changes (e.g. after a new build)."""
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return []
        hit = self._cache.get(path)
        if hit and hit[0] == stamp:
            return hit[1]
        with open(path, newline="") as f:
            rows = list(csv.DictReader(f))
        self._cache[path] = (stamp, rows)
        return rows

    def table(self, name):
        return self._read(self.folder / f"{name}.csv")

    def prices(self):
        out = {}
        for r in self._read(self.prices_csv):
            try:
                out[r["price_id"]] = float(r["usd"]) / float(r["unit_size"])
            except (KeyError, ValueError, ZeroDivisionError):
                pass
        return out

    # ------------------------------------------------------------------ runs

    def runs(self):
        done = defaultdict(int)
        for t in self.table("ticks"):
            done[t["run_id"]] += 1
        out = []
        for r in self.table("runs"):
            out.append({**r, "ticks_done": done.get(r["run_id"], 0),
                        "label": f"{r['profile']} · {r['account_hash'][:6]}"})
        out.sort(key=lambda r: (PROFILE_ORDER.get(r["profile"], 9), int(r.get("seed") or 0), r["run_id"]))
        return out

    def run(self, run_id):
        return next((r for r in self.runs() if r["run_id"] == run_id), None)

    # ------------------------------------------------------------------- VMs

    def instances(self, run_id):
        """Latest snapshot of each VM in the run, in the shape the dashboard table expects."""
        latest = {}
        for r in self.table("ec2_inventory"):
            if r["run_id"] == run_id and (r["instance_id"] not in latest or r["pulled_at"] >= latest[r["instance_id"]]["pulled_at"]):
                latest[r["instance_id"]] = r
        price = self.prices()
        rows = []
        for r in latest.values():
            hourly = price.get(f"ec2.{r['instance_type']}.linux")
            running = r["state"] == "running"
            storage = float(r["storage_gib"] or 0)
            rows.append({
                "id": r["instance_id"], "name": r["name"], "region": r["region"], "az": r["az"], "state": r["state"],
                "type": r["instance_type"], "vcpus": int(float(r["vcpus"] or 0)), "memory_gib": float(r["memory_gib"] or 0),
                "network": r["network"], "arch": r["arch"], "os": r["platform"], "ami": r["ami_name"] or r["ami_id"],
                "storage_gib": int(storage) if storage == int(storage) else storage,
                "volumes": [{"id": "root", "device": "root volume", "size_gib": storage, "type": r["volume_types"]}],
                "public_ip": "", "private_ip": "",  # never recorded, so the dataset can be public
                "launched": r["launch_time"], "snapshot_at": r["pulled_at"],
                "hourly_usd": hourly,
                "monthly_usd": (round(hourly * HOURS_PER_MONTH, 2) if running else 0.0) if hourly is not None else None,
            })
        rows.sort(key=lambda x: (x["region"], x["name"] or x["id"]))
        return rows

    # --------------------------------------------------------------- summary

    def summary(self, run_id):
        run = self.run(run_id)
        if not run:
            return None
        cost = next((r for r in self.table("list_cost_by_run") if r["run_id"] == run_id), None)
        by_day = defaultdict(float)
        for r in self.table("list_cost_by_tick"):
            if r["run_id"] == run_id:
                by_day[int(r["tick"]) // 24 + 1] += float(r["cost_total"] or 0)
        parts = {}
        if cost:
            for key, label in (("cost_lambda", "Lambda"), ("cost_apigw", "API Gateway"), ("cost_dynamodb", "DynamoDB"),
                               ("cost_s3", "S3"), ("cost_ec2", "VM"), ("cost_ebs", "Disk")):
                parts[label] = float(cost.get(key) or 0)
        total = float(cost["cost_total"]) if cost and cost.get("cost_total") not in (None, "") else None
        return {
            "profile": run["profile"], "seed": run["seed"], "status": run["status"], "region": run["region"],
            "assignment_source": run["assignment_source"], "demand_source": run.get("demand_source", ""),
            "ticks_done": run["ticks_done"],
            "total_ticks": int(run["total_sim_hours"] or 0),
            "total_usd": total, "parts": parts,
            "vm_running_hours": float(cost["ec2_running_hours"]) if cost and cost.get("ec2_running_hours") not in (None, "") else None,
            "daily_usd": [{"day": d, "usd": round(v, 6)} for d, v in sorted(by_day.items())],
            "has_cost": cost is not None,
        }
