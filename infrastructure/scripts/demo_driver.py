#!/usr/bin/env python3
"""Rehearse the load driver on this computer, with no AWS: a fake AWS plus the real Locust driver.

    pip install locust moto boto3 flask matplotlib
    python3 scripts/demo_driver.py --profile volatile --seed 3 --hours 36 --out demo.png

Plays `--hours` simulated hours of a real demand curve (each lasting --tick-seconds real seconds, with the
shoppers' pauses shortened to match), then draws what the curve asked for against what the shoppers did.
It is a rehearsal of the logic; response times here are those of a fake local server, not of AWS.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "lambda"))

from local_stack import local_stack, tick_rows  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="volatile", choices=("steady", "mid", "volatile"))
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--hours", type=int, default=36)
    ap.add_argument("--tick-seconds", type=float, default=3.0)
    ap.add_argument("--base", type=int, default=60, help="average requests per simulated hour in this rehearsal")
    ap.add_argument("--out", default="demo.png")
    args = ap.parse_args()

    scale = args.tick_seconds / 60.0  # shorten the shoppers' pauses in step with the shortened hour
    env = {"THINK_MEDIAN_S": str(4 * scale), "AWAY_MEAN_S": str(12 * scale), "START_REQUESTS_PER_USER_MIN": str(round(6 / scale))}
    with local_stack(profile=args.profile, seed=args.seed, total_ticks=args.hours, base=args.base,
                     tick_seconds=args.tick_seconds, extra_env=env) as stack:
        proc = stack.start_driver()
        out, _ = proc.communicate()
        if proc.returncode:
            print(out[-3000:])
            return proc.returncode
        rows = tick_rows(stack.state)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    h = [r["tick"] for r in rows]
    fig, ax = plt.subplots(3, 1, figsize=(10, 7.5), sharex=True)
    ax[0].plot(h, [r["planned"] for r in rows], label="what the real curve asked for", lw=2)
    ax[0].plot(h, [r["attempted"] for r in rows], label="what the shoppers did", lw=1.5)
    ax[0].set_ylabel("requests per hour"); ax[0].legend(loc="upper right")
    ax[1].bar(h, [r["orders_ok"] for r in rows], label="orders")
    ax[1].bar(h, [r["views_ok"] for r in rows], bottom=[r["orders_ok"] for r in rows], label="order look-ups")
    ax[1].set_ylabel("successful requests"); ax[1].legend(loc="upper right")
    ax[2].plot(h, [r["users"] for r in rows], color="tab:green")
    ax[2].set_ylabel("active shoppers"); ax[2].set_xlabel("simulated hour")
    fig.suptitle(f"{args.profile} curve, seed {args.seed}: how Locust shoppers follow a real traffic curve (local rehearsal)")
    fig.tight_layout()
    fig.savefig(args.out, dpi=110)
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
