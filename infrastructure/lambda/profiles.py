"""Demand profiles on a simulated clock.

One tick = one simulated hour. A profile plus a seed says how many requests the
users should make in each simulated hour (the "demand curve").

Where the curve comes from:
  * Normally from REAL traffic: data/demand_series.csv holds 14-day hourly curves taken from the
    public Azure Functions 2019 trace (HTTP-triggered apps), grouped by how variable they are
    (steady / mid / volatile). Seed 1 uses the first curve of the class, seed 2 the second, and so on,
    wrapping around, so different students replay different real curves. Built by
    scripts/make_demand_series.py.
  * If that file is missing, a simple formula (daily wave + noise + bursts) is used instead and the
    run is labelled "formula". This keeps the stack working but is NOT the recommended data source.

Everything is a pure function of its inputs, so any account can re-create the plan another account followed.
(The plan is reproducible; what individual simulated users do inside each hour is random, and the
recorded counts are the truth.)
"""
import csv
import functools
import math
import os
import random
from datetime import datetime, timedelta, timezone

# Simulated time starts on a Monday at 00:00 UTC (the trace also starts on a Monday).
SIM_START = datetime(2026, 1, 5, tzinfo=timezone.utc)
PROFILES = ("steady", "mid", "volatile")
SERIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "demand_series.csv")

# Fallback formula parameters (used only when the real curves are not shipped).
PARAMS = {
    "steady": {"amp": 0.00, "weekend": 1.00, "sigma": 0.010, "bursts": False},
    "mid": {"amp": 0.30, "weekend": 0.85, "sigma": 0.050, "bursts": False},
    "volatile": {"amp": 0.40, "weekend": 0.70, "sigma": 0.150, "bursts": True},
}


def sim_time(hour_index):
    return SIM_START + timedelta(hours=hour_index)


# ------------------------------------------------------------- real curves

@functools.lru_cache(maxsize=4)
def load_series(path=SERIES_FILE):
    """{class: [ {source_id, cv_hourly, mult: [floats]} ... ]}, or {} when the file is absent."""
    if not os.path.exists(path):
        return {}
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            hour_cols = sorted(k for k in r if k.startswith("h") and k[1:].isdigit())
            out.setdefault(r["class"], []).append({
                "source_id": r["source_id"],
                "cv_hourly": float(r["cv_hourly"]),
                "mult": [float(r[k]) for k in hour_cols],
            })
    for lst in out.values():
        lst.sort(key=lambda s: s["source_id"])  # stable order, independent of the file's row order
    return out


def curve_for(profile, seed):
    lst = load_series().get(profile)
    if not lst:
        return None
    return lst[(int(seed) - 1) % len(lst)]


def demand_source(profile, seed):
    """Label stored with the run: which real curve (or the formula) the plan follows."""
    c = curve_for(profile, seed)
    return f"azure2019:{c['source_id']}" if c else "formula"


# --------------------------------------------------------- fallback formula

@functools.lru_cache(maxsize=64)
def _bursts(seed, total_hours):
    """Map hour index -> burst multiplier. About one burst per 40 hours."""
    rng = random.Random(f"{seed}:bursts")
    out = {}
    h = 0
    while h < total_hours:
        if rng.random() < 1 / 40:
            length = rng.randint(2, 6)
            mult = rng.uniform(1.8, 2.5)
            for k in range(length):
                out[h + k] = max(out.get(h + k, 1.0), mult)
            h += length
        else:
            h += 1
    return out


def _formula_multiplier(profile, seed, hour_index, total_hours):
    p = PARAMS[profile]
    t = sim_time(hour_index)
    factor = 1.0 + p["amp"] * math.sin(2 * math.pi * (t.hour - 9) / 24)
    if t.weekday() >= 5:
        factor *= p["weekend"]
    rng = random.Random(f"{seed}:{profile}:{hour_index}")
    factor *= max(0.05, 1.0 + rng.gauss(0, p["sigma"]))
    if p["bursts"]:
        factor *= _bursts(seed, total_hours).get(hour_index, 1.0)
    return factor


# ------------------------------------------------------------------- public

def planned_requests(profile, seed, hour_index, total_hours, base=600.0, load_scale=1.0):
    """Requests the users should make in this simulated hour."""
    c = curve_for(profile, seed)
    if c:
        mult = c["mult"][hour_index % len(c["mult"])]
    else:
        mult = _formula_multiplier(profile, seed, hour_index, total_hours)
    return max(0, int(round(base * load_scale * mult)))
