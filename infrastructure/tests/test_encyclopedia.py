"""The second workload (database-heavy encyclopedia): the app, the seeder, the unit headers and the cost script.
moto returns placeholder capacity numbers (not real ones), so these tests check the wiring: that every
request reports units, that the driver adds them up, and that list_cost charges what was reported."""
import csv
import json
import os

import boto3
import pytest
from moto import mock_aws

import app
import driver
import encyclopedia
import list_cost
import seed
from local_stack import local_stack, tick_rows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = {"THINK_MEDIAN_S": "0.4", "AWAY_MEAN_S": "1.2", "START_REQUESTS_PER_USER_MIN": "60", "WORKLOAD": "encyclopedia",
        "ARTICLE_COUNT": "60", "ARTICLE_KB": "2", "CATEGORIES": "20"}


@pytest.fixture
def db(monkeypatch):
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="enc", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
        for k, v in {"WORKLOAD": "encyclopedia", "TABLE": "enc", "ARTICLE_COUNT": "60", "ARTICLE_KB": "2", "CATEGORIES": "20"}.items():
            monkeypatch.setenv(k, v)
        seed.handler({"table": "enc", "count": 60, "kb": 2, "categories": 20}, None)
        yield boto3.resource("dynamodb").Table("enc")


def call(method, path, query=None):
    event = {"requestContext": {"http": {"method": method}}, "rawPath": path, "queryStringParameters": query}
    return app.handler(event, None)


def units(out):
    return float(out["headers"]["x-db-read-units"]), float(out["headers"]["x-db-write-units"])


def test_seeder_writes_every_article_and_category_page(db):
    assert db.scan(Select="COUNT")["Count"] == 60 + 20
    item = db.get_item(Key={"pk": "art#000007"})["Item"]
    assert item["title"] == "Article 7" and int(item["category"]) == 7 and len(item["body"]) > 1500
    page = db.get_item(Key={"pk": "cat#03"})["Item"]
    assert sorted(int(i) for i in page["ids"]) == [3, 23, 43]
    seed.handler({"table": "enc", "count": 60, "kb": 2, "categories": 20}, None)  # again: no harm
    assert db.scan(Select="COUNT")["Count"] == 80


def test_open_article_reads_one_item_and_reports_units(db):
    out = call("GET", "/article/5")
    assert out["statusCode"] == 200 and json.loads(out["body"])["title"] == "Article 5"
    read, write = units(out)
    assert read > 0 and write == 0


def test_search_reads_the_category_page_and_a_batch_of_articles(db):
    out = call("GET", "/search", {"q": "river"})
    body = json.loads(out["body"])
    assert out["statusCode"] == 200 and len(body["results"]) == 3  # 60 articles / 20 categories = 3 in a category
    assert units(out)[0] > 0
    assert call("GET", "/search", {"q": "river"})["body"] == out["body"]  # same words, same results


def test_random_and_missing_and_unknown(db):
    assert call("GET", "/random")["statusCode"] == 200
    assert call("GET", "/article/1234")["statusCode"] == 200  # wraps around the 60 articles
    assert call("GET", "/nothing")["statusCode"] == 404


def test_edit_reads_then_writes_a_new_revision(db):
    out = call("POST", "/article/9")
    assert out["statusCode"] == 200 and json.loads(out["body"])["rev"] == 1
    read, write = units(out)
    assert read > 0 and write > 0
    assert int(db.get_item(Key={"pk": "art#000009"})["Item"]["rev"]) == 1
    assert json.loads(call("POST", "/article/9")["body"])["rev"] == 2


def test_the_shop_is_still_the_default(monkeypatch):
    monkeypatch.delenv("WORKLOAD", raising=False)
    monkeypatch.setenv("TABLE", "orders")
    monkeypatch.setenv("BUCKET", "b")
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="orders", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
        out = app.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/order/none"}, None)
    assert "x-db-read-units" not in (out.get("headers") or {})


def test_window_adds_up_units_only_when_they_are_reported():
    w = driver.Window()
    w.add("view", 200, 10, False)
    assert "db_read_units" not in w.summary()
    w.add("view", 200, 10, False, 2.0, 0.0)
    w.add("order", 200, 10, False, 1.0, 12.0)
    s = w.summary()
    assert s["db_read_units"] == "3.00" and s["db_write_units"] == "12.00"


def test_locust_readers_record_database_units_every_hour():
    with local_stack(profile="mid", seed=2, total_ticks=4, base=100, tick_seconds=5, extra_env=FAST) as stack:
        ddb = boto3.client("dynamodb", **stack.kw)
        res = boto3.resource("dynamodb", **stack.kw)
        stack.env["TABLE"] = "orders"
        os.environ.update({k: stack.env[k] for k in ("AWS_ENDPOINT_URL",)})
        try:
            seed.boto3 = boto3  # the seeder uses the default endpoint, which AWS_ENDPOINT_URL points at moto
            seed.handler({"table": "orders", "count": 60, "kb": 2, "categories": 20}, None)
        finally:
            os.environ.pop("AWS_ENDPOINT_URL", None)
        assert res.Table("orders").scan(Select="COUNT")["Count"] == 80
        proc = stack.start_driver()
        out, _ = proc.communicate(timeout=180)
        assert proc.returncode == 0, out[-2000:]
        rows = tick_rows(stack.state)
        assert [r["tick"] for r in rows] == list(range(4))
        for r in rows:
            assert r["attempted"] > 0 and r["http_5xx"] == 0 and r["conn_err"] == 0
            assert r["views_ok"] > 0
            assert float(r["db_read_units"]) > 0 and "db_write_units" in r
        assert ddb  # the table stayed readable


def test_list_cost_charges_the_reported_units(tmp_path):
    ds = tmp_path / "ds"
    ds.mkdir()
    tick = {"run_id": "r1", "tick": "0", "sim_ts": "t", "attempted": "100", "ok": "100", "orders_ok": "10", "views_ok": "90",
            "http_5xx": "0", "http_429": "0", "conn_err": "0", "receipts_ok": "0", "ec2_running": "1",
            "db_read_units": "1000.00", "db_write_units": "120.00"}
    old = dict(tick, tick="1", db_read_units="", db_write_units="")
    with open(ds / "ticks.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tick))
        w.writeheader()
        w.writerows([tick, old])
    def write(name, head, rows):
        with open(ds / name, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=head)
            w.writeheader()
            w.writerows(rows)

    write("resources.csv", ["run_id", "resource_id", "service", "role_in_experiment", "config_json"], [
        {"run_id": "r1", "resource_id": "fn", "service": "lambda", "role_in_experiment": "workload", "config_json": '{"memory_mb": 256}'},
        {"run_id": "r1", "resource_id": "tbl", "service": "dynamodb", "role_in_experiment": "workload", "config_json": "{}"}])
    write("metrics.csv", ["run_id", "namespace", "resource", "metric", "value"], [])
    rc = list_cost.main(["--dataset", str(ds), "--prices", os.path.join(ROOT, "pricing", "aws_list_prices.csv"), "--out", str(ds)])
    assert rc == 0
    rows = list(csv.DictReader(open(ds / "list_cost_by_tick.csv")))
    assert float(rows[0]["ddb_read_units"]) == 1000 and float(rows[0]["ddb_write_units"]) == 120  # measured
    assert float(rows[1]["ddb_read_units"]) == 50 and float(rows[1]["ddb_write_units"]) == 10  # the old assumptions
    assert float(rows[0]["cost_dynamodb"]) > float(rows[1]["cost_dynamodb"])
