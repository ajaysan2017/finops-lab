"""Simulated readers: the user behaviour that Locust plays against the encyclopedia.

Same idea as shopper.py: the demand curve says how many requests an hour should see, and this file decides
what the people behind them do. Each Locust "user" is one reader who, again and again:

  1. arrives and follows one of four kinds of visit
       browser     opens a few articles one after another
       researcher  searches, opens some of the results, sometimes searches again
       skimmer     hits "random article" and reads what comes up
       editor      (rare) opens an article, edits it, looks at it again
  2. pauses between actions like a person would (log-normal think time)
  3. goes away for a while before the next visit

Which articles get opened is not uniform: a few are very popular and most are rarely read (a Zipf curve,
as for real encyclopedias), so the same hot pages are read again and again.

How many readers are active at once is set by the driver (driver.py) from the demand curve.
"""
import itertools
import math
import os
import random

import gevent
from locust import HttpUser, constant, task

ARTICLE_COUNT = int(os.environ.get("ARTICLE_COUNT", "2000"))
USER_SEED = int(os.environ.get("USER_SEED", "1"))
THINK_MEDIAN_S = float(os.environ.get("THINK_MEDIAN_S", "4"))
THINK_SPREAD = 0.6
THINK_MAX_S = 30.0
AWAY_MEAN_S = float(os.environ.get("AWAY_MEAN_S", "12"))
ZIPF_S = 0.9

VISIT_KINDS = (("browser", 0.45), ("researcher", 0.33), ("skimmer", 0.19), ("editor", 0.03))
QUERIES = ("history of rivers", "mountain energy", "cloud storage", "language and music", "garden harbour",
           "desert forest", "market culture", "planet science", "signal pattern", "bridge engine")

_user_numbers = itertools.count(1)
SHARED = {"visits": 0}  # read and reset by the driver

_CUM = []


def _popularity():
    """Cumulative Zipf weights over the article numbers (built once)."""
    if not _CUM or len(_CUM) != ARTICLE_COUNT:
        _CUM.clear()
        total = 0.0
        for rank in range(1, ARTICLE_COUNT + 1):
            total += 1.0 / (rank ** ZIPF_S)
            _CUM.append(total)
    return _CUM


class Reader(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.rng = random.Random(f"{USER_SEED}:reader:{next(_user_numbers)}")
        self.seen = []

    # ------------------------------------------------------------ behaviour

    def think(self):
        pause = self.rng.lognormvariate(math.log(THINK_MEDIAN_S), THINK_SPREAD)
        gevent.sleep(min(THINK_MAX_S, max(0.5, pause)))

    def pick_article(self):
        return self.rng.choices(range(ARTICLE_COUNT), cum_weights=_popularity())[0]

    def _get(self, path, name):
        with self.client.get(path, name=name, context={"kind": "view", "receipt": False}, catch_response=True) as r:
            if r.status_code == 200:
                r.success()
                try:
                    return r.json()
                except ValueError:
                    return {}
            r.failure(f"HTTP {r.status_code}")
            return {}

    def open_article(self, i=None):
        i = self.pick_article() if i is None else i
        self._get(f"/article/{i}", "GET /article/[n]")
        self.seen = (self.seen + [i])[-5:]
        return i

    def search(self):
        q = self.rng.choice(QUERIES)
        out = self._get(f"/search?q={q.replace(' ', '+')}", "GET /search")
        return [r["id"] for r in out.get("results", []) if "id" in r]

    def random_article(self):
        self._get("/random", "GET /random")

    def edit_article(self, i):
        with self.client.post(f"/article/{i}", data="{}", headers={"content-type": "application/json"},
                              name="POST /article/[n]", context={"kind": "order", "receipt": False},
                              catch_response=True) as r:
            if r.status_code == 200:
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    @task
    def visit(self):
        SHARED["visits"] += 1
        kind = self.rng.choices([k for k, _ in VISIT_KINDS], [w for _, w in VISIT_KINDS])[0]
        if kind == "browser":
            for _ in range(self.rng.randint(2, 4)):
                self.open_article()
                self.think()
        elif kind == "researcher":
            for _ in range(self.rng.randint(1, 2)):
                results = self.search()
                self.think()
                for i in results[: self.rng.randint(1, 3)]:
                    self.open_article(i)
                    self.think()
        elif kind == "skimmer":
            for _ in range(self.rng.randint(1, 3)):
                self.random_article()
                self.think()
        else:  # editor
            i = self.open_article()
            self.think()
            self.edit_article(i)
            self.think()
            self.open_article(i)
        gevent.sleep(self.rng.expovariate(1.0 / AWAY_MEAN_S))
