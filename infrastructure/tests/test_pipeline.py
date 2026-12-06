"""End-to-end test on simulated AWS (moto) with real HTTP between the pieces:

  conductor (gen) sets the run up; driver plays the hours -> API (app.handler) -> DynamoDB/S3
  (the driver is run with a stand-in for Locust here; the real Locust engine is tested in test_driver_locust.py)
  collector -> central ingest (ingest.handler) -> central S3
  build_dataset -> CSV tables -> list_cost -> ground truth
"""
import csv
import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import pytest
from moto import mock_aws

import app
import build_dataset
import collect
import driver
import gen
import ingest
import list_cost
from profiles import demand_source, planned_requests
from state import State

ACCT = "123456789012"
KEY = "test-key"
TICKS = 48


class Ctx:
    invoked_function_arn = f"arn:aws:lambda:us-east-1:{ACCT}:function:finops-lab-generator"


class Handler(BaseHTTPRequestHandler):
    def _serve(self, method):
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        event = {"body": body, "rawPath": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                 "requestContext": {"http": {"method": method}}}
        out = app.handler(event, None) if self.path.startswith("/order") else ingest.handler(event, None)
        data = out["body"].encode()
        self.send_response(out["statusCode"])
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self._serve("POST")

    def do_GET(self):
        self._serve("GET")

    def log_message(self, *a):
        pass


class FakeCW:
    """Returns numbers that agree with what the generator really sent."""

    def __init__(self, ok_total, attempted_total, orders_total=None):
        self.ok, self.att = ok_total, attempted_total
        self.orders = ok_total if orders_total is None else orders_total

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, ScanBy=None, NextToken=None):
        results = []
        for q in MetricDataQueries:
            m = q["MetricStat"]["Metric"]
            name, dims = m["MetricName"], {d["Name"]: d["Value"] for d in m["Dimensions"]}
            val = None
            if m["Namespace"] == "AWS/Lambda" and dims["FunctionName"] == "finops-lab-api":
                val = {"Invocations": self.ok, "Duration": self.ok * 50.0}.get(name)
            elif m["Namespace"] == "AWS/ApiGateway" and name == "Count" and "Stage" not in dims:
                val = self.att
            elif m["Namespace"] == "AWS/DynamoDB" and dims["TableName"] == "finops-lab-orders":
                val = {"ConsumedWriteCapacityUnits": self.orders}.get(name)
            ts = [StartTime + timedelta(seconds=60)] if val is not None else []
            results.append({"Id": q["Id"], "Timestamps": ts, "Values": [val] * len(ts), "StatusCode": "Complete"})
        return {"MetricDataResults": results}


class FakeCE:
    calls = []

    def get_cost_and_usage(self, **kw):
        FakeCE.calls.append(kw)
        return {"ResultsByTime": [{"TimePeriod": {"Start": "2026-10-15", "End": "2026-10-16"}, "Estimated": True, "Groups": [
            {"Keys": ["AWS Lambda", "Request"], "Metrics": {"UsageQuantity": {"Amount": "100", "Unit": "N/A"},
                                                             "UnblendedCost": {"Amount": "0", "Unit": "USD"}}}]}]}


@pytest.fixture
def world(monkeypatch):
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        for t in ("finops-lab-state", "finops-lab-orders", "finops-central-assignments"):
            ddb.create_table(TableName=t, KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                             AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
        gen._clients.clear()
        ec2 = boto3.client("ec2", region_name="us-east-1")
        vm = ec2.run_instances(
            ImageId="ami-12c6146b", InstanceType="t3.micro", MinCount=1, MaxCount=1,
            BlockDeviceMappings=[{"DeviceName": "/dev/xvda", "Ebs": {"VolumeSize": 8, "VolumeType": "gp3"}}],
            TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": "finops-lab-vm"}]}],
        )["Instances"][0]["InstanceId"]
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="finops-lab-data")
        s3.create_bucket(Bucket="finops-central")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        env = {
            "STATE_TABLE": "finops-lab-state", "ORDERS_TABLE": "finops-lab-orders", "TABLE": "finops-lab-orders",
            "BUCKET": "finops-lab-data", "CENTRAL_BUCKET": "finops-central", "ASSIGN_TABLE": "finops-central-assignments",
            "API_ID": "abc123", "FN_API": "finops-lab-api", "FN_GEN": "finops-lab-generator",
            "FN_COL": "finops-lab-collector", "INGEST_URL": base, "INGEST_KEY": KEY, "TOTAL_TICKS": str(TICKS),
            "BASE_REQUESTS": "600", "LOAD_SCALE": "0.02", "MODULE_VERSION": "test",
            "PROFILE": "auto", "SEED": "-1",
            "EC2_INSTANCE_ID": vm, "EC2_TYPE": "t3.micro", "EC2_VOLUME_GB": "8",
        }
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        yield {"base": base, "s3": s3, "st": State("finops-lab-state"), "ec2": ec2, "vm": vm}
        server.shutdown()


class StandInEngine:
    """Plays an hour the way the Locust engine does (same Window counts), over plain HTTP.
    Each 'shopper' places one order and looks it up; every fifth order asks for a receipt."""

    def __init__(self, base, fail_first=0):
        self.base, self.fail_first, self.calls = base, fail_first, 0

    def _call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, data=body, method=method)
        t0 = time.monotonic()
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read())
            return r.status, int((time.monotonic() - t0) * 1000), payload

    def play_hour(self, users):
        self.calls += 1
        if self.calls <= self.fail_first:
            raise RuntimeError("lab stopped")
        w, start = driver.Window(), int(time.time())
        for i in range(users):
            receipt = i % 5 == 0
            status, ms, out = self._call("POST", "/order", json.dumps({"qty": 1, "receipt": receipt}).encode())
            w.add("order", status, ms, receipt)
            status, ms, _ = self._call("GET", "/order/" + out["id"])
            w.add("view", status, ms, False)
        return w.summary(), users, start, int(time.time())

    def stop(self):
        pass


def drive_env():
    return {"state_table": "finops-lab-state", "host": "", "base": float(os.environ["BASE_REQUESTS"]),
            "load_scale": float(os.environ["LOAD_SCALE"]), "max_per_tick": 3600, "tick_seconds": 60.0,
            "max_users": 600, "start_rpu": 2.0, "wait_for_cfg": 5.0}


def run_generator(world, n=TICKS + 1, fail_first=0):
    """Conductor creates the run, then the driver plays it. Returns the final conductor answer."""
    gen.handler({}, Ctx())
    engine = StandInEngine(world["base"], fail_first=fail_first)
    driver.run(drive_env(), world["st"], engine, sleep=lambda s: None)
    return gen.handler({}, Ctx())


def list_keys(s3, bucket, prefix=""):
    keys, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        r = s3.list_objects_v2(**kw)
        keys += [o["Key"] for o in r.get("Contents", [])]
        token = r.get("NextContinuationToken")
        if not r.get("IsTruncated"):
            return keys


def tick_rows(st):
    return [st.get(f"tick#{i:06d}") for i in range(TICKS)]


def test_driver_plays_the_whole_simulated_period(world):
    assert run_generator(world)["status"] == "done"
    cfg = world["st"].get("cfg")
    assert cfg["status"] == "done" and cfg["next_tick"] == TICKS and cfg["done_at"] > 0
    assert (cfg["profile"], cfg["seed"], cfg["assignment_source"]) == ("steady", 1, "central")
    assert cfg["demand_source"].startswith("azure2019:") and cfg["load_driver"] == "locust"
    rows = tick_rows(world["st"])
    assert all(r["ok"] == r["attempted"] > 0 and r["attempt"] == 1 for r in rows)
    assert all(r["ok"] == r["orders_ok"] + r["views_ok"] and r["orders_ok"] == r["views_ok"] for r in rows)
    assert all((r["ec2_state"], r["ec2_running"]) == ("running", 1) for r in rows)
    # the plan follows the real demand curve of the assigned class
    assert [r["planned"] for r in rows] == [planned_requests("steady", 1, i, TICKS, 600, 0.02) for i in range(TICKS)]
    orders = boto3.client("dynamodb").scan(TableName="finops-lab-orders", Select="COUNT")["Count"]
    assert orders == sum(r["orders_ok"] for r in rows)
    receipts = list_keys(world["s3"], "finops-lab-data", "receipts/")
    assert len(receipts) == sum(r["receipts_ok"] for r in rows) > 0
    assert world["s3"].head_object(Bucket="finops-lab-data", Key=receipts[0])["ContentLength"] == 2048


def test_an_hour_interrupted_by_a_lab_stop_is_played_again(world):
    run_generator(world, fail_first=1)  # the first attempt at hour 0 fails, as if the VM had been stopped
    row = world["st"].get("tick#000000")
    assert row["attempt"] == 2
    assert world["st"].get("cfg")["next_tick"] == TICKS  # the clock did not skip or duplicate anything
    assert len(tick_rows(world["st"])) == TICKS


def test_conductor_does_not_play_traffic(world):
    gen.handler({}, Ctx())
    assert world["st"].get("cfg")["next_tick"] == 0
    assert world["st"].get("tick#000000") is None


def test_fixed_profile_and_seed_are_respected(world, monkeypatch):
    monkeypatch.setenv("PROFILE", "volatile")
    monkeypatch.setenv("SEED", "5")
    gen.handler({}, Ctx())
    cfg = world["st"].get("cfg")
    assert (cfg["profile"], cfg["seed"], cfg["assignment_source"]) == ("volatile", 5, "param")
    assert cfg["demand_source"] == demand_source("volatile", 5)


def test_falls_back_to_hash_assignment_when_central_is_unreachable(world, monkeypatch):
    monkeypatch.setattr(gen.time, "sleep", lambda s: None)
    monkeypatch.setenv("INGEST_URL", "http://127.0.0.1:1")
    gen.handler({}, Ctx())
    cfg = world["st"].get("cfg")
    assert cfg["assignment_source"] == "hash" and cfg["profile"] in ("steady", "mid", "volatile")


def test_app_stores_a_receipt_only_when_flagged(world):
    out = app.handler({"body": json.dumps({"qty": 1, "receipt": False})}, None)
    assert json.loads(out["body"])["receipt"] is False
    assert list_keys(world["s3"], "finops-lab-data", "receipts/") == []
    out = app.handler({"body": json.dumps({"qty": 1, "receipt": True})}, None)
    assert json.loads(out["body"])["receipt"] is True
    assert len(list_keys(world["s3"], "finops-lab-data", "receipts/")) == 1


def test_app_looks_an_order_up(world):
    placed = json.loads(app.handler({"body": json.dumps({"qty": 3})}, None)["body"])
    got = app.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/order/" + placed["id"]}, None)
    assert got["statusCode"] == 200 and json.loads(got["body"]) == {"ok": True, "found": True, "qty": 3}
    missing = app.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/order/nope"}, None)
    assert missing["statusCode"] == 200 and json.loads(missing["body"])["found"] is False


def test_ingest_rejects_bad_requests_and_is_idempotent(world):
    def call(path, body, key=KEY):
        return ingest.handler({"rawPath": path, "body": json.dumps(body) if not isinstance(body, str) else body,
                               "headers": {"x-api-key": key}}, None)

    good = {"dataset": "ticks", "run_id": "abcdef012345-1700000000", "account_hash": "abcdef012345",
            "batch_id": "t000000-000009", "columns": ["tick"], "rows": [[0], [1]]}
    assert call("/ingest", good, key="wrong")["statusCode"] == 401
    assert call("/ingest", good, key="")["statusCode"] == 401
    assert call("/ingest", {**good, "dataset": "secrets"})["statusCode"] == 400
    assert call("/ingest", {**good, "batch_id": "../../etc/x"})["statusCode"] == 400
    assert call("/ingest", {**good, "run_id": "ffffffffffff-1700000000"})["statusCode"] == 400  # run_id must match account
    assert call("/ingest", {**good, "rows": [[0, 1]]})["statusCode"] == 400  # wrong width
    assert call("/ingest", "x" * 300_000)["statusCode"] == 413
    assert call("/nope", good)["statusCode"] == 404
    first, second = call("/ingest", good), call("/ingest", good)
    assert first["statusCode"] == second["statusCode"] == 200
    assert len(list_keys(world["s3"], "finops-central", "raw/")) == 1  # re-send overwrote, did not duplicate


def test_assignment_is_balanced_and_stable(world):
    def assign(h):
        r = ingest.handler({"rawPath": "/assign", "body": json.dumps({"account_hash": h}), "headers": {"x-api-key": KEY}}, None)
        return json.loads(r["body"])

    hashes = [f"{i:012x}" for i in range(1, 7)]
    got = [assign(h) for h in hashes]
    assert [g["profile"] for g in got] == ["steady", "mid", "volatile"] * 2
    assert [g["seed"] for g in got] == [1, 1, 1, 2, 2, 2]
    assert assign(hashes[4]) == got[4]  # asking again returns the same answer


def test_full_pipeline_from_traffic_to_ground_truth(world, tmp_path, monkeypatch):
    run_generator(world)
    rows = tick_rows(world["st"])
    ok_total, att_total = sum(r["ok"] for r in rows), sum(r["attempted"] for r in rows)
    fakes = {"cloudwatch": FakeCW(ok_total, att_total, sum(r["orders_ok"] for r in rows)), "ce": FakeCE()}
    fakes["ec2"] = boto3.client("ec2", region_name="us-east-1")
    monkeypatch.setattr(collect, "client", lambda name, **kw: fakes[name])
    cfg = world["st"].get("cfg")
    world["st"].put({"pk": "collector", "ticks_cursor": 0, "metrics_cursor": int(time.time()) - 3600,
                     "last_ce_pull": 0, "meta_sent": 0, "runs_final_sent": 0, "final": 0, "lock_until": 0})

    result = collect.handler({}, None)
    assert result["ok"], result
    keys = list_keys(world["s3"], "finops-central", "raw/")
    datasets = {k.split("/")[1] for k in keys}
    assert datasets == {"dataset=runs", "dataset=resources", "dataset=ticks", "dataset=metrics", "dataset=cost_explorer",
                        "dataset=ec2_inventory"}
    assert world["st"].get("collector")["ticks_cursor"] == TICKS

    again = collect.handler({}, None)  # nothing new: must not re-upload ticks
    assert again["done"]["ticks"] == 0 and again["done"]["cost_explorer"] == "not due"
    assert again["done"]["ec2_inventory"] == "final snapshot already taken"
    assert len([k for k in list_keys(world["s3"], "finops-central", "raw/") if "dataset=ticks" in k]) == 1

    raw = tmp_path / "raw"
    for k in keys:
        dest = tmp_path / k
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(world["s3"].get_object(Bucket="finops-central", Key=k)["Body"].read())
    out = tmp_path / "dataset"
    assert build_dataset.main(["--raw", str(tmp_path / "raw"), "--out", str(out)]) == 0
    manifest = json.loads((out / "MANIFEST.json").read_text())
    assert manifest["ticks.csv"] == TICKS and manifest["runs.csv"] == 1 and manifest["resources.csv"] == 8
    assert manifest["ec2_inventory.csv"] == 1
    run = list(csv.DictReader(open(out / "runs.csv")))[0]
    assert run["run_id"] == cfg["run_id"] and run["status"] == "done" and run["finished_wall_utc"]  # final row won

    assert list_cost.main(["--dataset", str(out), "--prices", os.path.join(os.path.dirname(__file__), "..", "pricing", "aws_list_prices.csv"),
                           "--out", str(out)]) == 0
    by_run = list(csv.DictReader(open(out / "list_cost_by_run.csv")))[0]
    assert float(by_run["cost_total"]) > 0
    assert float(by_run["lambda_diff_pct"]) == 0 and float(by_run["apigw_diff_pct"]) == 0 and float(by_run["ddb_write_diff_pct"]) == 0

    vm = list(csv.DictReader(open(out / "ec2_inventory.csv")))[0]
    assert (vm["instance_id"], vm["instance_type"], vm["vcpus"], vm["memory_gib"], vm["storage_gib"]) == (
        world["vm"], "t3.micro", "2", "1.0", "8")
    assert vm["volume_types"] == "gp3" and vm["name"] == "finops-lab-vm"
    assert vm["state"] in ("stopping", "stopped")  # the conductor switches the VM off when the run is finished
    assert not [c for c in vm if "ip" in c.split("_")]  # no IP addresses in a dataset meant to be public
    assert float(by_run["ec2_running_hours"]) == TICKS
    assert float(by_run["cost_ec2"]) == pytest.approx(TICKS * 0.0104)
    assert float(by_run["cost_ebs"]) == pytest.approx(8 * 0.08 / 730 * TICKS)
    assert float(by_run["cost_total"]) == pytest.approx(
        sum(float(by_run[k]) for k in ("cost_lambda", "cost_apigw", "cost_dynamodb", "cost_s3", "cost_ec2", "cost_ebs")))


def test_collector_survives_an_unreachable_central_store_and_catches_up(world, monkeypatch):
    run_generator(world)
    fakes = {"cloudwatch": FakeCW(1, 1), "ce": FakeCE(), "ec2": boto3.client("ec2", region_name="us-east-1")}
    monkeypatch.setattr(collect, "client", lambda name, **kw: fakes[name])
    world["st"].put({"pk": "collector", "ticks_cursor": 0, "metrics_cursor": int(time.time()) - 3600,
                     "last_ce_pull": 0, "meta_sent": 0, "runs_final_sent": 0, "final": 0, "lock_until": 0})
    good = os.environ["INGEST_URL"]
    monkeypatch.setattr(collect.time, "sleep", lambda s: None)
    monkeypatch.setenv("INGEST_URL", "http://127.0.0.1:1")
    down = collect.handler({}, None)
    assert not down["ok"] and "ticks" in down["errors"]
    col = world["st"].get("collector")
    assert col["ticks_cursor"] == 0 and col["meta_sent"] == 0  # nothing marked as sent
    monkeypatch.setenv("INGEST_URL", good)
    up = collect.handler({}, None)
    assert up["ok"], up
    assert world["st"].get("collector")["ticks_cursor"] == TICKS


def test_conductor_starts_a_vm_the_lab_stopped(world):
    world["ec2"].stop_instances(InstanceIds=[world["vm"]])  # what the lab does when a session ends
    assert gen.handler({}, Ctx())["vm"] == "stopped>starting"
    state = world["ec2"].describe_instances(InstanceIds=[world["vm"]])["Reservations"][0]["Instances"][0]["State"]["Name"]
    assert state in ("pending", "running")
    assert gen.handler({}, Ctx())["vm"] == "running"


def test_conductor_stops_the_vm_once_the_run_is_finished(world):
    assert run_generator(world)["vm"].startswith("stopping")
    state = world["ec2"].describe_instances(InstanceIds=[world["vm"]])["Reservations"][0]["Instances"][0]["State"]["Name"]
    assert state in ("stopping", "stopped")


def test_a_vm_that_cannot_be_started_does_not_break_the_conductor(world, monkeypatch):
    class Denied:
        def describe_instances(self, **kw):
            return {"Reservations": [{"Instances": [{"State": {"Name": "stopped"}}]}]}

        def start_instances(self, **kw):
            raise RuntimeError("UnauthorizedOperation")

    monkeypatch.setattr(gen, "client", lambda name, **kw: Denied())
    out = gen.handler({}, Ctx())
    assert out["vm"] == "error:RuntimeError" and world["st"].get("cfg") is not None


def test_stack_without_a_vm_still_works(world, monkeypatch):
    monkeypatch.setenv("EC2_INSTANCE_ID", "")
    assert gen.handler({}, Ctx())["vm"] == "no-vm"


def test_run_records_where_it_happened(world, monkeypatch):
    gen.handler({}, Ctx())
    cfg = world["st"].get("cfg")
    assert cfg["environment"] == "learner_lab"  # the default: a student's lab account
    env = {"region": "us-east-1", "base": 600.0, "load_scale": 1.0, "receipt_fraction": 0.2}
    row = collect.run_row(env, cfg, False)
    assert len(row) == len(collect.RUN_COLS)
    assert row[collect.RUN_COLS.index("environment")] == "learner_lab"


def test_personal_account_runs_are_marked(world, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "personal_account")
    gen.handler({}, Ctx())
    cfg = world["st"].get("cfg")
    assert cfg["environment"] == "personal_account"
    env = {"region": "us-east-1", "base": 600.0, "load_scale": 1.0, "receipt_fraction": 0.2}
    row = collect.run_row(env, cfg, False)
    assert row[collect.RUN_COLS.index("environment")] == "personal_account"
    old = dict(cfg)
    old.pop("environment")  # a run made by an older version has no such field
    assert collect.run_row(env, old, False)[collect.RUN_COLS.index("environment")] == "learner_lab"


def test_run_records_which_application_it_ran(world, monkeypatch):
    monkeypatch.setenv("WORKLOAD", "encyclopedia")
    gen.handler({}, Ctx())
    cfg = world["st"].get("cfg")
    assert cfg["workload"] == "encyclopedia"
    env = {"region": "us-east-1", "base": 600.0, "load_scale": 1.0, "receipt_fraction": 0.2}
    assert collect.run_row(env, cfg, False)[collect.RUN_COLS.index("workload")] == "encyclopedia"
    old = dict(cfg)
    old.pop("workload")  # a run made by an older version
    assert collect.run_row(env, old, False)[collect.RUN_COLS.index("workload")] == "ecommerce"


def test_cost_explorer_pull_leaves_out_credits_and_refunds():
    FakeCE.calls.clear()
    rows = collect.pull_ce(FakeCE(), int(time.time()))
    assert rows and FakeCE.calls
    flt = FakeCE.calls[0]["Filter"]["Not"]["Dimensions"]
    assert flt["Key"] == "RECORD_TYPE" and set(flt["Values"]) == {"Credit", "Refund"}
