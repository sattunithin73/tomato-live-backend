import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from apps.payments.signatures import verify_signature
from scripts.simulator import SimOrder, Simulator, latency_stats, options
from scripts.simulator_audit import capacity_peaks


def test_presets_and_p95():
    default, stress = options([]), options(["--scenario", "stress"])
    assert (default.riders, default.orders, default.capacity, default.ping_seconds) == (100, 200, 2, 5)
    assert (stress.riders, stress.orders, stress.duration) == (100, 300, 120)
    assert latency_stats(range(1, 101)) == {"samples": 100, "average_seconds": 50.5, "p95_seconds": 95}
    assert latency_stats([])["p95_seconds"] is None
    with pytest.raises(SystemExit):
        options(["--riders", "2", "--ignore-riders", "2"])


def test_capacity_audit_releases_before_simultaneous_new_assignment():
    t = datetime.now(timezone.utc)
    later = t + timedelta(seconds=5)
    assert capacity_peaks([("r", t, later), ("r", later, None)]) == {"r": 1}
    assert capacity_peaks([("r", t, None), ("r", later, None), ("s", t, later)]) == {"r": 2, "s": 1}


def test_simulator_drives_signed_http_lifecycle_and_reports_observations():
    actors = {"riders": [{"id": "r", "token": "r-token", "capacity": 2}],
              "restaurants": [{"id": "restaurant", "token": "restaurant-token"}],
              "customers": [{"id": "customer", "token": "customer-token"}]}
    state = {"status": "PLACED", "paid": False, "assigned": False, "pings": 0}
    secret = "mock-only-secret"

    def handle(request):
        path = request.url.path
        auth = request.headers.get("Authorization")
        data = json.loads(request.content) if request.content else {}
        if path == "/api/eval/actors":
            assert auth is None and data["rider_capacity"] == 2
            return httpx.Response(201, json=actors)
        if path.endswith("/location"):
            assert auth == "Bearer r-token"
            state["pings"] += 1
            return httpx.Response(200, json={"ok": True})
        if path == "/api/orders":
            assert auth == "Bearer customer-token" and request.headers["Idempotency-Key"].startswith("sim-")
            return httpx.Response(201, json={"id": "order", "pickup": {"lat": 17.38, "lng": 78.48}, "delivery": data["delivery"]})
        if path == "/api/payments/webhook":
            assert verify_signature(secret, request.headers["X-Signature"], request.content)
            assert data["data"] == {"order_id": "order", "amount": 450}
            state["paid"] = True
            return httpx.Response(200, json={"ok": True})
        if path.endswith("/offers"):
            return httpx.Response(200, json={"offers": [{"offer_id": "offer", "order_id": "order"}] if state["status"] == "READY" and not state["assigned"] else []})
        if path.endswith("/offers/offer/accept"):
            assert auth == "Bearer r-token" and state["paid"]
            state["assigned"] = True
            return httpx.Response(200, json={"order_id": "order", "rider_id": "r", "status": "ACCEPTED"})
        if path.endswith("/status"):
            assert state["paid"]
            expected = {"PLACED": "ACCEPTED", "ACCEPTED": "READY", "READY": "PICKED_UP", "PICKED_UP": "DELIVERED"}
            assert expected[state["status"]] == data["status"]
            assert auth == ("Bearer restaurant-token" if data["status"] in {"ACCEPTED", "READY"} else "Bearer r-token")
            state["status"] = data["status"]
            return httpx.Response(200, json={"status": state["status"]})
        assert path == "/api/orders/order" and auth == "Bearer customer-token"
        return httpx.Response(200, json={"status": state["status"], "assigned_rider_id": "r"})

    async def run():
        args = options(["--orders", "1", "--riders", "1", "--restaurants", "1", "--customers", "1", "--duration", ".01",
                        "--poll-seconds", ".01", "--ping-seconds", ".01", "--pickup-seconds", ".01",
                        "--delivery-seconds", ".01", "--drain-seconds", "1"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://testserver") as client:
            report = await Simulator(args, secret, client).run()
        return report

    report = asyncio.run(run())
    assert state["pings"] > 1
    assert report["orders_created"] == report["orders_assigned"] == report["orders_delivered"] == 1
    assert report["api_errors"] == report["orders_pending"] == report["duplicate_assignments_observed"] == 0
    assert report["expired_offers"] is None and report["dispatch_latency_observed"]["samples"] == 1


def test_deliberate_late_accept_rejected_and_not_counted_as_assignment(monkeypatch):
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("scripts.simulator.asyncio.sleep", fake_sleep)
    rider = {"id": "r", "token": "r-token", "capacity": 2}

    def handle(request):
        assert request.url.path == "/api/riders/r/offers/offer/accept"
        return httpx.Response(409, json={"error": {"code": "offer_expired"}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://testserver") as client:
            sim = Simulator(options([]), "mock-only-secret", client)
            sim.orders["order"] = SimOrder("order", {}, {}, {})
            await sim.accept(rider, {"offer_id": "offer", "order_id": "order"}, late=True)
            return sim.report()

    report = asyncio.run(run())
    assert sleeps == [31]
    assert report["expected_late_conflicts"] == {"late_accept": 1}
    assert report["orders_assigned"] == report["api_errors"] == 0
