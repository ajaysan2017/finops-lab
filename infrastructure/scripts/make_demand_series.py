#!/usr/bin/env python3
"""Turn the real Azure Functions 2019 trace into the demand curves the experiment replays.

    python3 scripts/make_demand_series.py --src azurefunctions_dataset2019_azurefunctions-dataset2019.tar.xz

Why: the experiment needs traffic shapes that come from real use, not from a formula with random noise.
The trace holds, for each Azure Functions app, the number of invocations in every minute of 14 days
(15-28 July 2019, starting on a Monday). We keep only HTTP-triggered traffic (web-style requests), add
the minutes up to hours, and measure how variable each app's traffic is. The output file holds a few
real 14-day curves for each workload class:

    steady    the calmest real curves        (lowest variability among usable apps)
    mid       middle-of-the-range curves
    volatile  the most variable usable curves

Each curve is stored as a multiplier of its own average (average = 1.0). The experiment multiplies it
by its base request rate, so the shape is real and the size is ours.

The trace is released under CC-BY 4.0. Cite: Shahrad et al., "Serverless in the Wild", USENIX ATC 2020.
"""
import argparse
import csv
import io
import json
import math
import os
import re
import sys
import tarfile

import numpy as np
import pandas as pd

DAYS = 14
HOURS = DAYS * 24
NAME_RE = re.compile(r"invocations_per_function_md\.anon\.d(\d\d)\.csv$")
MINUTE_COLS = [str(i) for i in range(1, 1441)]

# An app is usable when its curve is complete, busy enough to be smooth at hourly level,
# and not dominated by one freak hour.
MIN_MEAN_PER_HOUR = 100.0
MAX_ZERO_HOURS = 6
MAX_PEAK_OVER_MEAN = 6.0  # the experiment caps one simulated hour at 6x the base rate anyway

# Where each class is taken from, as a range of the variability ranking (0 = calmest, 1 = most variable).
CLASS_RANGES = {"steady": (0.02, 0.25), "mid": (0.40, 0.60), "volatile": (0.75, 0.97)}


def day_files(src):
    """Yield (day_number, file_object) for the 14 invocation files, from a folder or the .tar.xz."""
    if os.path.isdir(src):
        for name in sorted(os.listdir(src)):
            m = NAME_RE.search(name)
            if m:
                yield int(m.group(1)), open(os.path.join(src, name), "rb")
        return
    with tarfile.open(src, "r:*") as tf:
        for member in tf:
            m = NAME_RE.search(member.name)
            if m:
                yield int(m.group(1)), tf.extractfile(member)


def hourly_by_app(src, log=print):
    """Return {app_key: float array of 336 hourly HTTP invocation counts} for apps present on every day."""
    acc, seen = {}, {}
    for day, fh in day_files(src):
        log(f"  reading day {day:02d} ...")
        got = 0
        for chunk in pd.read_csv(fh, chunksize=8000, dtype={"HashOwner": str, "HashApp": str, "HashFunction": str, "Trigger": str}):
            chunk = chunk[chunk["Trigger"] == "http"]
            if chunk.empty:
                continue
            minutes = chunk[MINUTE_COLS].to_numpy(dtype=np.int64)
            hours = minutes.reshape(len(chunk), 24, 60).sum(axis=2)
            keys = (chunk["HashOwner"] + "/" + chunk["HashApp"]).to_numpy()
            for key, row in zip(keys, hours):
                arr = acc.get(key)
                if arr is None:
                    arr = acc[key] = np.zeros(HOURS)
                    seen[key] = set()
                arr[(day - 1) * 24:day * 24] += row
                seen[key].add(day)
                got += 1
        log(f"    {got} HTTP function rows")
    return {k: v for k, v in acc.items() if len(seen[k]) == DAYS}


def usable(series):
    mean = series.mean()
    if mean < MIN_MEAN_PER_HOUR:
        return False
    if int((series == 0).sum()) > MAX_ZERO_HOURS:
        return False
    return series.max() / mean <= MAX_PEAK_OVER_MEAN


def describe(series):
    mean = float(series.mean())
    daily = series.reshape(DAYS, 24).sum(axis=1)
    return {
        "mean_per_hour": mean,
        "cv_hourly": float(series.std() / mean),
        "cv_daily_total": float(daily.std() / daily.mean()),
        "peak_over_mean": float(series.max() / mean),
    }


def pick(candidates, lo, hi, n):
    """Choose n evenly spread candidates from the lo..hi part of the variability ranking."""
    m = len(candidates)
    a, b = int(math.floor(lo * m)), max(int(math.ceil(hi * m)), int(math.floor(lo * m)) + 1)
    band = candidates[a:b]
    if len(band) <= n:
        return band
    idx = np.linspace(0, len(band) - 1, n).round().astype(int)
    return [band[i] for i in sorted(set(idx))]


def build(apps, per_class, log=print):
    cands = []
    for key, series in apps.items():
        if usable(series):
            d = describe(series)
            cands.append((d["cv_hourly"], key, series, d))
    cands.sort(key=lambda c: (c[0], c[1]))
    log(f"  {len(apps)} apps with 14 full days of HTTP traffic, {len(cands)} usable")
    if len(cands) < 10 * len(CLASS_RANGES):
        raise SystemExit("Too few usable apps; is this the full 14-day trace?")
    rows = []
    for cls, (lo, hi) in CLASS_RANGES.items():
        chosen = pick(cands, lo, hi, per_class)
        for rank, (_, key, series, d) in enumerate(chosen, start=1):
            mult = series / series.mean()
            rows.append({
                "class": cls, "rank": rank,
                "source_id": "az2019-" + re.sub(r"[^0-9a-zA-Z]", "", key.split("/")[1])[:10],
                "mean_per_hour": round(d["mean_per_hour"], 1),
                "cv_hourly": round(d["cv_hourly"], 4),
                "cv_daily_total": round(d["cv_daily_total"], 4),
                "peak_over_mean": round(d["peak_over_mean"], 2),
                **{f"h{i:03d}": round(float(v), 4) for i, v in enumerate(mult)},
            })
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="the downloaded .tar.xz, or a folder holding the 14 invocation files")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "lambda", "data", "demand_series.csv"))
    ap.add_argument("--per-class", type=int, default=12)
    args = ap.parse_args(argv)

    print("Reading the trace (this takes a few minutes) ...")
    apps = hourly_by_app(args.src)
    rows = build(apps, args.per_class)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    meta = {
        "source": "Azure Functions trace 2019 (HTTP-triggered apps only), CC-BY 4.0",
        "citation": "Shahrad et al., Serverless in the Wild: Characterizing and Optimizing the Serverless Workload at a Large Cloud Provider, USENIX ATC 2020",
        "selection": {"min_mean_per_hour": MIN_MEAN_PER_HOUR, "max_zero_hours": MAX_ZERO_HOURS,
                      "max_peak_over_mean": MAX_PEAK_OVER_MEAN, "class_ranges": CLASS_RANGES, "per_class": args.per_class},
        "series": len(rows),
    }
    with open(os.path.splitext(args.out)[0] + ".meta.json", "w") as f:
        json.dump(meta, f, indent=2)
    for cls in CLASS_RANGES:
        cv = [r["cv_hourly"] for r in rows if r["class"] == cls]
        print(f"  {cls:9s} {len(cv)} curves, hourly variability {min(cv):.2f} .. {max(cv):.2f}")
    print("Wrote", args.out)


if __name__ == "__main__":
    sys.exit(main())
