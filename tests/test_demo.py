"""Dashboard access and a real end-to-end HTTP/SSE demonstration."""
import http.client
import json
import socket
import threading
import time
from uuid import uuid4

import pytest
import uvicorn
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Role, User
from apps.dispatch.services import run_dispatch_once
from apps.orders.models import Order
from apps.payments.models import PaymentEvent
from apps.riders.location_service import get_location_service
from config.asgi import application


NEAR = {"lat": 17.385, "lng": 78.4867}


def test_dashboard_does_not_expose_credentials(client, settings):
    settings.ENABLE_EVAL_ACTORS = False
    settings.PAYMENT_WEBHOOK_SECRET = "private-demo-secret-not-for-html"
    settings.OPENAI_API_KEY = "private-provider-key-not-for-html"
    response = client.get("/")
    assert response.status_code == 200
    assert b'data-eval-enabled="false"' in response.content
    assert b"private-demo-secret" not in response.content
    assert b"private-provider-key" not in response.content
    assert b"Live tracking" in response.content
    assert "no-store" in response.headers["Cache-Control"]
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert client.get("/static/demo/dashboard.js").status_code == 200
    assert client.get("/static/demo/dashboard.css").status_code == 200


def token_header(actor):
    return {"HTTP_AUTHORIZATION": "Bearer " + actor["token"]}


def make_actors(client):
    response = client.post("/api/eval/actors", {"riders": 1, "restaurants": 1, "customers": 2,
                                               "near": NEAR, "rider_capacity": 2}, format="json")
    assert response.status_code == 201
    return response.json()


def create_order(client, actors):
    response = client.post("/api/orders", {"restaurant_id": actors["restaurants"][0]["id"], "items": ["Biryani"],
                                            "total": "450.00", "delivery": {"lat": 17.392, "lng": 78.493}},
                           format="json", HTTP_IDEMPOTENCY_KEY=uuid4().hex, **token_header(actors["customers"][0]))
    assert response.status_code == 201
    return response.json()


@pytest.mark.django_db
def test_demo_payment_and_timeline_permissions(settings):
    settings.ENABLE_EVAL_ACTORS = True
    settings.PAYMENT_WEBHOOK_SECRET = "isolated-test-demo-secret"
    client = APIClient()
    actors = make_actors(client)
    order = create_order(client, actors)
    pay = f"/api/demo/orders/{order['id']}/pay"
    timeline = f"/api/demo/orders/{order['id']}/timeline"
    assert client.post(pay).status_code == 401
    assert client.get(timeline).status_code == 401
    for actor in (actors["customers"][1], actors["restaurants"][0], actors["riders"][0]):
        assert client.post(pay, **token_header(actor)).status_code == 403
        assert client.get(timeline, **token_header(actor)).status_code == 403
    owner = token_header(actors["customers"][0])
    non_eval = User.objects.create_user(username="ordinary-customer", role=Role.CUSTOMER, password="test-password")
    profile = Customer.objects.create(user=non_eval)
    Order.objects.filter(pk=order["id"]).update(customer=profile)
    ordinary_header = {"HTTP_AUTHORIZATION": f"Bearer {AccessToken.for_user(non_eval)}"}
    assert client.post(pay, **ordinary_header).status_code == 403
    assert client.get(timeline, **ordinary_header).status_code == 403
    Order.objects.filter(pk=order["id"]).update(customer_id=actors["customers"][0]["id"])
    settings.ENABLE_EVAL_ACTORS = False
    assert client.post(pay, **owner).status_code == 404
    assert client.get(timeline, **owner).status_code == 404
    assert not PaymentEvent.objects.filter(order_id=order["id"]).exists()
    settings.ENABLE_EVAL_ACTORS = True
    first = client.post(pay, **owner)
    assert first.status_code == 200 and first.json()["status"] == "processed"
    assert client.post(pay, **owner).json()["status"] == "duplicate"
    assert PaymentEvent.objects.filter(order_id=order["id"]).count() == 1
    assert Order.objects.get(pk=order["id"]).status == "PLACED"
    assert [row["to_status"] for row in client.get(timeline, **owner).json()["history"]] == ["PLACED"]


@pytest.mark.django_db(transaction=True)
def test_complete_dashboard_api_flow_over_uvicorn(settings):
    settings.ENABLE_EVAL_ACTORS = True
    settings.PAYMENT_WEBHOOK_SECRET = "isolated-test-demo-secret"
    settings.OPENAI_API_KEY = settings.GROQ_API_KEY = ""
    settings.REDIS_LOCATION_PREFIX = f"tomato:test:demo:{uuid4().hex}"
    settings.TRACKING_CONNECT_IN_THREAD = True
    settings.ALLOWED_HOSTS = ["127.0.0.1", "testserver"]
    locations = get_location_service()
    assert locations.client.ping()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, lifespan="off", log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    stream_client = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    stream = None

    def api(path, actor=None, body=None, method="GET", expected=200, extra=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            headers = {"Content-Type": "application/json", **(extra or {})}
            if actor:
                headers["Authorization"] = "Bearer " + actor["token"]
            conn.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = conn.getresponse()
            raw = response.read()
            assert response.status == expected, (path, response.status, raw[:500])
            return json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw
        finally:
            conn.close()

    def event(name):
        for _ in range(40):
            line = stream.readline()
            assert line, "SSE disconnected"
            if line == f"event: {name}\n".encode():
                return json.loads(stream.readline().decode().removeprefix("data: "))
        pytest.fail(f"Missing SSE event: {name}")

    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.05)
        assert server.started
        assert b'data-eval-enabled="true"' in api("/")
        assert api("/health") == {"status": "ok"}
        actors = api("/api/eval/actors", body={"riders": 1, "restaurants": 1, "customers": 1, "near": NEAR,
                                               "rider_capacity": 2}, method="POST", expected=201)
        rider, restaurant, customer = actors["riders"][0], actors["restaurants"][0], actors["customers"][0]
        rider_path = f"/api/riders/{rider['id']}"
        assert api(rider_path + "/location", rider, NEAR, "POST")["online"]
        order = api("/api/orders", customer, {"restaurant_id": restaurant["id"], "items": ["Biryani"],
                    "total": "450.00", "delivery": {"lat": 17.392, "lng": 78.493}}, "POST", 201,
                    {"Idempotency-Key": uuid4().hex})
        order_path = f"/api/orders/{order['id']}"
        demo_path = f"/api/demo/orders/{order['id']}"
        stream_client.request("GET", order_path + "/track", headers={"Authorization": "Bearer " + customer["token"]})
        stream = stream_client.getresponse()
        assert stream.status == 200
        initial = event("snapshot")
        assert initial["status"] == "PLACED" and initial["eta_seconds"] is None
        assert api(demo_path + "/pay", customer, method="POST")["payment_status"] == "PAID"
        assert event("payment")["payment_status"] == "PAID"
        for target in ("ACCEPTED", "READY"):
            assert api(order_path + "/status", restaurant, {"status": target}, "POST")["status"] == target
            assert event("status")["status"] == target
        # This runs outside the HTTP server, just like the dispatch worker.
        assert run_dispatch_once()
        offers = api(rider_path + "/offers", rider)["offers"]
        assert len(offers) == 1 and offers[0]["order_id"] == order["id"]
        api(rider_path + "/offers/" + offers[0]["offer_id"] + "/accept", rider, method="POST")
        assignment = event("assignment")
        assert assignment["rider_id"] == rider["id"] and assignment["eta_seconds"] > 0
        api(rider_path + "/location", rider, order["pickup"], "POST")
        moved = event("location")
        # Redis Lua JSON encodes floating-point coordinates with finite precision.
        assert moved["latitude"] == pytest.approx(order["pickup"]["lat"], abs=1e-9)
        assert moved["longitude"] == pytest.approx(order["pickup"]["lng"], abs=1e-9)
        assert moved["eta_seconds"] <= assignment["eta_seconds"]
        api(order_path + "/status", rider, {"status": "PICKED_UP"}, "POST")
        assert event("status")["status"] == "PICKED_UP"
        api(rider_path + "/location", rider, order["delivery"], "POST")
        assert event("location")["eta_seconds"] == 0
        api(order_path + "/status", rider, {"status": "DELIVERED"}, "POST")
        delivered = event("status")
        assert delivered["status"] == "DELIVERED" and delivered["eta_seconds"] == 0
        history = api(demo_path + "/timeline", customer)["history"]
        assert [row["to_status"] for row in history] == ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"]
        support = api("/api/support/ask", customer, {"order_id": order["id"], "question": "Where is my order?"}, "POST")
        assert support["status"] == "DELIVERED" and support["mode"] == "fallback"
        assert api(order_path, customer)["status"] == "DELIVERED"
        print("Demo HTTP flow: actors, payment, dispatch, SSE movement/ETA, delivery, timeline, support fallback verified.")
    finally:
        if stream:
            stream.close()
        stream_client.close()
        server.should_exit = True
        thread.join(timeout=12)
        sock.close()
        locations.client.delete(*locations.keys)
