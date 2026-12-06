"""Small helpers over the control table (one DynamoDB table, hash key `pk`).

Items used:
  cfg                run configuration and progress (next_tick, status, lock)
  tick#NNNNNN        one row per finished simulated hour
  attempt#NNNNNN     how many times a tick was started (retries after a lab stop)
  collector          upload cursors and Cost Explorer bookkeeping

Only ints and strings are stored (no floats), so nothing needs Decimal handling.
"""
import hashlib

import boto3
from botocore.exceptions import ClientError


def account_hash(account_id):
    """Short stable pseudonym used everywhere in the dataset instead of the account id."""
    return hashlib.sha256(str(account_id).encode()).hexdigest()[:12]


def to_plain(item):
    """Convert DynamoDB Decimals to int/str so items serialise to JSON."""
    out = {}
    for k, v in item.items():
        out[k] = int(v) if hasattr(v, "as_tuple") else v
    return out


class State:
    def __init__(self, table_name):
        self.ddb = boto3.resource("dynamodb")
        self.t = self.ddb.Table(table_name)

    def get(self, pk):
        item = self.t.get_item(Key={"pk": pk}, ConsistentRead=True).get("Item")
        return to_plain(item) if item else None

    def put(self, item):
        self.t.put_item(Item=item)

    def put_if_absent(self, item):
        """Create the item; return True if we created it, False if it already existed."""
        try:
            self.t.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def incr(self, pk, field="n"):
        r = self.t.update_item(
            Key={"pk": pk},
            UpdateExpression="ADD #f :one",
            ExpressionAttributeNames={"#f": field},
            ExpressionAttributeValues={":one": 1},
            ReturnValues="UPDATED_NEW",
        )
        return int(r["Attributes"][field])

    def acquire_lock(self, pk, now, seconds):
        """Take a time-limited lock on an existing item. False if someone holds it."""
        try:
            self.t.update_item(
                Key={"pk": pk},
                UpdateExpression="SET lock_until = :new",
                ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(lock_until) OR lock_until < :now)",
                ExpressionAttributeValues={":new": int(now + seconds), ":now": int(now)},
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def release_lock(self, pk):
        self.t.update_item(Key={"pk": pk}, UpdateExpression="SET lock_until = :z", ExpressionAttributeValues={":z": 0})

    def update(self, pk, **fields):
        names = {f"#{k}": k for k in fields}
        values = {f":{k}": v for k, v in fields.items()}
        expr = "SET " + ", ".join(f"#{k} = :{k}" for k in fields)
        self.t.update_item(
            Key={"pk": pk},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def get_many(self, pks):
        """Fetch many items by key (100 per request). Returns the items that exist,
        in the order asked. Callers that need a gap-free prefix must check for gaps."""
        keys = list(pks)
        found = {}
        for i in range(0, len(keys), 100):
            req = {self.t.name: {"Keys": [{"pk": k} for k in keys[i:i + 100]], "ConsistentRead": True}}
            for _ in range(3):  # retry unprocessed keys a few times
                resp = self.ddb.batch_get_item(RequestItems=req)
                for item in resp["Responses"].get(self.t.name, []):
                    found[item["pk"]] = to_plain(item)
                req = resp.get("UnprocessedKeys") or {}
                if not req:
                    break
        return [found[k] for k in keys if k in found]
