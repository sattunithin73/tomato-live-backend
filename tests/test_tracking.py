import asyncio
import http.client
import json
import socket
import threading
import time
from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn
from redis.exceptions import RedisError
from asgiref.testing import ApplicationCommunicator
from django.db import connection
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.dispatch.services import accept_offer, run_dispatch_once
from apps.orders.models import Order, OrderStatus
from apps.orders.services import transition_order
from apps.payments.services import process_payment_event
from apps.riders.location_service import get_location_service
from apps.riders.models import Rider
from apps.tracking.access import database_read
from apps.tracking.eta import estimate_eta_seconds, haversine_km
from apps.tracking.redis_client import create_tracking_redis
from config.asgi import application


@pytest.fixture
def world(settings, transactional_db):
    assert connection.vendor == "postgresql"
    settings.REDIS_LOCATION_PREFIX = f"tomato:test:tracking:{uuid4().hex}"
    settings.ALLOWED_HOSTS = ["testserver", "127.0.0.1"]
    settings.TRACKING_RECONCILE_SECONDS = .4
    settings.TRACKING_HEARTBEAT_SECONDS = .5
    settings.TRACKING_AVERAGE_SPEED_KMH = 25
    settings.TRACKING_ROAD_MULTIPLIER = 1.3
    settings.TRACKING_CONNECT_IN_THREAD = False

    async def async_redis_available():
        redis = create_tracking_redis()
        try:
            return await redis.ping()
        except RedisError:
            return False
        finally:
            await redis.aclose()

    # Use the native transport normally. The restricted Windows workspace can
    # establish TCP only via blocking connect; actual Redis reads and Pub/Sub
    # still use genuine asyncio streams in the compatibility mode.
    if not asyncio.run(async_redis_available()):
        settings.TRACKING_CONNECT_IN_THREAD = True
        assert asyncio.run(async_redis_available()), "Real async Redis I/O unavailable"
    locations = get_location_service()

    def user(role):
        return User.objects.create_user(username=f"{role}-{uuid4().hex}", role=role)

    customer = Customer.objects.create(user=user(Role.CUSTOMER))
    other_customer = Customer.objects.create(user=user(Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=user(Role.RESTAURANT), name="Kitchen", lat=17.385, lng=78.4867)
    rider = Rider.objects.create(user=user(Role.RIDER), capacity=2)
    other_rider = Rider.objects.create(user=user(Role.RIDER), capacity=2)
    order = Order.objects.create(customer=customer, restaurant=restaurant, total=Decimal("100.00"),
                                 pickup_lat=restaurant.lat, pickup_lng=restaurant.lng, delivery_lat=17.4, delivery_lng=78.49)
    locations.update_location(rider.pk, 17.385, 78.4867)
    locations.update_location(other_rider.pk, 17.42, 78.50)
    admin = user(Role.ADMIN)
    try:
        yield SimpleNamespace(order=order, customer=customer, other_customer=other_customer, restaurant=restaurant,
                              rider=rider, other_rider=other_rider, admin=admin, locations=locations)
    finally:
        locations.client.delete(*locations.keys)


def token(user):
    return str(AccessToken.for_user(user))


class Stream:
    def __init__(self, order_id, access=None, query=b""):
        headers = [(b"host", b"testserver"), (b"accept", b"text/event-stream")]
        if access:
            headers.append((b"authorization", f"Bearer {access}".encode()))
        path = f"/api/orders/{order_id}/track"
        self.app = ApplicationCommunicator(application, {"type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": query, "headers": headers,
            "client": ("127.0.0.1", 12345), "server": ("testserver", 80)})

    async def open(self):
        await self.app.send_input({"type": "http.request", "body": b"", "more_body": False})
        start = await self.app.receive_output(timeout=10)
        assert start["type"] == "http.response.start"
        return start

    async def event(self, name=None, predicate=lambda data: True):
        async with asyncio.timeout(12):
            while True:
                output = await self.app.receive_output(timeout=10)
                assert output["type"] == "http.response.body" and output.get("more_body"), output
                lines = output["body"].decode().splitlines()
                event = lines[0].removeprefix("event: ")
                data = json.loads(lines[1].removeprefix("data: "))
                if (name is None or event == name) and predicate(data):
                    return data

    async def close(self):
        await self.app.send_input({"type": "http.disconnect"})
        await self.app.wait(timeout=5)


@asynccontextmanager
async def connected(order_id, access):
    stream = Stream(order_id, access)
    start = await stream.open()
    assert start["status"] == 200, start
    headers = {name.lower(): value for name, value in start["headers"]}
    assert headers[b"content-type"].startswith(b"text/event-stream")
    assert headers[b"x-accel-buffering"] == b"no"
    try:
        yield stream
    finally:
        await stream.close()


def test_tracking_access_only_owner_or_admin(world):
    async def scenario():
        for access, expected, order_id, query in [
            (None, 401, world.order.pk, b""), ("invalid", 401, world.order.pk, b""),
            (str(RefreshToken.for_user(world.customer.user)), 401, world.order.pk, b""),
            (None, 401, world.order.pk, f"token={token(world.customer.user)}".encode()),
            (token(world.other_customer.user), 403, world.order.pk, b""),
            (token(world.restaurant.user), 403, world.order.pk, b""),
            (token(world.rider.user), 403, world.order.pk, b""),
            (token(world.customer.user), 404, uuid4(), b""),
        ]:
            stream = Stream(order_id, access, query)
            start = await stream.open()
            assert start["status"] == expected, start
            body = await stream.app.receive_output(timeout=5)
            assert set(json.loads(body["body"])) == {"error"}
            await stream.app.wait(timeout=5)
        for user in (world.admin, world.customer.user):
            async with connected(world.order.pk, token(user)) as stream:
                data = await stream.event("snapshot")
                assert data["order_id"] == str(world.order.pk)
                assert data["status"] == OrderStatus.PLACED and data["eta"] is None

    # Resolve lazy related users synchronously before entering the event loop.
    for actor in (world.customer, world.other_customer, world.restaurant, world.rider):
        _ = actor.user
    asyncio.run(scenario())


def test_tracking_lifecycle_payment_assignment_movement_delivery(world, settings):
    settings.TRACKING_RECONCILE_SECONDS = 60  # Events must arrive via Pub/Sub, not polling.
    order_id, rider_id = world.order.pk, world.rider.pk
    access = token(world.customer.user)
    restaurant_user, rider_user = world.restaurant.user, world.rider.user
    channel = world.locations.rider_channel(rider_id)
    order_channel = f"{world.locations.namespace}:order:{order_id}"

    def pay():
        return process_payment_event({"id": uuid4().hex, "type": "payment.succeeded", "data": {"order_id": order_id, "amount": Decimal("100.00")}})

    def assign():
        assert run_dispatch_once()
        offer = Order.objects.get(pk=order_id).offers.get()
        assert offer.rider_id == rider_id
        accept_offer(rider_id, offer.pk)

    async def scenario():
        async with connected(order_id, access) as stream:
            initial = await stream.event("snapshot")
            assert initial["payment_status"] == "UNPAID" and initial["rider_id"] is None
            assert initial["latitude"] is None and initial["eta_seconds"] is None
            await database_read(pay)()
            paid = await stream.event("payment")
            assert paid["payment_status"] == "PAID" and paid["status"] == "PLACED"
            for state in (OrderStatus.ACCEPTED, OrderStatus.READY):
                await database_read(transition_order)(restaurant_user, order_id, state)
                assert (await stream.event("status"))["status"] == state
            await database_read(assign)()
            assigned = await stream.event("assignment")
            assert assigned["rider_id"] == str(rider_id) and assigned["eta_seconds"] > 0
            await database_read(world.locations.update_location)(rider_id, 17.38, 78.4867)
            moved = await stream.event("location")
            assert moved["latitude"] == 17.38 and moved["eta"] > assigned["eta"]
            await database_read(transition_order)(rider_user, order_id, OrderStatus.PICKED_UP)
            picked = await stream.event("status")
            assert picked["status"] == "PICKED_UP" and picked["eta_seconds"] > 0
            await database_read(world.locations.update_location)(rider_id, 17.399, 78.49)
            final_move = await stream.event("location")
            assert final_move["eta_seconds"] < picked["eta_seconds"]
            await database_read(transition_order)(rider_user, order_id, OrderStatus.DELIVERED)
            delivered = await stream.event("status")
            assert delivered["eta"] == 0 and delivered["latitude"] is None and delivered["longitude"] is None
            # The rider channel is removed after delivery; order stream remains usable.
            await stream.event("heartbeat")
            counts = await database_read(world.locations.client.pubsub_numsub)(channel, order_channel)
            assert dict(counts)[channel] == 0 and dict(counts)[order_channel] == 1
        counts = await database_read(world.locations.client.pubsub_numsub)(channel, order_channel)
        assert dict(counts) == {channel: 0, order_channel: 0}

    asyncio.run(scenario())


def test_missed_pubsub_reconcile_offline_and_reconnect(world):
    order = world.order
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.READY, paid_at=timezone.now(), assigned_rider=world.rider)
    access = token(world.customer.user)
    rider_id = world.rider.pk

    async def scenario():
        async with connected(order.pk, access) as stream:
            initial = await stream.event("snapshot")
            assert initial["latitude"] == 17.385 and initial["eta"] > 0
            # Deliberately bypass publishing: periodic reconciliation must recover.
            await database_read(lambda: Order.objects.filter(pk=order.pk).update(status=OrderStatus.PICKED_UP))()
            assert (await stream.event("status"))["status"] == "PICKED_UP"
            await database_read(world.locations.client.zadd)(world.locations.last_seen_key, {str(rider_id): 0})
            stale = await stream.event("location")
            assert stale["eta_seconds"] is None and stale["latitude"] is None
            await stream.event("heartbeat")
        await database_read(world.locations.update_location)(rider_id, 17.399, 78.49)
        async with connected(order.pk, access) as stream:
            fresh = await stream.event("snapshot")
            assert fresh["status"] == "PICKED_UP" and fresh["latitude"] == 17.399 and fresh["eta"] > 0

    asyncio.run(scenario())


def test_other_rider_and_customer_privacy_and_cancel(world):
    order = world.order
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.READY, paid_at=timezone.now(), assigned_rider=world.rider)
    access = token(world.customer.user)

    async def scenario():
        async with connected(order.pk, access) as stream:
            initial = await stream.event("snapshot")
            assert initial["rider_id"] == str(world.rider.pk)
            await database_read(world.locations.update_location)(world.other_rider.pk, 17.5, 78.5)
            # Inject a misleading payload on the authorized order channel; only
            # database-confirmed state and Redis's real assigned rider are used.
            await database_read(world.locations.client.publish)(f"{world.locations.namespace}:order:{order.pk}", '{"rider_id":"wrong","lat":99}')
            await database_read(world.locations.update_location)(world.rider.pk, 17.386, 78.487)
            moved = await stream.event("location")
            assert moved["rider_id"] == str(world.rider.pk) and moved["latitude"] == 17.386
            await database_read(lambda: Order.objects.filter(pk=order.pk).update(status=OrderStatus.CANCELLED))()
            cancelled = await stream.event("status")
            assert cancelled["status"] == "CANCELLED" and cancelled["latitude"] is None and cancelled["eta"] is None

    asyncio.run(scenario())


def test_reconciliation_closes_revoked_customer_stream(world):
    access = token(world.customer.user)

    async def scenario():
        stream = Stream(world.order.pk, access)
        assert (await stream.open())["status"] == 200
        await stream.event("snapshot")
        await database_read(lambda: User.objects.filter(pk=world.customer.user_id).update(is_active=False))()
        async with asyncio.timeout(10):
            while True:
                output = await stream.app.receive_output(timeout=10)
                if not output.get("more_body"):
                    break
        await stream.app.wait(timeout=5)
        channel = f"{world.locations.namespace}:order:{world.order.pk}"
        counts = await database_read(world.locations.client.pubsub_numsub)(channel)
        assert dict(counts)[channel] == 0

    asyncio.run(scenario())


def test_redis_unavailable_returns_honest_snapshot(world, settings):
    # Unreachable endpoint intentionally tests the gateway's graceful fallback.
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    settings.TRACKING_RECONCILE_SECONDS = 60
    Order.objects.filter(pk=world.order.pk).update(status=OrderStatus.READY, paid_at=timezone.now(), assigned_rider=world.rider)
    access = token(world.customer.user)

    async def scenario():
        async with connected(world.order.pk, access) as stream:
            data = await stream.event("snapshot")
            assert data["status"] == "READY" and data["rider_id"] == str(world.rider.pk)
            assert data["latitude"] is None and data["eta_seconds"] is None
            await stream.event("heartbeat")

    asyncio.run(scenario())


def test_eta_haversine_speed_and_route_multiplier(settings):
    settings.TRACKING_AVERAGE_SPEED_KMH = 30
    settings.TRACKING_ROAD_MULTIPLIER = 1.2
    order = SimpleNamespace(status=OrderStatus.READY, pickup_lat=0, pickup_lng=1, delivery_lat=0, delivery_lng=2)
    location = {"lat": 0, "lng": 0}
    assert haversine_km((0, 0), (0, 1)) == pytest.approx(111.195, abs=.01)
    before = estimate_eta_seconds(order, location)
    assert before == pytest.approx(222.39 / 30 * 1.2 * 3600, abs=1)
    order.status = OrderStatus.PICKED_UP
    after = estimate_eta_seconds(order, {"lat": 0, "lng": 1})
    assert after == pytest.approx(before / 2, abs=1)
    assert estimate_eta_seconds(order, None) is None
    order.status = OrderStatus.DELIVERED
    assert estimate_eta_seconds(order, None) == 0
    order.status = OrderStatus.CANCELLED
    assert estimate_eta_seconds(order, location) is None


def test_live_uvicorn_sse_over_http(world, settings):
    settings.TRACKING_RECONCILE_SECONDS = 60
    """Actual Uvicorn TCP server, not an HTTP client that buffers ASGI bodies."""
    Order.objects.filter(pk=world.order.pk).update(status=OrderStatus.READY, paid_at=timezone.now(), assigned_rider=world.rider)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, lifespan="off", log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    response = None
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.05)
        assert server.started
        client.request("GET", f"/api/orders/{world.order.pk}/track", headers={"Authorization": f"Bearer {token(world.customer.user)}"})
        response = client.getresponse()
        assert response.status == 200 and response.getheader("Content-Type").startswith("text/event-stream")

        def read_event(name):
            for _ in range(30):
                event = response.readline()
                if not event:
                    pytest.fail("SSE stream closed unexpectedly")
                if event == f"event: {name}\n".encode():
                    data = response.readline().decode().removeprefix("data: ")
                    return json.loads(data)
            pytest.fail(f"No {name} event received")

        assert read_event("snapshot")["latitude"] == 17.385
        world.locations.update_location(world.rider.pk, 17.39, 78.49)
        assert read_event("location")["latitude"] == 17.39
    finally:
        if response is not None:
            response.close()
        client.close()
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
    assert not thread.is_alive()
    assert dict(world.locations.client.pubsub_numsub(world.locations.rider_channel(world.rider.pk)))[world.locations.rider_channel(world.rider.pk)] == 0
