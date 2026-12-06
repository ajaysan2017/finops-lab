"""Simulated shoppers: the user behaviour that Locust plays against the app.

The demand curve (profiles.py) says how many requests an hour should see. This file decides what the
people behind those requests do. Each Locust "user" is one shopper who, again and again:

  1. arrives and follows one of three kinds of visit
       buyer      places an order, looks it up once or twice while "waiting", sometimes orders again
       returning  checks on an earlier order a few times (places one first if it has none)
       impulse    places one order and leaves
  2. pauses between actions like a person would (think time, log-normal: usually a few seconds,
     sometimes much longer)
  3. goes away for a while before the next visit

How many shoppers are active at once is set by the driver (driver.py) from the demand curve. Requests
therefore come from behaviour instead of being counted out by a formula. Everything random here is
seeded per user, so the same seed gives the same kind of crowd (the exact timing still varies).
"""
import itertools
import json
import math
import os
import random

import gevent
from locust import HttpUser, constant, task

RECEIPT_FRACTION = float(os.environ.get("RECEIPT_FRACTION", "0.2"))  # share of orders that store a receipt
USER_SEED = int(os.environ.get("USER_SEED", "1"))
THINK_MEDIAN_S = float(os.environ.get("THINK_MEDIAN_S", "4"))        # typical pause between actions
THINK_SPREAD = 0.6                                                    # log-normal sigma: how uneven pauses are
THINK_MAX_S = 30.0
AWAY_MEAN_S = float(os.environ.get("AWAY_MEAN_S", "12"))             # typical time away between visits

VISIT_KINDS = (("buyer", 0.45), ("returning", 0.35), ("impulse", 0.20))

_user_numbers = itertools.count(1)
SHARED = {"visits": 0}  # read and reset by the driver


class Shopper(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.rng = random.Random(f"{USER_SEED}:shopper:{next(_user_numbers)}")
        self.orders = []

    # ------------------------------------------------------------ behaviour

    def think(self):
        pause = self.rng.lognormvariate(math.log(THINK_MEDIAN_S), THINK_SPREAD)
        gevent.sleep(min(THINK_MAX_S, max(0.5, pause)))

    def place_order(self):
        wants_receipt = self.rng.random() < RECEIPT_FRACTION
        body = {"qty": 1 + int(self.rng.expovariate(1.2)), "receipt": wants_receipt}
        with self.client.post("/order", data=json.dumps(body), headers={"content-type": "application/json"},
                              name="POST /order", context={"kind": "order", "receipt": wants_receipt},
                              catch_response=True) as r:
            if r.status_code == 200:
                try:
                    order_id = r.json().get("id")
                except ValueError:
                    order_id = None
                if order_id:
                    self.orders = (self.orders + [order_id])[-5:]
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    def look_up_order(self):
        if not self.orders:
            return
        order_id = self.rng.choice(self.orders)
        with self.client.get(f"/order/{order_id}", name="GET /order/[id]",
                             context={"kind": "view", "receipt": False}, catch_response=True) as r:
            if r.status_code == 200:
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    @task
    def visit(self):
        SHARED["visits"] += 1
        kind = self.rng.choices([k for k, _ in VISIT_KINDS], [w for _, w in VISIT_KINDS])[0]
        if kind == "returning" and not self.orders:
            kind = "buyer"
        if kind in ("buyer", "impulse"):
            self.place_order()
        if kind == "buyer":
            for _ in range(self.rng.randint(1, 2)):
                self.think()
                self.look_up_order()
            if self.rng.random() < 0.3:
                self.think()
                self.place_order()
        elif kind == "returning":
            for _ in range(self.rng.randint(1, 4)):
                self.look_up_order()
                self.think()
        gevent.sleep(self.rng.expovariate(1.0 / AWAY_MEAN_S))
