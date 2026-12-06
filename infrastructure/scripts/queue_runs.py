#!/usr/bin/env python3
"""Starts the shop runs one after another and keeps a fixed number going at once (personal account).

    python3 scripts/queue_runs.py                 # the plan: seeds 1-12 of steady, mid and volatile
    python3 scripts/queue_runs.py --dry-run       # only print the plan
    caffeinate -i python3 scripts/queue_runs.py   # on a Mac: keep it awake while the queue works

What it does, in plain words:
  * It looks at how many of this project's VMs are running right now (pending or running in the region).
  * If there is a free place (default: 4 at once), it deploys the next run with ./scripts/deploy.sh.
  * Then it waits a few minutes and looks again, until every run in the plan has been started.
A run that is finished has stopped its VM, so its place is free again even though its stack is still standing
(the stack stays about 4 days for the late Cost Explorer numbers; destroy it by hand later).

It only STARTS runs. The runs live in AWS, so closing the laptop does not stop a run that has started; it only
pauses the starting of new ones. Run the same command again and it carries on: runs already started (a saved
list in queue_started.txt, or a stack of that name in this folder) are skipped.
It stops at the first deploy that fails, so a broken setup cannot burn money in a loop.
Run it from the same folder you destroy from, and do not deploy or destroy by hand while it is working.
"""
import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHORT = {"steady": "steady", "mid": "mid", "volatile": "vol"}  # earlier runs were named loc-vol1, loc-mid2 ...
CLASSES = ["steady", "mid", "volatile"]
DONE_ALREADY = ["mid2", "volatile1"]  # already run in the personal account (loc-mid2, loc-vol1)


def say(msg, log):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line, flush=True)
    with open(log, "a") as f:
        f.write(line + "\n")


def plan(seeds, classes, skip, workload):
    """Interleaved, so if the queue is stopped early every class has about the same number of runs."""
    out = []
    for seed in range(1, seeds + 1):
        for c in classes:
            if f"{c}{seed}" in skip:
                continue
            prefix = "loc-" if workload == "ecommerce" else "enc-"
            out.append({"profile": c, "seed": seed, "name": f"{prefix}{SHORT[c]}{seed}"})
    return out


def running_vms(region):
    """How many of this project's VMs are pending or running."""
    out = subprocess.run(
        ["aws", "ec2", "describe-instances", "--region", region,
         "--filters", "Name=tag:Project,Values=finops-lab-experiment", "Name=instance-state-name,Values=pending,running",
         "--query", "Reservations[].Instances[].InstanceId", "--output", "json"],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "aws ec2 describe-instances failed")
    return len(json.loads(out.stdout or "[]"))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-at-once", type=int, default=4)
    ap.add_argument("--seeds", type=int, default=12, help="seeds 1..N of every class (12 = all 36 real curves)")
    ap.add_argument("--classes", default=",".join(CLASSES))
    ap.add_argument("--workload", default="ecommerce", choices=["ecommerce", "encyclopedia"])
    ap.add_argument("--skip", default=",".join(DONE_ALREADY), help="runs already done, like mid2,volatile1")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--poll-minutes", type=float, default=5.0)
    ap.add_argument("--deploy-script", default=os.path.join(ROOT, "scripts", "deploy.sh"))
    ap.add_argument("--settle-seconds", type=float, default=30.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true", help="do not ask which account")
    a = ap.parse_args(argv)

    log = os.path.join(ROOT, "queue_runs.log")
    started_file = os.path.join(ROOT, "queue_started.txt")
    started = set(open(started_file).read().split()) if os.path.exists(started_file) else set()
    skip = {s for s in a.skip.split(",") if s}
    runs = plan(a.seeds, [c for c in a.classes.split(",") if c], skip, a.workload)

    def has_stack(name):
        return os.path.isdir(os.path.join(ROOT, "terraform", "terraform.tfstate.d", f"personal-{name}"))

    todo = [r for r in runs if r["name"] not in started and not has_stack(r["name"])]
    say(f"plan: {len(runs)} runs, {len(runs) - len(todo)} already started here, {len(todo)} to start, "
        f"{a.max_at_once} at once", log)
    if a.dry_run:
        for r in todo:
            say(f"  would start {r['name']}  (profile {r['profile']}, seed {r['seed']})", log)
    if a.dry_run or not todo:
        return 0

    if not a.yes:
        who = subprocess.run(["aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"],
                             capture_output=True, text=True)
        if who.returncode != 0:
            print("AWS credentials not found. Run:  export AWS_PROFILE=<your profile name>")
            return 1
        if input(f"Start {len(todo)} runs in AWS account {who.stdout.strip()}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1

    failures = 0
    while todo:
        try:
            active = running_vms(a.region)
            failures = 0
        except RuntimeError as e:
            failures += 1
            say(f"could not read the VM list ({e}); try {failures} of 5", log)
            if failures >= 5:
                say("giving up: check your AWS login, then run this command again", log)
                return 1
            time.sleep(a.poll_minutes * 60)
            continue
        free = a.max_at_once - active
        if free <= 0:
            say(f"{active} VMs running, waiting for a free place ({len(todo)} left to start)", log)
            time.sleep(a.poll_minutes * 60)
            continue
        r = todo[0]
        say(f"{active} VMs running; starting {r['name']} ({len(todo) - 1} more after this)", log)
        rc = subprocess.call([a.deploy_script, "--personal", "--profile", r["profile"], "--seed", str(r["seed"]),
                              "--name", r["name"], "--workload", a.workload, "--yes"])
        if rc != 0:
            say(f"deploy of {r['name']} FAILED (exit {rc}). Queue stopped. Send the first error above to Claude. "
                f"If a half-built stack was left, remove it with: ./scripts/destroy.sh --personal --name {r['name']}", log)
            return 1
        with open(started_file, "a") as f:
            f.write(r["name"] + "\n")
        todo.pop(0)
        time.sleep(a.settle_seconds)  # let the new VM show up in the list before counting again
    say("all runs in the plan have been started. Watch them with ./scripts/status.sh <name>", log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
