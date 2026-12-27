"""Exercise a dedicated evaluation deployment via its public HTTP contracts."""

import argparse
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import random
import sys
import time
from uuid import uuid4
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

from apps.payments.signatures import make_signature
from scripts.mock_payment import build_body


def latency_stats(samples):
    values = sorted(samples)
    if not values:
        return {"samples": 0, "average_seconds": None, "p95_seconds": None}
    return {"samples": len(values), "average_seconds": round(sum(values) / len(values), 3),
            "p95_seconds": round(values[math.ceil(.95 * len(values)) - 1], 3)}


@dataclass
class SimOrder:
    id: str
    customer: dict
    pickup: dict
    delivery: dict
    ready_at: float | None = None
    assigned_at: float | None = None
    assigned_riders: set = field(default_factory=set)
    accepted_offer_ids: set = field(default_factory=set)
    delivered: bool = False


class Simulator:
    def __init__(self, args, secret, client):
        self.args = args
        self.secret = secret
        self.client = client
        self.limit = asyncio.Semaphore(args.concurrency)
        self.poll_limit = asyncio.Semaphore(max(1, args.concurrency // 3))
        self.ping_limit = asyncio.Semaphore(max(1, args.concurrency // 3))
        self.random = random.Random(args.seed)
        self.run_id = uuid4().hex
        self.actors = {}
        self.orders = {}
        self.active = defaultdict(set)
        self.errors = Counter()
        self.expected_conflicts = Counter()
        self.request_counts = Counter()
        self.create_sent_at = []
        self.capacity_violations = set()
        self.seen_offers = set()
        self.tasks = set()
        self.stop = asyncio.Event()
        self.started = time.monotonic()

    async def request(self, method, path, label, actor=None, expected=(200,), headers=None, late=False, **kwargs):
        headers = dict(headers or {})
        if actor:
            headers["Authorization"] = f"Bearer {actor['token']}"
        try:
            async def send():
                async with self.limit:
                    self.request_counts[label] += 1
                    if label == "create":
                        self.create_sent_at.append(time.monotonic())
                    return await self.client.request(method, path, headers=headers, **kwargs)
            background_limit = {"offers": self.poll_limit, "ping": self.ping_limit}.get(label)
            if background_limit is None:
                response = await send()
            else:
                # Polls/pings must not monopolize every HTTP connection and
                # delay payments, status transitions or time-critical accepts.
                async with background_limit:
                    response = await send()
            if late and response.status_code == 409:
                self.expected_conflicts[label] += 1
                return None
            if response.status_code not in expected:
                # Record only known machine codes, never provider error bodies,
                # user text, credentials or arbitrary remote response content.
                known = {"offer_expired", "offer_unavailable", "rider_unavailable", "payment_required", "order_conflict",
                         "validation_error", "permission_denied", "not_authenticated", "location_unavailable"}
                try:
                    code = response.json().get("error", {}).get("code")
                except (ValueError, AttributeError):
                    code = None
                suffix = f":{code}" if isinstance(code, str) and code in known else ""
                self.errors[f"{label}:HTTP_{response.status_code}{suffix}"] += 1
                return None
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.errors[f"{label}:{type(exc).__name__}"] += 1
            return None

    def nearby(self):
        return {"lat": 17.385 + self.random.uniform(-.004, .004),
                "lng": 78.4867 + self.random.uniform(-.004, .004)}

    async def create_order(self, index, start):
        await asyncio.sleep(max(0, start + index * self.args.duration / self.args.orders - time.monotonic()))
        customer = self.random.choice(self.actors["customers"])
        restaurant = self.random.choice(self.actors["restaurants"])
        data = await self.request("POST", "/api/orders", "create", customer, expected=(201,),
                                  headers={"Idempotency-Key": f"sim-{self.run_id}-{index}"},
                                  json={"restaurant_id": restaurant["id"], "items": ["Simulator meal"],
                                        "total": "450.00", "delivery": self.nearby()})
        if not data:
            return
        order_id = data["id"]
        order = SimOrder(order_id, customer, data["pickup"], data["delivery"])
        self.orders[order_id] = order
        raw = build_body(f"evt_sim_{self.run_id}_{index}", order_id, Decimal("450.00"))
        paid = await self.request("POST", "/api/payments/webhook", "payment", content=raw,
                                  headers={"Content-Type": "application/json",
                                           "X-Signature": make_signature(self.secret, int(time.time()), raw)})
        if not paid:
            return
        path = f"/api/orders/{order_id}/status"
        if not await self.request("POST", path, "restaurant_accept", restaurant, json={"status": "ACCEPTED"}):
            return
        # Timestamp before the READY request; a rider may accept before its response returns.
        order.ready_at = time.monotonic()
        if not await self.request("POST", path, "ready", restaurant, json={"status": "READY"}):
            order.ready_at = None

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        return task

    async def accept(self, rider, offer, late=False):
        if late:
            # First observation is no earlier than offer creation: +31s is late.
            await asyncio.sleep(31)
        order = self.orders[offer["order_id"]]
        rider_id = rider["id"]
        response = await self.request("POST", f"/api/riders/{rider_id}/offers/{offer['offer_id']}/accept",
                                      "late_accept" if late else "offer_accept", rider, late=late)
        if not response:
            return
        if late:
            self.errors["late_accept:UNEXPECTED_SUCCESS"] += 1
        if response.get("order_id") != order.id or response.get("rider_id") != rider_id:
            self.errors["offer_accept:INVALID_RESPONSE"] += 1
            return
        order.assigned_riders.add(rider_id)
        order.accepted_offer_ids.add(offer["offer_id"])
        if order.assigned_at is None:
            order.assigned_at = time.monotonic()
        self.active[rider_id].add(order.id)
        if len(self.active[rider_id]) > rider["capacity"]:
            self.capacity_violations.add(rider_id)
        await asyncio.sleep(self.args.pickup_seconds)
        path = f"/api/orders/{order.id}/status"
        if not await self.request("POST", path, "pickup", rider, json={"status": "PICKED_UP"}):
            return
        await asyncio.sleep(self.args.delivery_seconds)
        # Remove the observed active assignment only after successful delivery.
        if await self.request("POST", path, "deliver", rider, json={"status": "DELIVERED"}):
            self.active[rider_id].discard(order.id)
            order.delivered = True

    async def rider_pings(self, rider, index, mode):
        await asyncio.sleep(index / self.args.riders * self.args.ping_seconds)
        position = self.nearby()
        start = time.monotonic()
        next_ping = start
        while not self.stop.is_set():
            if mode == "offline" and time.monotonic() - start >= self.args.offline_after:
                return
            active = self.active[rider["id"]]
            if active:
                target = self.orders[next(iter(active))].delivery
                position = {key: position[key] + (target[key] - position[key]) * .25 for key in position}
            else:
                position = self.nearby()
            await self.request("POST", f"/api/riders/{rider['id']}/location", "ping", rider, json=position)
            next_ping += self.args.ping_seconds
            if next_ping < time.monotonic():
                next_ping = time.monotonic()
            await asyncio.sleep(max(0, next_ping - time.monotonic()))

    async def rider_poll(self, rider, index, mode):
        await asyncio.sleep(index / self.args.riders * self.args.poll_seconds)
        while not self.stop.is_set():
            data = await self.request("GET", f"/api/riders/{rider['id']}/offers", "offers", rider)
            for offer in (data or {}).get("offers", []):
                if offer["order_id"] not in self.orders or offer["offer_id"] in self.seen_offers:
                    continue
                self.seen_offers.add(offer["offer_id"])
                if mode not in {"ignore", "offline"}:
                    self.spawn(self.accept(rider, offer, late=mode == "late"))
            await asyncio.sleep(self.args.poll_seconds)

    async def run(self):
        self.actors = await self.request("POST", "/api/eval/actors", "actors", expected=(201,),
                                         json={"riders": self.args.riders, "restaurants": self.args.restaurants,
                                               "customers": self.args.customers, "near": {"lat": 17.385, "lng": 78.4867},
                                               "rider_capacity": self.args.capacity})
        if not self.actors:
            raise RuntimeError(f"Actor creation failed ({dict(self.errors)}); check ENABLE_EVAL_ACTORS and API connectivity.")
        print(f"Created {self.args.riders} riders; scheduling {self.args.orders} orders over {self.args.duration:g}s.", file=sys.stderr, flush=True)
        modes = ["ignore"] * self.args.ignore_riders + ["offline"] * self.args.offline_riders + ["late"] * self.args.late_riders
        modes += ["normal"] * (self.args.riders - len(modes))
        self.random.shuffle(modes)
        loops = []
        for index, (rider, mode) in enumerate(zip(self.actors["riders"], modes)):
            loops += [asyncio.create_task(self.rider_pings(rider, index, mode)), asyncio.create_task(self.rider_poll(rider, index, mode))]
        try:
            # Allow a five-second location warmup before starting order traffic.
            start = time.monotonic() + self.args.ping_seconds
            await asyncio.gather(*(self.create_order(index, start) for index in range(self.args.orders)))
            print(f"Order arrival tasks finished: {len(self.orders)} created; draining deliveries.", file=sys.stderr, flush=True)
            deadline = max(time.monotonic(), start + self.args.duration) + self.args.drain_seconds
            while time.monotonic() < deadline:
                if len(self.orders) == self.args.orders and all(o.delivered for o in self.orders.values()) and all(t.done() for t in self.tasks):
                    break
                await asyncio.sleep(.5)
        finally:
            self.stop.set()
            for task in [*loops, *self.tasks]:
                if not task.done():
                    task.cancel()
            outcomes = await asyncio.gather(*loops, *self.tasks, return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, Exception):
                    self.errors[f"task:{type(outcome).__name__}"] += 1
        # Reconcile final states from the customer-authorized endpoint.
        async def reconcile(order):
            data = await self.request("GET", f"/api/orders/{order.id}", "reconcile", order.customer)
            if data:
                if data.get("assigned_rider_id"):
                    order.assigned_riders.add(data["assigned_rider_id"])
                order.delivered = data["status"] == "DELIVERED"
        await asyncio.gather(*(reconcile(order) for order in self.orders.values()))
        return self.report()

    def report(self):
        orders = list(self.orders.values())
        return {"run_id": self.run_id, "requested_orders": self.args.orders, "riders": self.args.riders,
                "arrival_window_seconds": self.args.duration, "elapsed_seconds": round(time.monotonic() - self.started, 2),
                "actual_create_submission_span_seconds": round(max(self.create_sent_at) - min(self.create_sent_at), 3) if self.create_sent_at else None,
                "orders_created": len(orders), "orders_assigned": sum(bool(o.assigned_riders) for o in orders),
                "orders_delivered": sum(o.delivered for o in orders), "orders_pending": sum(not o.delivered for o in orders),
                "dispatch_latency_observed": latency_stats([o.assigned_at - o.ready_at for o in orders if o.ready_at is not None and o.assigned_at is not None]),
                "duplicate_assignments_observed": sum(len(o.assigned_riders) > 1 or len(o.accepted_offer_ids) > 1 for o in orders),
                "capacity_violations_observed_riders": len(self.capacity_violations), "offers_observed": len(self.seen_offers),
                "expired_offers": None, "expected_late_conflicts": dict(self.expected_conflicts),
                "api_errors": sum(self.errors.values()), "error_breakdown": dict(self.errors),
                "requests_sent": dict(self.request_counts),
                "observation_scope": "Client-observed responses; historical assignment/capacity invariants require database audit. Observed dispatch timing includes HTTP latency; overlapping response times can overstate observed active capacity."}


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["default", "stress"], default="default")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int)
    parser.add_argument("--duration", type=float, help="Order arrival window in seconds (stress: 120)")
    parser.add_argument("--restaurants", type=int, default=5)
    parser.add_argument("--customers", type=int, default=20)
    parser.add_argument("--capacity", type=int, default=2)
    parser.add_argument("--ping-seconds", type=float, default=5)
    parser.add_argument("--poll-seconds", type=float, default=2)
    parser.add_argument("--pickup-seconds", type=float, default=2)
    parser.add_argument("--delivery-seconds", type=float, default=5)
    parser.add_argument("--drain-seconds", type=float, default=90)
    parser.add_argument("--concurrency", type=int, default=24)
    parser.add_argument("--ignore-riders", type=int, default=0)
    parser.add_argument("--offline-riders", type=int, default=0)
    parser.add_argument("--late-riders", type=int, default=0)
    parser.add_argument("--offline-after", type=float, default=10)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--audit-db", action="store_true", help="Read the SAME evaluation PostgreSQL database after the run")
    parser.add_argument("--output", type=Path, help="Write JSON metrics (no tokens/keys)")
    args = parser.parse_args(argv)
    if args.orders is None:
        args.orders = 300 if args.scenario == "stress" else 200
    if args.duration is None:
        args.duration = 120 if args.scenario == "stress" else 60
    if min(args.riders, args.orders, args.customers, args.restaurants, args.capacity, args.concurrency) < 1 or args.riders + args.customers + args.restaurants > 1000 or args.capacity > 100:
        parser.error("Positive counts required; maximum 1000 actors and capacity 100.")
    if min(args.ignore_riders, args.offline_riders, args.late_riders) < 0 or args.ignore_riders + args.offline_riders + args.late_riders >= args.riders:
        parser.error("Fault rider counts must be nonnegative and leave at least one normal rider.")
    times = [args.duration, args.ping_seconds, args.poll_seconds, args.pickup_seconds, args.delivery_seconds, args.drain_seconds, args.offline_after]
    if not all(math.isfinite(t) and t > 0 for t in times):
        parser.error("All timing parameters must be finite and positive.")
    return args


async def simulate(args, secret):
    # Loopback traffic is local and should not use a system HTTP/SOCKS proxy.
    loopback = urlsplit(args.base_url).hostname in {"127.0.0.1", "localhost", "::1"}
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=30,
                                 trust_env=not loopback,
                                 limits=httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)) as client:
        simulator = Simulator(args, secret, client)
        report = await simulator.run()
        return report, simulator


def main(argv=None):
    args = options(argv)
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET")
    if not secret:
        raise SystemExit("Set PAYMENT_WEBHOOK_SECRET privately before running.")
    report, simulator = asyncio.run(simulate(args, secret))
    if args.audit_db:
        from scripts.simulator_audit import audit_simulation
        report["database_audit"] = audit_simulation(simulator.run_id, simulator.actors, set(simulator.orders))
        report["expired_offers"] = report["database_audit"]["expired_offers"]
    output = json.dumps(report, indent=2)
    print(output)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    audit = report.get("database_audit", {})
    return int(bool(report["api_errors"] or report["duplicate_assignments_observed"] or report["capacity_violations_observed_riders"]
                    or report["orders_created"] != args.orders or report["orders_pending"] or audit.get("violations")))


if __name__ == "__main__":
    raise SystemExit(main())
