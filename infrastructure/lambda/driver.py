"""The load driver: plays the simulated hours, using Locust, on the stack's VM.

The VM only runs while the lab is open, so simulated time passes exactly while this program runs:
one simulated hour per TICK_SECONDS (60 s) of real time, 336 hours for a 14-day run. If the lab stops
the VM mid-hour, that hour was never recorded and it is played again from its start next time.

Each hour the driver
  1. looks up how many requests the demand curve asks for (profiles.py: a real traffic curve),
  2. sets how many simulated shoppers (shopper.py) are active so that about that many requests happen,
     learning from the previous hours how many requests one shopper makes per minute,
  3. lets Locust run them for the hour and counts what happened (successes, errors, response times),
  4. writes the hour's row to the control table (same shape the collector already ships centrally),
  5. moves the clock to the next hour.

Nothing here needs AWS keys: the VM carries the lab's instance profile.
"""
import math
import os
import sys
import time

from profiles import planned_requests, sim_time

# Locust, gevent and boto3 are imported inside main(): Locust patches the standard library when it is
# imported, and that has to happen before anything else (such as boto3) loads. Tests drive run() with a
# stand-in engine and never import Locust.


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg, flush=True)


def _env():
    e = os.environ
    return {
        "state_table": e["STATE_TABLE"],
        "host": e["API_BASE"].rstrip("/"),
        "base": float(e.get("BASE_REQUESTS", "600")),
        "load_scale": float(e.get("LOAD_SCALE", "1.0")),
        "max_per_tick": int(e.get("MAX_PER_TICK", "3600")),
        "tick_seconds": float(e.get("TICK_SECONDS", "60")),
        "max_users": int(e.get("MAX_USERS", "600")),
        "start_rpu": float(e.get("START_REQUESTS_PER_USER_MIN", "6.0")),
        "wait_for_cfg": float(e.get("WAIT_FOR_CFG_SECONDS", "900")),
        "workload": e.get("WORKLOAD", "ecommerce"),  # "ecommerce" (shoppers) or "encyclopedia" (readers)
    }


class Window:
    """Counts one simulated hour of traffic. Swapped for a fresh one at every hour boundary."""

    def __init__(self):
        self.statuses = []      # (kind, status, response_ms, receipt_flag)
        self.read_units = 0.0   # database capacity the app reported (only some workloads report it)
        self.write_units = 0.0
        self.units_seen = False

    def add(self, kind, status, ms, receipt, read_units=None, write_units=None):
        self.statuses.append((kind, status, ms, receipt))
        if read_units is not None or write_units is not None:
            self.units_seen = True
            self.read_units += read_units or 0.0
            self.write_units += write_units or 0.0

    def summary(self):
        rows = self.statuses
        ok = [r for r in rows if 200 <= r[1] < 300]
        lat = sorted(r[2] for r in ok)

        def pct(p):
            return int(lat[min(len(lat) - 1, int(p * len(lat)))]) if lat else 0

        extra = {}
        if self.units_seen:  # text, because the control table stores no floats
            extra = {"db_read_units": f"{self.read_units:.2f}", "db_write_units": f"{self.write_units:.2f}"}
        return {
            **extra,
            "attempted": len(rows),
            "ok": len(ok),
            "orders_ok": sum(1 for r in ok if r[0] == "order"),
            "views_ok": sum(1 for r in ok if r[0] == "view"),
            "http_429": sum(1 for r in rows if r[1] == 429),
            "http_5xx": sum(1 for r in rows if 500 <= r[1] < 600),
            "http_4xx": sum(1 for r in rows if 400 <= r[1] < 500 and r[1] != 429),
            "conn_err": sum(1 for r in rows if r[1] == 0),
            "receipts_flagged": sum(1 for r in rows if r[0] == "order" and r[3]),
            "receipts_ok": sum(1 for r in ok if r[0] == "order" and r[3]),
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
        }


class LocustEngine:
    """Plays one simulated hour with Locust shoppers and counts what happened."""

    def __init__(self, env):
        from locust.env import Environment

        if env.get("workload") == "encyclopedia":
            import reader as behaviour
            user_class = behaviour.Reader
        else:
            import shopper as behaviour
            user_class = behaviour.Shopper
        self.shared = behaviour.SHARED  # the visit counter that module keeps

        self.tick_seconds = env["tick_seconds"]
        self.window = Window()
        self.locust_env = Environment(user_classes=[user_class], host=env["host"])
        self.runner = self.locust_env.create_local_runner()
        self.locust_env.events.request.add_listener(self._on_request)

    def _on_request(self, request_type=None, name=None, response_time=None, response=None, context=None,
                    exception=None, **_):
        ctx = context or {}
        status = getattr(response, "status_code", 0) or 0
        headers = getattr(response, "headers", None) or {}
        read_units = write_units = None
        try:
            if "x-db-read-units" in headers or "x-db-write-units" in headers:
                read_units = float(headers.get("x-db-read-units", 0) or 0)
                write_units = float(headers.get("x-db-write-units", 0) or 0)
        except (TypeError, ValueError):
            read_units = write_units = None
        self.window.add(ctx.get("kind", "order"), status, int(response_time or 0), bool(ctx.get("receipt")),
                        read_units, write_units)

    def play_hour(self, users):
        """Run one simulated hour with `users` shoppers; return (summary, visits, wall_start, wall_end)."""
        import gevent

        shared = self.shared
        self.window = Window()
        shared["visits"] = 0
        wall_start = int(time.time())
        started = time.monotonic()
        if users > 0:
            self.runner.start(users, spawn_rate=min(50, max(10, users)))
        else:
            self.runner.stop()
        gevent.sleep(max(0.0, started + self.tick_seconds - time.monotonic()))
        return self.window.summary(), shared["visits"], wall_start, int(time.time())

    def stop(self):
        self.runner.stop()


def users_for(target, rpu, tick_seconds, max_users):
    """How many shoppers should be active so that about `target` requests happen this hour."""
    if target <= 0:
        return 0
    per_user = max(0.2, rpu) * tick_seconds / 60.0
    return max(1, min(max_users, int(math.ceil(target / per_user))))


def wait_for_cfg(st, limit, sleep):
    deadline = time.time() + limit
    while time.time() < deadline:
        cfg = st.get("cfg")
        if cfg:
            return cfg
        log("waiting for the run to be configured ...")
        sleep(5)
    raise SystemExit("no run configuration appeared in the control table")


def run(env, st, engine, sleep=time.sleep):
    cfg = wait_for_cfg(st, env["wait_for_cfg"], sleep)
    rpu = env["start_rpu"]  # requests one shopper makes per minute, learned as we go
    log(f"run {cfg['run_id']} profile={cfg['profile']} seed={cfg['seed']} source={cfg.get('demand_source', '?')}")

    while True:
        cfg = st.get("cfg")
        tick, total = int(cfg["next_tick"]), int(cfg["total_ticks"])
        if tick >= total:
            engine.stop()
            if cfg["status"] != "done":
                st.update("cfg", status="done", done_at=int(time.time()))
            log("run finished")
            return 0
        try:
            attempt = st.incr(f"attempt#{tick:06d}")
            planned = planned_requests(cfg["profile"], int(cfg["seed"]), tick, total, env["base"], env["load_scale"])
            target = min(planned, env["max_per_tick"])
            users = users_for(target, rpu, env["tick_seconds"], env["max_users"])
            stats, visits, wall_start, wall_end = engine.play_hour(users)
            if users > 0 and stats["attempted"] > 0:  # learn how busy one shopper is (smoothed)
                measured = stats["attempted"] / users / (env["tick_seconds"] / 60.0)
                # never let a backend that is slow to answer push the estimate (and so the crowd) off a cliff
                rpu = max(0.5 * env["start_rpu"], 0.6 * rpu + 0.4 * measured)
            t = sim_time(tick)
            row = {
                "pk": f"tick#{tick:06d}", "run_id": cfg["run_id"], "tick": tick,
                "sim_ts": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "sim_day": tick // 24 + 1,
                "sim_hour": t.hour, "sim_dow": t.weekday(), "profile": cfg["profile"],
                "planned": planned, "users": users, "visits": visits, "attempt": attempt,
                "wall_start": wall_start, "wall_end": wall_end,
                "ec2_state": "running", "ec2_running": 1,  # this program only runs while the VM does
                **stats,
            }
            st.put(row)
            last = tick + 1 >= total
            st.update("cfg", next_tick=tick + 1, status="done" if last else "running",
                      done_at=int(time.time()) if last else 0)
            log(f"hour {tick}: planned {planned}, shoppers {users}, requests {stats['attempted']}, ok {stats['ok']}, "
                f"5xx {stats['http_5xx']}, p95 {stats['p95_ms']} ms")
        except Exception as e:  # a hiccup (network, table): this hour is simply played again
            log(f"hour {tick} not recorded ({type(e).__name__}: {e}); retrying")
            sleep(5)


def main():
    from gevent import monkey

    monkey.patch_all()  # before boto3 and Locust load
    import gevent

    from state import State

    env = _env()
    st = State(env["state_table"])
    cfg = wait_for_cfg(st, env["wait_for_cfg"], gevent.sleep)
    os.environ.setdefault("USER_SEED", str(cfg["seed"]))  # shoppers' own randomness follows the run's seed
    return run(env, st, LocustEngine(env), sleep=gevent.sleep)


if __name__ == "__main__":
    sys.exit(main())
