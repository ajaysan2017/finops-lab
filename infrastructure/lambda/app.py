"""Workload application: the thing whose cost the experiment measures.

This file is the online shop (workload "ecommerce"). With WORKLOAD=encyclopedia the same function serves
encyclopedia.py instead (a read-heavy database app); see that file.

Two kinds of request, and the cost model assumes exactly this unit of work for each:
  POST /order        place an order: one DynamoDB write, one DynamoDB read, and (when the
                     user asks for a receipt) one small S3 object.
  GET  /order/<id>   look an order up: one DynamoDB read.
Every request is one API Gateway request and one Lambda run.
"""
import json
import os
import time
import uuid

import boto3


def _tables():
    return boto3.resource("dynamodb").Table(os.environ["TABLE"]), boto3.client("s3")


def _method_and_path(event):
    http = (event.get("requestContext") or {}).get("http") or {}
    return (http.get("method") or "POST").upper(), event.get("rawPath") or "/"


def _view(table, order_id):
    item = table.get_item(Key={"pk": order_id}).get("Item")
    out = {"ok": True, "found": bool(item)}
    if item:
        out["qty"] = int(item.get("qty", 1))
    return {"statusCode": 200, "headers": {"content-type": "application/json"}, "body": json.dumps(out)}


def handler(event, context):
    if os.environ.get("WORKLOAD", "ecommerce") == "encyclopedia":
        import encyclopedia
        return encyclopedia.handler(event, context)
    table, s3 = _tables()
    method, path = _method_and_path(event)
    if method == "GET":
        return _view(table, path.rstrip("/").rsplit("/", 1)[-1])
    body = {}
    raw = event.get("body")
    if raw:
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}

    order_id = str(uuid.uuid4())
    table.put_item(Item={"pk": order_id, "ts": int(time.time()), "qty": int(body.get("qty", 1))})
    found = bool(table.get_item(Key={"pk": order_id}).get("Item"))

    receipt = False
    bucket = os.environ.get("BUCKET", "")
    if body.get("receipt") and bucket:
        size = int(os.environ.get("RECEIPT_BYTES", "2048"))
        doc = {"order": order_id, "ts": int(time.time()), "pad": ""}
        doc["pad"] = "x" * max(0, size - len(json.dumps(doc)))
        key = time.strftime("receipts/%Y/%m/%d/", time.gmtime()) + order_id + ".json"
        s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(doc).encode(), ContentType="application/json")
        receipt = True

    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps({"ok": True, "id": order_id, "found": found, "receipt": receipt}),
    }
