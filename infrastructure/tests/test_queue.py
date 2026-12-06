"""The run queue: which runs it plans, that it keeps to the limit, and that it stops at a failed deploy."""
import os
import stat

import queue_runs


def fake_deploy(tmp_path, fail_on=None):
    log = tmp_path / "deployed.txt"
    script = tmp_path / "deploy.sh"
    script.write_text(f'#!/bin/bash\necho "$@" >> {log}\n' +
                      (f'case "$*" in *{fail_on}*) exit 3;; esac\n' if fail_on else ""))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(queue_runs, "ROOT", str(tmp_path))
    (tmp_path / "terraform").mkdir()


def test_plan_has_34_runs_interleaved_and_skips_the_done_ones():
    runs = queue_runs.plan(12, ["steady", "mid", "volatile"], {"mid2", "volatile1"}, "ecommerce")
    names = [r["name"] for r in runs]
    assert len(names) == 34 and len(set(names)) == 34
    assert names[:4] == ["loc-steady1", "loc-mid1", "loc-steady2", "loc-vol2"]
    assert "loc-mid2" not in names and "loc-vol1" not in names
    assert {r["profile"] for r in runs[:6]} == {"steady", "mid", "volatile"}


def test_keeps_to_the_limit_and_starts_everything_in_the_end(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    script, log = fake_deploy(tmp_path)
    counts = iter([4, 3, 4, 2, 0, 0, 0, 0, 0, 0])
    monkeypatch.setattr(queue_runs, "running_vms", lambda region: next(counts))
    rc = queue_runs.main(["--seeds", "2", "--skip", "", "--deploy-script", str(script), "--poll-minutes", "0",
                          "--settle-seconds", "0", "--max-at-once", "4", "--yes"])
    assert rc == 0
    lines = log.read_text().splitlines()
    assert len(lines) == 6 and "--name loc-steady1" in lines[0] and "--yes" in lines[0] and "--workload ecommerce" in lines[0]
    assert (tmp_path / "queue_started.txt").read_text().split() == [f"loc-{n}" for n in
                                                                    ["steady1", "mid1", "vol1", "steady2", "mid2", "vol2"]]


def test_a_second_start_skips_what_was_started_and_a_failure_stops_the_queue(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    (tmp_path / "queue_started.txt").write_text("loc-steady1\n")
    (tmp_path / "terraform" / "terraform.tfstate.d" / "personal-loc-mid1").mkdir(parents=True)
    script, log = fake_deploy(tmp_path, fail_on="loc-steady2")
    monkeypatch.setattr(queue_runs, "running_vms", lambda region: 0)
    rc = queue_runs.main(["--seeds", "3", "--skip", "mid2,volatile1", "--deploy-script", str(script), "--poll-minutes", "0",
                          "--settle-seconds", "0", "--yes"])
    assert rc == 1
    lines = log.read_text().splitlines()
    assert "loc-steady1" not in " ".join(lines) and "loc-mid1" not in " ".join(lines)
    assert len(lines) == 1 and "loc-steady2" in lines[0]  # it stopped at the failed deploy
    assert "loc-steady2" not in (tmp_path / "queue_started.txt").read_text()
