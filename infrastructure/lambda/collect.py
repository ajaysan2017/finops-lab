"""Collector: ships what happened in this account to the central store.

Runs every 10 minutes (only succeeds while the lab is open). Every upload is
idempotent: batches have deterministic ids, and cursors only advance after the
central store acknowledged the batch. Datasets sent:

  runs, resources   once at the start (and `runs` again when the run finishes)
  ticks             the per-simulated-hour workload log
  metrics           CloudWatch one-minute metrics for every resource
  cost_explorer     Cost Explorer daily usage/cost by service and usage type
                    (a fresh snapshot every few hours, so its lag is visible)
  ec2_inventory     the stack's VM: type, vCPU, RAM, OS, disks, state (hourly snapshot;
                    no IP addresses are recorded, so the dataset can be made public)
"""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import boto3

from state import State

TICK_COLS = ["tick", "sim_ts", "sim_day", "sim_hour", "sim_dow", "profile", "planned", "users", "visits",
             "attempted", "attempt", "ok", "orders_ok", "views_ok", "http_429", "http_5xx", "http_4xx", "conn_err",
             "receipts_flagged", "receipts_ok", "p50_ms", "p95_ms", "p99_ms", "wall_start", "wall_end",
             "ec2_state", "ec2_running", "db_read_units", "db_write_units"]
METRIC_COLS = ["wall_ts", "namespace", "resource", "metric", "stat", "period_s", "value"]
CE_COLS = ["usage_date", "service", "usage_type", "usage_quantity", "usage_unit", "unblended_cost",
           "cost_unit", "estimated", "pulled_at"]
RUN_COLS = ["profile", "seed", "assignment_source", "demand_source", "load_driver", "environment", "workload", "region", "total_sim_hours", "sim_hours_per_tick",
            "sim_start_utc", "base_requests_per_sim_hour", "load_scale", "receipt_fraction",
            "status", "created_wall_utc", "finished_wall_utc"]
EC2_COLS = ["pulled_at", "instance_id", "name", "region", "az", "state", "instance_type", "vcpus", "memory_gib",
            "network", "arch", "platform", "ami_id", "ami_name", "storage_gib", "volume_types", "launch_time"]
RES_COLS = ["resource_id", "service", "resource_type", "role_in_experiment", "region", "config_json"]

_clients = {}


def client(name, **kw):
    key = (name, tuple(sorted(kw.items())))
    if key not in _clients:
        _clients[key] = boto3.client(name, **kw)
    return _clients[key]


def iso(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _env():
    e = os.environ
    return {
        "state_table": e["STATE_TABLE"], "orders_table": e["ORDERS_TABLE"], "bucket": e.get("BUCKET", ""),
        "api_id": e["API_ID"], "fn_api": e["FN_API"], "fn_gen": e["FN_GEN"], "fn_col": e["FN_COL"],
        "ingest_url": e.get("INGEST_URL", "").rstrip("/"), "ingest_key": e.get("INGEST_KEY", ""),
        "module_version": e.get("MODULE_VERSION", "dev"), "region": e.get("AWS_REGION", "us-east-1"),
        "lambda_memory": int(e.get("LAMBDA_MEMORY_MB", "512")), "lambda_runtime": e.get("LAMBDA_RUNTIME", "python3.12"),
        "lambda_arch": e.get("LAMBDA_ARCH", "x86_64"), "throttle_rps": int(e.get("API_THROTTLE_RPS", "100")),
        "base": float(e.get("BASE_REQUESTS", "600")), "load_scale": float(e.get("LOAD_SCALE", "1.0")),
        "receipt_fraction": float(e.get("RECEIPT_FRACTION", "0.2")),
        "ce_interval": int(e.get("CE_INTERVAL_S", "10800")), "ce_followup_days": int(e.get("CE_FOLLOWUP_DAYS", "4")),
        "metric_lag": int(e.get("METRIC_LAG_S", "300")), "max_window": int(e.get("MAX_WINDOW_S", "21600")),
        "chunk_rows": int(e.get("CHUNK_ROWS", "2000")),
        "ec2_id": e.get("EC2_INSTANCE_ID", ""), "ec2_type": e.get("EC2_TYPE", ""),
        "ec2_volume_gb": int(e.get("EC2_VOLUME_GB", "8")), "ec2_interval": int(e.get("EC2_INTERVAL_S", "3600")),
    }


# ------------------------------------------------------------------ transport

def post(env, path, payload):
    data = json.dumps(payload, separators=(",", ":")).encode()
    req = urllib.request.Request(env["ingest_url"] + path, data=data, method="POST",
                                 headers={"content-type": "application/json", "x-api-key": env["ingest_key"]})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 413):
                raise  # retrying cannot help
            last = e
        except Exception as e:  # network trouble: retry
            last = e
        time.sleep(1 + attempt)
    raise last


def send(env, cfg, dataset, batch_id, columns, rows):
    return post(env, "/ingest", {
        "dataset": dataset, "run_id": cfg["run_id"], "account_hash": cfg["account_hash"],
        "batch_id": batch_id, "module_version": env["module_version"], "columns": columns, "rows": rows,
    })


# ----------------------------------------------------------------- run + resources

def run_row(env, cfg, final):
    return [cfg["profile"], int(cfg["seed"]), cfg["assignment_source"], cfg.get("demand_source", "formula"),
            cfg.get("load_driver", "lambda"), cfg.get("environment", "learner_lab"), cfg.get("workload", "ecommerce"), env["region"], int(cfg["total_ticks"]), 1,
            "2026-01-05T00:00:00Z", env["base"], env["load_scale"], env["receipt_fraction"],
            cfg["status"], iso(int(cfg["created_at"])), iso(int(cfg["done_at"])) if final else ""]


def resource_rows(env):
    fn_cfg = {"memory_mb": env["lambda_memory"], "runtime": env["lambda_runtime"], "arch": env["lambda_arch"]}
    lam = f"lambda.{env['lambda_runtime']}.{env['lambda_arch']}"
    r = env["region"]
    vm = []
    if env["ec2_id"]:
        vm = [[env["ec2_id"], "ec2", f"ec2.{env['ec2_type']}.linux.x86_64", "workload", r,
               json.dumps({"instance_type": env["ec2_type"], "os": "Amazon Linux 2023", "tenancy": "shared",
                           "root_volume_gb": env["ec2_volume_gb"], "root_volume_type": "gp3",
                           "monitoring": "basic", "idle": False,
                           "runs_load_driver": True})]]
    return vm + [
        [env["fn_api"], "lambda", f"{lam}.{env['lambda_memory']}MB", "workload", r, json.dumps({**fn_cfg, "timeout_s": 10})],
        [env["fn_gen"], "lambda", f"{lam}.256MB", "overhead", r, json.dumps({**fn_cfg, "memory_mb": 256, "timeout_s": 60})],
        [env["fn_col"], "lambda", f"{lam}.256MB", "overhead", r, json.dumps({**fn_cfg, "memory_mb": 256, "timeout_s": 120})],
        [env["api_id"], "apigateway", "apigateway.http", "workload", r, json.dumps({"throttle_rps": env["throttle_rps"]})],
        [env["orders_table"], "dynamodb", "dynamodb.on-demand", "workload", r, json.dumps({"billing": "PAY_PER_REQUEST"})],
        [env["state_table"], "dynamodb", "dynamodb.on-demand", "overhead", r, json.dumps({"billing": "PAY_PER_REQUEST"})],
        [env["bucket"], "s3", "s3.standard", "workload", r, json.dumps({"storage_class": "STANDARD"})],
    ]


# ------------------------------------------------------------------- metrics

def metric_queries(env):
    qs = []
    for fn in (env["fn_api"], env["fn_gen"], env["fn_col"]):
        for m in ("Invocations", "Errors", "Throttles", "Duration"):
            qs.append({"namespace": "AWS/Lambda", "resource": fn, "metric": m, "stat": "Sum",
                       "dims": [{"Name": "FunctionName", "Value": fn}]})
    # HTTP API metrics are published under ApiId and/or ApiId+Stage. Ask for both
    # so a wrong guess about the dimension set cannot silently lose data.
    api = env["api_id"]
    for resource, dims in ((f"apigateway:{api}", [{"Name": "ApiId", "Value": api}]),
                           (f"apigateway:{api}:$default", [{"Name": "ApiId", "Value": api},
                                                           {"Name": "Stage", "Value": "$default"}])):
        for m in ("Count", "4xx", "5xx"):
            qs.append({"namespace": "AWS/ApiGateway", "resource": resource, "metric": m, "stat": "Sum", "dims": dims})
    for table in (env["orders_table"], env["state_table"]):
        for m in ("ConsumedReadCapacityUnits", "ConsumedWriteCapacityUnits"):
            qs.append({"namespace": "AWS/DynamoDB", "resource": table, "metric": m, "stat": "Sum",
                       "dims": [{"Name": "TableName", "Value": table}]})
    if env["ec2_id"]:  # basic monitoring publishes one data point per 5 minutes while the VM runs
        for m in ("CPUUtilization", "CPUCreditBalance"):
            qs.append({"namespace": "AWS/EC2", "resource": env["ec2_id"], "metric": m, "stat": "Average",
                       "period": 300, "dims": [{"Name": "InstanceId", "Value": env["ec2_id"]}]})
    return qs


def fetch_metrics(cw, queries, start, end, period=60):
    mdq = [{"Id": f"m{i}", "ReturnData": True, "MetricStat": {
        "Metric": {"Namespace": q["namespace"], "MetricName": q["metric"], "Dimensions": q["dims"]},
        "Period": q.get("period", period), "Stat": q["stat"]}} for i, q in enumerate(queries)]
    rows, token = [], None
    while True:
        kw = {"MetricDataQueries": mdq, "ScanBy": "TimestampAscending",
              "StartTime": datetime.fromtimestamp(start, tz=timezone.utc),
              "EndTime": datetime.fromtimestamp(end, tz=timezone.utc)}
        if token:
            kw["NextToken"] = token
        resp = cw.get_metric_data(**kw)
        for res in resp["MetricDataResults"]:
            q = queries[int(res["Id"][1:])]
            for ts, v in zip(res["Timestamps"], res["Values"]):
                rows.append([ts.strftime("%Y-%m-%dT%H:%M:%SZ"), q["namespace"], q["resource"], q["metric"],
                             q["stat"], q.get("period", period), round(float(v), 6)])
        token = resp.get("NextToken")
        if not token:
            break
    rows.sort()
    return rows


def storage_queries(env):
    b = env["bucket"]
    return [
        {"namespace": "AWS/S3", "resource": b, "metric": "BucketSizeBytes", "stat": "Average", "period": 86400,
         "dims": [{"Name": "BucketName", "Value": b}, {"Name": "StorageType", "Value": "StandardStorage"}]},
        {"namespace": "AWS/S3", "resource": b, "metric": "NumberOfObjects", "stat": "Average", "period": 86400,
         "dims": [{"Name": "BucketName", "Value": b}, {"Name": "StorageType", "Value": "AllStorageTypes"}]},
    ]


# ------------------------------------------------------------------ the VM

def ec2_inventory_rows(env, now):
    """One row describing the stack's VM. Only this instance is read, never the rest of the account,
    and IP addresses are left out on purpose."""
    ec2 = client("ec2")
    inst = ec2.describe_instances(InstanceIds=[env["ec2_id"]])["Reservations"][0]["Instances"][0]
    itype = inst["InstanceType"]
    spec = ec2.describe_instance_types(InstanceTypes=[itype])["InstanceTypes"][0]
    vol_ids = [m["Ebs"]["VolumeId"] for m in inst.get("BlockDeviceMappings", []) if "Ebs" in m]
    vols = ec2.describe_volumes(VolumeIds=vol_ids)["Volumes"] if vol_ids else []
    ami_name = ""
    try:
        images = ec2.describe_images(ImageIds=[inst["ImageId"]])["Images"]
        ami_name = images[0].get("Name", "") if images else ""
    except Exception:
        pass  # image may be deprecated or hidden; the id is still recorded
    name = next((t["Value"] for t in inst.get("Tags", []) if t["Key"] == "Name"), "")
    return [[iso(now), inst["InstanceId"], name, env["region"], inst["Placement"]["AvailabilityZone"],
             inst["State"]["Name"], itype, spec["VCpuInfo"]["DefaultVCpus"],
             round(spec["MemoryInfo"]["SizeInMiB"] / 1024, 2), spec["NetworkInfo"]["NetworkPerformance"],
             ",".join(spec["ProcessorInfo"]["SupportedArchitectures"]), inst.get("PlatformDetails", "Linux/UNIX"),
             inst["ImageId"], ami_name, sum(v["Size"] for v in vols), ",".join(sorted({v["VolumeType"] for v in vols})),
             inst["LaunchTime"].strftime("%Y-%m-%dT%H:%M:%SZ")]]


# -------------------------------------------------------------- cost explorer

def pull_ce(ce, now):
    today = datetime.fromtimestamp(now, tz=timezone.utc).date()
    period = {"Start": (today - timedelta(days=4)).isoformat(), "End": (today + timedelta(days=1)).isoformat()}
    pulled, rows, token = iso(now), [], None
    while True:
        # Credits and refunds are left out. Otherwise a free-credit account nets every cost to about zero
        # and the real bill is invisible (seen in the first personal-account runs).
        kw = {"TimePeriod": period, "Granularity": "DAILY", "Metrics": ["UnblendedCost", "UsageQuantity"],
              "Filter": {"Not": {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Credit", "Refund"]}}},
              "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}]}
        if token:
            kw["NextPageToken"] = token
        resp = ce.get_cost_and_usage(**kw)
        for day in resp["ResultsByTime"]:
            for g in day.get("Groups", []):
                m = g["Metrics"]
                rows.append([day["TimePeriod"]["Start"], g["Keys"][0], g["Keys"][1],
                             float(m["UsageQuantity"]["Amount"]), m["UsageQuantity"].get("Unit", ""),
                             float(m["UnblendedCost"]["Amount"]), m["UnblendedCost"].get("Unit", "USD"),
                             1 if day.get("Estimated") else 0, pulled])
        token = resp.get("NextPageToken")
        if not token:
            break
    return rows


# -------------------------------------------------------------------- handler

def handler(event, context):
    env = _env()
    now = int(time.time())
    st = State(env["state_table"])
    cfg = st.get("cfg")
    if not cfg:
        return {"skipped": "the generator has not started yet"}
    if not env["ingest_url"]:
        return {"skipped": "no ingest URL configured; data stays in this account"}
    st.put_if_absent({"pk": "collector", "ticks_cursor": 0, "metrics_cursor": int(cfg["created_at"]) // 60 * 60,
                      "last_ce_pull": 0, "last_ec2_pull": 0, "meta_sent": 0, "runs_final_sent": 0, "final": 0, "lock_until": 0})
    if not st.acquire_lock("collector", now, 240):
        return {"skipped": "another collector run is active"}
    out, errors = {}, {}
    try:
        col = st.get("collector")
        done = cfg["status"] == "done"

        def step(name, fn):
            try:
                out[name] = fn()
            except Exception as e:  # one failing step must not block the others
                errors[name] = f"{type(e).__name__}: {e}"[:300]

        def do_meta():
            if int(col["meta_sent"]):
                return "already sent"
            send(env, cfg, "runs", "r2-final" if done else "r1-start", RUN_COLS, [run_row(env, cfg, done)])
            send(env, cfg, "resources", "r1-start", RES_COLS, resource_rows(env))
            st.update("collector", meta_sent=1, runs_final_sent=1 if done else 0)
            return "sent"

        def do_final_run():
            if done and not int(col["runs_final_sent"]) and int(col["meta_sent"]):
                send(env, cfg, "runs", "r2-final", RUN_COLS, [run_row(env, cfg, True)])
                st.update("collector", runs_final_sent=1)
                return "sent"
            return "not needed"

        def do_ticks():
            cur, nxt = int(col["ticks_cursor"]), int(cfg["next_tick"])
            if nxt <= cur:
                return 0
            keys = [f"tick#{i:06d}" for i in range(cur, min(nxt, cur + 500))]
            good = []
            for i, item in enumerate(st.get_many(keys)):
                if item["pk"] != keys[i]:
                    break  # a gap: stop at the last gap-free tick
                good.append(item)
            if not good:
                return 0
            rows = [[it.get(c, "") for c in TICK_COLS] for it in good]
            send(env, cfg, "ticks", f"t{cur:06d}-{cur + len(good) - 1:06d}", TICK_COLS, rows)
            st.update("collector", ticks_cursor=cur + len(good))
            return len(good)

        def do_metrics():
            cw = client("cloudwatch")
            start = int(col["metrics_cursor"])
            end = min((now - env["metric_lag"]) // 60 * 60, start + env["max_window"])
            if end - start < 60:
                return 0
            rows = fetch_metrics(cw, metric_queries(env), start, end)
            size = env["chunk_rows"]
            for i in range(0, max(len(rows), 1), size):
                send(env, cfg, "metrics", f"m{start}-{end}-{i // size:02d}", METRIC_COLS, rows[i:i + size])
            st.update("collector", metrics_cursor=end)
            return len(rows)

        def do_storage():
            if not env["bucket"]:
                return 0
            end = now // 86400 * 86400 + 86400
            rows = fetch_metrics(client("cloudwatch"), storage_queries(env), end - 3 * 86400, end)
            if rows:
                day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d")
                send(env, cfg, "metrics", f"s3-{day}", METRIC_COLS, rows)
            return len(rows)

        def do_ec2():
            if not env["ec2_id"]:
                return "no VM in this stack"
            last = int(col.get("last_ec2_pull", 0))
            if done and last >= int(cfg["done_at"]):
                return "final snapshot already taken"
            if not done and now - last < env["ec2_interval"]:
                return "not due"
            rows = ec2_inventory_rows(env, now)
            stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M")
            send(env, cfg, "ec2_inventory", f"ec2-{stamp}", EC2_COLS, rows)
            st.update("collector", last_ec2_pull=now)
            return len(rows)

        def do_ce():
            follow_ok = (not done) or now < int(cfg["done_at"]) + env["ce_followup_days"] * 86400
            if not follow_ok:
                return "follow-up window over"
            if now - int(col["last_ce_pull"]) < env["ce_interval"]:
                return "not due"
            rows = pull_ce(client("ce", region_name="us-east-1"), now)
            stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M")
            send(env, cfg, "cost_explorer", f"ce-{stamp}", CE_COLS, rows)
            st.update("collector", last_ce_pull=now)
            return len(rows)

        step("meta", do_meta)
        step("ticks", do_ticks)
        step("metrics", do_metrics)
        step("storage", do_storage)
        step("ec2_inventory", do_ec2)
        step("cost_explorer", do_ce)
        step("final_run", do_final_run)

        col = st.get("collector")
        if (done and int(col["ticks_cursor"]) >= int(cfg["total_ticks"])
                and now >= int(cfg["done_at"]) + env["ce_followup_days"] * 86400 and not errors):
            st.update("collector", final=1)
            out["final"] = True
    finally:
        st.release_lock("collector")
    return {"ok": not errors, "done": out, "errors": errors}
