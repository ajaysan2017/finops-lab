"""Second workload: an online encyclopedia. Mostly reading from a database.

The shop (app.py) is cheap on the database and busy on Lambda and API Gateway. This app is the opposite
on purpose: every page is a big database item (about 12 KB), so the database is what the bill is about.

Requests (all one API Gateway request and one Lambda run, like the shop):
  GET  /article/<n>        open an article: 1 database read of a ~12 KB item
  GET  /search?q=<words>   search: read a category page, then fetch 5 articles in one batch
  GET  /random             open a random article (same cost as opening one)
  POST /article/<n>        edit an article: read it, then write a new version (~12 KB write)

Every response carries two headers, x-db-read-units and x-db-write-units: the database capacity the
request really used, as DynamoDB reports it (ReturnConsumedCapacity). The load driver adds them up per
simulated hour, so the cost script charges the measured units instead of assuming a size.

The articles are made up by make_article() and are the same for every account (they only depend on the
article number), so every run reads the same encyclopedia. seed.py writes them when the stack is deployed.
"""
import hashlib
import json
import os
import random
import time

import boto3

WORDS = ("cloud server network storage memory cache index query record table volume region cluster node "
         "queue stream balance traffic request response latency throughput capacity billing usage forecast "
         "history science nature river mountain energy planet language music garden harbour engine bridge "
         "market season culture island desert forest theory method result system signal pattern archive").split()


def settings():
    e = os.environ
    return {
        "count": int(e.get("ARTICLE_COUNT", "2000")),
        "kb": float(e.get("ARTICLE_KB", "12")),
        "categories": int(e.get("CATEGORIES", "20")),
        "results": int(e.get("SEARCH_RESULTS", "5")),
    }


def article_key(i):
    return f"art#{int(i):06d}"


def category_key(c):
    return f"cat#{int(c):02d}"


def category_of(i, categories):
    return int(i) % categories


def make_text(i, size, rev=0):
    """Deterministic filler text of about `size` characters."""
    rng = random.Random(f"article:{i}:{rev}")
    parts, n = [], 0
    while n < size:
        w = rng.choice(WORDS)
        parts.append(w)
        n += len(w) + 1
    return " ".join(parts)[:size]


def make_article(i, kb, categories, rev=0):
    c = category_of(i, categories)
    return {"pk": article_key(i), "title": f"Article {int(i)}", "category": c, "rev": rev,
            "ts": 0, "body": make_text(i, max(100, int(kb * 1024) - 160), rev)}


def make_category_page(c, count, categories):
    return {"pk": category_key(c), "ids": [i for i in range(count) if category_of(i, categories) == c]}


def _units(resp):
    cc = resp.get("ConsumedCapacity")
    if not cc:
        return 0.0
    if isinstance(cc, dict):
        cc = [cc]
    return float(sum(float(c.get("CapacityUnits", 0)) for c in cc))


def _query(event):
    q = event.get("queryStringParameters")
    if q:
        return q
    raw = event.get("rawQueryString") or ""
    out = {}
    for pair in raw.split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            out[k] = v
    return out


def _reply(code, body, read_units=0.0, write_units=0.0):
    return {"statusCode": code,
            "headers": {"content-type": "application/json",
                        "x-db-read-units": f"{read_units:.2f}", "x-db-write-units": f"{write_units:.2f}"},
            "body": json.dumps(body)}


def _hash(text):
    return int(hashlib.sha1(text.encode()).hexdigest()[:8], 16)


def _open_article(table, s, i):
    resp = table.get_item(Key={"pk": article_key(i)}, ReturnConsumedCapacity="TOTAL")
    item = resp.get("Item")
    if not item:
        return _reply(404, {"ok": False, "error": "no such article"}, _units(resp))
    return _reply(200, {"ok": True, "id": int(i), "title": item["title"], "category": int(item["category"]),
                        "rev": int(item["rev"]), "bytes": len(item["body"]), "intro": item["body"][:160]},
                  _units(resp))


def _search(table, s, ddb, q):
    c = _hash(q) % s["categories"]
    page = table.get_item(Key={"pk": category_key(c)}, ReturnConsumedCapacity="TOTAL")
    read = _units(page)
    ids = [int(x) for x in (page.get("Item") or {}).get("ids", [])]
    if not ids:
        return _reply(404, {"ok": False, "error": "nothing found"}, read)
    start = _hash(q + ":page") % len(ids)
    picked = [ids[(start + k) % len(ids)] for k in range(min(s["results"], len(ids)))]
    resp = ddb.batch_get_item(RequestItems={table.name: {"Keys": [{"pk": article_key(i)} for i in picked]}},
                              ReturnConsumedCapacity="TOTAL")
    read += _units(resp)
    found = resp.get("Responses", {}).get(table.name, [])
    return _reply(200, {"ok": True, "category": c,
                        "results": [{"id": int(it["pk"].split("#")[1]), "title": it["title"]} for it in found]}, read)


def _edit(table, s, i):
    got = table.get_item(Key={"pk": article_key(i)}, ReturnConsumedCapacity="TOTAL")
    read = _units(got)
    old = got.get("Item")
    if not old:
        return _reply(404, {"ok": False, "error": "no such article"}, read)
    rev = int(old["rev"]) + 1
    item = make_article(i, s["kb"], s["categories"], rev)
    item["ts"] = int(time.time())
    put = table.put_item(Item=item, ReturnConsumedCapacity="TOTAL")
    return _reply(200, {"ok": True, "id": int(i), "rev": rev}, read, _units(put))


def handler(event, context):
    s = settings()
    ddb = boto3.resource("dynamodb")
    table = ddb.Table(os.environ["TABLE"])
    http = (event.get("requestContext") or {}).get("http") or {}
    method = (http.get("method") or "GET").upper()
    path = (event.get("rawPath") or "/").rstrip("/") or "/"
    parts = [p for p in path.split("/") if p]
    try:
        if parts[:1] == ["article"] and len(parts) == 2 and parts[1].isdigit():
            i = int(parts[1]) % s["count"]
            return _edit(table, s, i) if method in ("POST", "PUT") else _open_article(table, s, i)
        if parts == ["search"]:
            return _search(table, s, ddb, _query(event).get("q", "") or "home")
        if parts == ["random"]:
            return _open_article(table, s, random.randrange(s["count"]))
    except (KeyError, ValueError):
        return _reply(400, {"ok": False, "error": "bad request"})
    return _reply(404, {"ok": False, "error": "unknown path"})
