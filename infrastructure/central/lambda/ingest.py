"""Central ingest (runs in the project owner's always-on personal AWS account).

POST /ingest   store one batch of rows from a student stack in S3
POST /assign   hand out the next balanced (profile, seed) so the design stays balanced

Both need the shared key in the `x-api-key` header. Object keys are deterministic,
so a batch that is re-sent overwrites itself instead of duplicating.
"""
import hmac
import json
import os
import re
import time

import boto3
from botocore.exceptions import ClientError

PROFILES = ("steady", "mid", "volatile")
DATASETS = {"runs", "resources", "ticks", "metrics", "cost_explorer", "ec2_inventory"}
MAX_BODY = 250_000
MAX_ROWS = 5000
RUN_RE = re.compile(r"^[a-f0-9]{12}-\d{9,11}$")
HASH_RE = re.compile(r"^[a-f0-9]{12}$")
BATCH_RE = re.compile(r"^[A-Za-z0-9_.=-]{1,80}$")


def _resp(code, body):
    return {"statusCode": code, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}


def _authorised(event):
    sent = (event.get("headers") or {}).get("x-api-key", "")
    key = os.environ.get("INGEST_KEY", "")
    return bool(key) and hmac.compare_digest(str(sent).encode(), key.encode())


def _ingest(body):
    try:
        doc = json.loads(body)
    except ValueError:
        return _resp(400, {"error": "body is not JSON"})
    problems = []
    if doc.get("dataset") not in DATASETS:
        problems.append("dataset")
    if not RUN_RE.match(str(doc.get("run_id", ""))):
        problems.append("run_id")
    if not HASH_RE.match(str(doc.get("account_hash", ""))):
        problems.append("account_hash")
    if not BATCH_RE.match(str(doc.get("batch_id", ""))):
        problems.append("batch_id")
    cols, rows = doc.get("columns"), doc.get("rows")
    if not (isinstance(cols, list) and cols and len(cols) <= 40 and all(isinstance(c, str) for c in cols)):
        problems.append("columns")
    if not (isinstance(rows, list) and len(rows) <= MAX_ROWS and all(isinstance(r, list) and len(r) == len(cols or []) for r in rows)):
        problems.append("rows")
    if problems:
        return _resp(400, {"error": "invalid fields", "fields": problems})
    if not doc["run_id"].startswith(doc["account_hash"]):
        return _resp(400, {"error": "run_id does not belong to account_hash"})

    doc["received_at"] = int(time.time())
    key = f"raw/dataset={doc['dataset']}/account={doc['account_hash']}/run={doc['run_id']}/{doc['batch_id']}.json"
    boto3.client("s3").put_object(Bucket=os.environ["CENTRAL_BUCKET"], Key=key,
                                  Body=json.dumps(doc, separators=(",", ":")).encode(),
                                  ContentType="application/json")
    return _resp(200, {"ok": True, "key": key, "rows": len(rows)})


def _assign(body):
    try:
        ah = str(json.loads(body).get("account_hash", ""))
    except ValueError:
        ah = ""
    if not HASH_RE.match(ah):
        return _resp(400, {"error": "account_hash"})
    table = boto3.resource("dynamodb").Table(os.environ["ASSIGN_TABLE"])
    existing = table.get_item(Key={"pk": ah}, ConsistentRead=True).get("Item")
    if existing:
        return _resp(200, {"profile": existing["profile"], "seed": int(existing["seed"]), "slot": int(existing["slot"])})
    n = int(table.update_item(Key={"pk": "__counter__"}, UpdateExpression="ADD n :one",
                              ExpressionAttributeValues={":one": 1}, ReturnValues="UPDATED_NEW")["Attributes"]["n"])
    slot = n - 1
    item = {"pk": ah, "slot": slot, "profile": PROFILES[slot % 3], "seed": slot // 3 + 1, "assigned_at": int(time.time())}
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        item = table.get_item(Key={"pk": ah}, ConsistentRead=True)["Item"]  # lost a race; keep the winner
    return _resp(200, {"profile": item["profile"], "seed": int(item["seed"]), "slot": int(item["slot"])})


def handler(event, context):
    if not _authorised(event):
        return _resp(401, {"error": "bad or missing key"})
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return _resp(400, {"error": "send plain JSON"})
    if len(body.encode()) > MAX_BODY:
        return _resp(413, {"error": "body too large"})
    path = (event.get("rawPath") or "").rstrip("/")
    if path.endswith("/ingest"):
        return _ingest(body)
    if path.endswith("/assign"):
        return _assign(body)
    return _resp(404, {"error": "unknown path"})
