"""The real thing, on this computer: Locust shoppers -> the app -> a fake AWS, driven by driver.py.
Slow (about 30 s) because it plays real seconds. The think times are shortened so a 'simulated hour' of
a few seconds still behaves like a minute-long one."""
import time

from local_stack import local_stack, tick_rows

FAST = {"THINK_MEDIAN_S": "0.4", "AWAY_MEAN_S": "1.2", "START_REQUESTS_PER_USER_MIN": "60"}


def test_locust_shoppers_follow_the_demand_curve_and_record_every_hour():
    with local_stack(profile="mid", seed=2, total_ticks=6, base=100, tick_seconds=5, extra_env=FAST) as stack:
        proc = stack.start_driver()
        out, _ = proc.communicate(timeout=180)
        assert proc.returncode == 0, out[-2000:]
        rows = tick_rows(stack.state)
        assert [r["tick"] for r in rows] == list(range(6))
        for r in rows:
            assert r["attempted"] > 0 and r["ok"] == r["orders_ok"] + r["views_ok"]
            assert r["http_5xx"] == 0 and r["conn_err"] == 0
            assert r["views_ok"] > 0 and r["orders_ok"] > 0  # both kinds of visit happen
            assert (r["ec2_state"], r["ec2_running"]) == ("running", 1)
            assert 0 < r["p50_ms"] <= r["p95_ms"] <= r["p99_ms"]
        # after the first hours the number of shoppers has been tuned so requests land near the plan
        late = rows[2:]
        assert 0.6 < sum(r["attempted"] for r in late) / sum(r["planned"] for r in late) < 1.5
        assert stack.state.get_item(Key={"pk": "cfg"})["Item"]["status"] == "done"
        assert stack.state.get_item(Key={"pk": "attempt#000000"})["Item"]["n"] == 1


def test_driver_resumes_where_it_stopped_after_the_vm_is_stopped():
    with local_stack(profile="steady", seed=1, total_ticks=6, base=60, tick_seconds=4, extra_env=FAST) as stack:
        proc = stack.start_driver()
        deadline = time.time() + 120
        while time.time() < deadline and len(tick_rows(stack.state)) < 2:
            time.sleep(0.5)
        proc.kill()  # the lab stops the VM in the middle of an hour
        proc.wait()
        done_before = len(tick_rows(stack.state))
        assert 2 <= done_before < 6
        proc2 = stack.start_driver()  # VM comes back, service starts again
        out, _ = proc2.communicate(timeout=180)
        assert proc2.returncode == 0, out[-2000:]
        rows = tick_rows(stack.state)
        assert [r["tick"] for r in rows] == list(range(6))  # no gap, no duplicate
        assert rows[done_before]["attempt"] == 2 or rows[done_before - 1]["attempt"] >= 1
