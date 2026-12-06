"""A whole student stack on this computer: a fake AWS (moto server), the app behind a local HTTP port,
and the real driver (Locust) as a separate process. Used by the tests and by scripts/demo_driver.py."""
import contextlib
import os
import socket
import subprocess
import sys
import time
import urllib.request

import logging

import boto3

logging.getLogger("werkzeug").setLevel(logging.ERROR)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LAMBDA = os.path.join(ROOT, "lambda")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def local_stack(profile="mid", seed=1, total_ticks=6, base=300, tick_seconds=2, extra_env=None):
    from moto.server import ThreadedMotoServer

    aws_port, api_port = free_port(), free_port()
    server = ThreadedMotoServer(port=aws_port, verbose=False)
    server.start()
    endpoint = f"http://127.0.0.1:{aws_port}"
    urllib.request.urlopen(urllib.request.Request(endpoint + "/moto-api/reset", method="POST"), timeout=10).read()  # clean slate
    env = {**os.environ, "AWS_ENDPOINT_URL": endpoint, "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
           "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1", "TABLE": "orders", "BUCKET": "data-bucket",
           "STATE_TABLE": "state", "API_BASE": f"http://127.0.0.1:{api_port}", "BASE_REQUESTS": str(base),
           "TICK_SECONDS": str(tick_seconds), "RECEIPT_FRACTION": "0.2", "PYTHONUNBUFFERED": "1", **(extra_env or {})}
    kw = dict(endpoint_url=endpoint, region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb, s3 = boto3.client("dynamodb", **kw), boto3.client("s3", **kw)
    for t in ("orders", "state"):
        ddb.create_table(TableName=t, KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    s3.create_bucket(Bucket="data-bucket")
    state = boto3.resource("dynamodb", **kw).Table("state")
    state.put_item(Item={"pk": "cfg", "run_id": "t-1", "account_hash": "t", "profile": profile, "seed": seed,
                         "assignment_source": "test", "demand_source": "test", "total_ticks": total_ticks,
                         "next_tick": 0, "status": "running", "created_at": int(time.time()), "done_at": 0, "lock_until": 0})
    api = subprocess.Popen([sys.executable, os.path.join(HERE, "fake_api_server.py"), str(api_port)], env=env)
    for _ in range(100):  # wait until the fake API accepts connections
        try:
            socket.create_connection(("127.0.0.1", api_port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)

    class Stack:
        pass

    stk = Stack()
    stk.env, stk.state, stk.endpoint, stk.api_base = env, state, endpoint, env["API_BASE"]
    stk.kw = kw

    def start_driver():
        return subprocess.Popen([sys.executable, "-I", "-c",
                                 f"import sys; sys.path.insert(0, {LAMBDA!r}); import driver; sys.exit(driver.main())"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    stk.start_driver = start_driver
    try:
        yield stk
    finally:
        api.terminate()
        server.stop()


def tick_rows(state):
    items = state.scan()["Items"]
    rows = [{k: (int(v) if hasattr(v, "as_tuple") else v) for k, v in i.items()} for i in items if i["pk"].startswith("tick#")]
    return sorted(rows, key=lambda r: r["tick"])
