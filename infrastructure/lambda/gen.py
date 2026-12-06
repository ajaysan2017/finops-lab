"""Conductor: sets the run up and keeps the VM that plays it switched on.

EventBridge calls this every minute. The traffic itself is played by the load driver (driver.py, using
Locust) on the stack's VM. This function only
  * creates the run configuration the first time it runs (profile, seed and the real demand curve come
    from the central store's balanced assignment, or from a hash of the account id if it is unreachable),
  * starts the VM when the lab has stopped it (the lab stops instances when a session ends),
  * stops the VM once the run is finished.
When the lab is closed the call simply fails and nothing moves, which is what keeps the simulated clock
still: it only advances while the lab is open and the VM is up.
"""
import json
import os
import time
import urllib.request

import boto3

from profiles import PROFILES, demand_source
from state import State, account_hash


def _env():
    e = os.environ
    return {
        "state_table": e["STATE_TABLE"],
        "profile": e.get("PROFILE", "auto"),
        "seed": int(e.get("SEED", "-1")),
        "total_ticks": int(e.get("TOTAL_TICKS", "336")),
        "ingest_url": e.get("INGEST_URL", "").rstrip("/"),
        "ingest_key": e.get("INGEST_KEY", ""),
        "module_version": e.get("MODULE_VERSION", "dev"),
        "region": e.get("AWS_REGION", "us-east-1"),
        "ec2_id": e.get("EC2_INSTANCE_ID", ""),
        "environment": e.get("ENVIRONMENT", "learner_lab"),
        "workload": e.get("WORKLOAD", "ecommerce"),
    }


# --------------------------------------------------------------------- the VM

_clients = {}


def client(name, **kw):
    key = (name, tuple(sorted(kw.items())))
    if key not in _clients:
        _clients[key] = boto3.client(name, **kw)
    return _clients[key]


def keep_vm(env, finished):
    """Start the VM if the lab stopped it; stop it once the run is finished. Returns what happened.

    A failure here never raises: the run configuration is already saved, and the next minute tries again.
    """
    iid = env["ec2_id"]
    if not iid:
        return "no-vm"
    try:
        ec2 = client("ec2")
        state = ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]
        if finished:
            if state in ("running", "pending"):
                ec2.stop_instances(InstanceIds=[iid])
                return "stopping (run finished)"
            return state
        if state == "stopped":
            ec2.start_instances(InstanceIds=[iid])
            return "stopped>starting"
        return state
    except Exception as e:
        return f"error:{type(e).__name__}"


# ---------------------------------------------------------------- assignment

def _assign_from_hash(acct_hash):
    n = int(acct_hash, 16)
    return PROFILES[n % 3], (n // 3) % 1000 + 1, "hash"


def _assign_central(env, acct_hash):
    """Ask the central store for the next balanced (profile, seed). None if unreachable."""
    if not env["ingest_url"]:
        return None
    req = urllib.request.Request(
        env["ingest_url"] + "/assign",
        data=json.dumps({"account_hash": acct_hash}).encode(),
        headers={"content-type": "application/json", "x-api-key": env["ingest_key"]},
        method="POST",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                out = json.loads(r.read())
            if out.get("profile") in PROFILES and isinstance(out.get("seed"), int):
                return out["profile"], out["seed"], "central"
        except Exception:
            time.sleep(1 + attempt)
    return None


def init_config(st, env, context, now):
    acct = context.invoked_function_arn.split(":")[4]
    ah = account_hash(acct)
    profile, seed, source = env["profile"], env["seed"], "param"
    if profile == "auto" or seed < 0:
        picked = _assign_central(env, ah) or _assign_from_hash(ah)
        if profile == "auto":
            profile, seed, source = picked
        else:  # profile fixed by the user, seed automatic
            seed, source = picked[1], picked[2]
    item = {
        "pk": "cfg",
        "run_id": f"{ah}-{now}",
        "account_hash": ah,
        "profile": profile,
        "seed": int(seed),
        "assignment_source": source,
        "demand_source": demand_source(profile, int(seed)),
        "load_driver": "locust",
        "environment": env["environment"],
        "workload": env["workload"],
        "total_ticks": env["total_ticks"],
        "next_tick": 0,
        "status": "running",
        "created_at": int(now),
        "done_at": 0,
        "lock_until": 0,
    }
    if st.put_if_absent(item):
        return item
    return st.get("cfg")


# ------------------------------------------------------------------- handler

def handler(event, context):
    env = _env()
    now = int(time.time())
    st = State(env["state_table"])
    cfg = st.get("cfg") or init_config(st, env, context, now)
    finished = cfg["status"] == "done"
    vm = keep_vm(env, finished)
    return {"status": cfg["status"], "next_tick": int(cfg["next_tick"]), "vm": vm}
