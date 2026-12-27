"""Full HTTP/SSE smoke test for a dedicated evaluation deployment.

Creates persistent synthetic actors and one order. Never prints tokens or keys.
"""
import argparse
import json
import os
import time
from decimal import Decimal
from uuid import UUID, uuid4
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

from apps.payments.signatures import make_signature
from scripts.mock_payment import build_body


def run(base_url, secret, require_ai=False):
    near = {"lat": 17.385, "lng": 78.4867}
    host = urlsplit(base_url).hostname
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=40, trust_env=host not in ("localhost", "127.0.0.1")) as client:
        def request(method, path, actor=None, expected=200, **kwargs):
            headers = kwargs.pop("headers", {})
            if actor:
                headers["Authorization"] = "Bearer " + actor["token"]
            response = client.request(method, path, headers=headers, **kwargs)
            if response.status_code != expected:
                raise RuntimeError(f"{method} {path}: expected {expected}, received {response.status_code}")
            return response

        def check(condition, name):
            if not condition:
                raise RuntimeError(f"Unexpected smoke result: {name}")
            print(f"PASS {name}", flush=True)

        check(request("GET", "/health").json() == {"status": "ok"}, "health")
        check(request("GET", "/ready").json()["worker"], "database, Redis and worker readiness")
        check("SwaggerUIBundle" in request("GET", "/docs").text, "Swagger")
        actors = request("POST", "/api/eval/actors", expected=201, json={"riders": 1, "restaurants": 1,
                         "customers": 1, "rider_capacity": 2, "near": near}).json()
        customer, restaurant, rider = actors["customers"][0], actors["restaurants"][0], actors["riders"][0]
        check(rider["capacity"] == 2, "evaluation actors")
        rider_path = f"/api/riders/{rider['id']}"
        check(request("POST", rider_path + "/location", rider, json=near).json()["online"], "rider location")
        order = request("POST", "/api/orders", customer, expected=201, headers={"Idempotency-Key": uuid4().hex},
                        json={"restaurant_id": restaurant["id"], "items": ["Demo meal"], "total": "450.00",
                              "delivery": {"lat": 17.392, "lng": 78.493}}).json()
        check(order["status"] == "PLACED" and Decimal(order["total"]) == 450, "order creation")
        path = "/api/orders/" + order["id"]
        raw = build_body("evt_smoke_" + uuid4().hex, UUID(order["id"]), Decimal("450.00"))
        headers = {"Content-Type": "application/json", "X-Signature": make_signature(secret, int(time.time()), raw)}
        check(request("POST", "/api/payments/webhook", content=raw, headers=headers).json()["status"] == "processed", "signed payment")
        check(request("POST", "/api/payments/webhook", content=raw, headers=headers).json()["status"] == "duplicate", "payment replay")
        for target in ("ACCEPTED", "READY"):
            check(request("POST", path + "/status", restaurant, json={"status": target}).json()["status"] == target, target)
        deadline = time.monotonic() + 90
        offer = None
        while time.monotonic() < deadline:
            request("POST", rider_path + "/location", rider, json=order["pickup"])
            offers = request("GET", rider_path + "/offers", rider).json()["offers"]
            offer = next((item for item in offers if item["order_id"] == order["id"]), None)
            if offer:
                break
            time.sleep(3)
        check(offer is not None, "dispatch offer")
        check(request("POST", rider_path + "/offers/" + offer["offer_id"] + "/accept", rider).json()["status"] == "ACCEPTED", "offer acceptance")
        with client.stream("GET", path + "/track", headers={"Authorization": "Bearer " + customer["token"], "Accept": "text/event-stream"}) as stream:
            check(stream.status_code == 200 and "text/event-stream" in stream.headers.get("Content-Type", ""), "SSE connection")
            lines = stream.iter_lines()

            def event(predicate):
                deadline = time.monotonic() + 40
                for line in lines:
                    if time.monotonic() > deadline:
                        break
                    if line.startswith("data:"):
                        data = json.loads(line[5:].strip())
                        if data.get("order_id") == order["id"] and predicate(data):
                            return data
                raise RuntimeError("Expected SSE snapshot not received")

            event(lambda d: d.get("rider_id") == rider["id"] and d.get("eta_seconds") is not None)
            check(True, "SSE assignment and ETA")
            request("POST", path + "/status", rider, json={"status": "PICKED_UP"})
            request("POST", rider_path + "/location", rider, json=order["delivery"])
            event(lambda d: d.get("status") == "PICKED_UP" and d.get("latitude") is not None and abs(d["latitude"] - order["delivery"]["lat"]) < 1e-6)
            check(True, "SSE rider movement and pickup")
            request("POST", path + "/status", rider, json={"status": "DELIVERED"})
            event(lambda d: d.get("status") == "DELIVERED" and d.get("eta_seconds") == 0)
            check(True, "SSE delivery and zero ETA")
        check(request("GET", path, customer).json()["status"] == "DELIVERED", "order detail")
        support = request("POST", "/api/support/ask", customer, json={"order_id": order["id"], "question": "Where is my order?"}).json()
        check(support["status"] == "DELIVERED" and bool(support["answer"]), "grounded support (mode: " + support["mode"] + ")")
        if require_ai:
            check(support["mode"] in ("openai", "groq"), "live AI provider")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--require-ai", action="store_true")
    args = parser.parse_args()
    load_dotenv(override=False)
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET")
    if not secret:
        parser.error("Set PAYMENT_WEBHOOK_SECRET privately first")
    url = urlsplit(args.base_url)
    if not url.hostname or url.username or url.password or url.query or url.fragment or (url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost")):
        parser.error("Provide an HTTPS deployment URL or loopback URL")
    try:
        run(args.base_url, secret, args.require_ai)
    except (RuntimeError, httpx.HTTPError, KeyError, ValueError) as exc:
        # Avoid error bodies that could include evaluator-issued credentials.
        print(f"Smoke failed: {type(exc).__name__}" + (f": {exc}" if isinstance(exc, RuntimeError) else ""))
        return 1
    print("Smoke completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
