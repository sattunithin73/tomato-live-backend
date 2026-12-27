from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import close_old_connections, connection, connections
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.dispatch.models import DispatchJob, DispatchOffer, JobStatus, OfferStatus
from apps.orders.models import IdempotencyRecord, Order, OrderStatus, OrderStatusHistory
from apps.riders.models import Rider


pytestmark = pytest.mark.django_db


@pytest.fixture
def actors():
    def user(role):
        return User.objects.create_user(username=f"{role}-{uuid4().hex}", role=role)

    customer = Customer.objects.create(user=user(Role.CUSTOMER))
    other_customer = Customer.objects.create(user=user(Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=user(Role.RESTAURANT), name="Restaurant", lat=17.385, lng=78.4867)
    other_restaurant = Restaurant.objects.create(user=user(Role.RESTAURANT), name="Other", lat=17.39, lng=78.49)
    rider = Rider.objects.create(user=user(Role.RIDER), capacity=2)
    other_rider = Rider.objects.create(user=user(Role.RIDER), capacity=2)
    admin = user(Role.ADMIN)
    return SimpleNamespace(customer=customer, other_customer=other_customer, restaurant=restaurant,
                           other_restaurant=other_restaurant, rider=rider, other_rider=other_rider, admin=admin)


def client_for(user=None, token=None):
    api = APIClient()
    if token or user:
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {token or AccessToken.for_user(user)}")
    return api


def payload(actors, **changes):
    return {"restaurant_id": str(actors.restaurant.pk), "items": [{"name": "Biryani", "quantity": 2}],
            "total": "240.00", "delivery": {"lat": 17.392, "lng": 78.493}, **changes}


def create(actors, key="order-key", user=None, body=None):
    return client_for(user or actors.customer.user).post("/api/orders", body if body is not None else payload(actors),
                                                         format="json", HTTP_IDEMPOTENCY_KEY=key)


def change(user, order_id, target, **extra):
    return client_for(user).post(f"/api/orders/{order_id}/status", {"status": target, **extra}, format="json")


def assert_error(response, status, code=None):
    assert response.status_code == status, response.content
    assert set(response.json()) == {"error"}
    if code:
        assert response.json()["error"]["code"] == code


def make_order(actors, state=OrderStatus.PLACED, assigned=False):
    paid_at = None if state == OrderStatus.PLACED else timezone.now()
    return Order.objects.create(customer=actors.customer, restaurant=actors.restaurant, total=Decimal("240.00"),
                                items=[], pickup_lat=actors.restaurant.lat, pickup_lng=actors.restaurant.lng,
                                delivery_lat=17.392, delivery_lng=78.493, status=state, paid_at=paid_at,
                                assigned_rider=actors.rider if assigned else None)


def test_create_order_response_snapshot_and_ownership(actors):
    response = create(actors, body=payload(actors, customer_id=str(actors.other_customer.pk), pickup={"lat": 0, "lng": 0}))
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == "PLACED" and body["total"] == "240.00"
    assert body["customer_id"] == str(actors.customer.pk)
    assert body["restaurant_id"] == str(actors.restaurant.pk)
    assert body["assigned_rider_id"] is None and body["payment_status"] == "UNPAID"
    assert body["pickup"] == {"lat": actors.restaurant.lat, "lng": actors.restaurant.lng}
    assert body["delivery"] == payload(actors)["delivery"] and body["items"] == payload(actors)["items"]
    order = Order.objects.get(pk=body["id"])
    assert order.status_history.get().to_status == OrderStatus.PLACED
    assert order.status_history.get().changed_by_id == actors.customer.user_id
    assert not DispatchJob.objects.filter(order=order).exists()
    # Pickup is stored at creation, not read from a mutable restaurant profile.
    Restaurant.objects.filter(pk=actors.restaurant.pk).update(lat=0, lng=0)
    for user in (actors.customer.user, actors.restaurant.user, actors.admin):
        result = client_for(user).get(f"/api/orders/{order.pk}")
        assert result.status_code == 200 and result.json()["pickup"] == body["pickup"]
    for user in (actors.other_customer.user, actors.other_restaurant.user, actors.rider.user):
        assert_error(client_for(user).get(f"/api/orders/{order.pk}"), 403)
    assert_error(client_for().get(f"/api/orders/{order.pk}"), 401)
    assert_error(client_for(actors.customer.user).get(f"/api/orders/{uuid4()}"), 404)


def test_idempotency_aliases_original_response_and_customer_scope(actors):
    initial = create(actors)
    assert initial.status_code == 201
    order_id = initial.json()["id"]
    assert change(actors.customer.user, order_id, OrderStatus.CANCELLED).status_code == 200
    equivalent = {"restaurant": str(actors.restaurant.pk), "total_amount": 240, "delivery_lat": 17.392,
                  "delivery_lng": 78.493, "items": [{"quantity": 2.0, "name": "Biryani"}]}
    replay = create(actors, body=equivalent)
    assert replay.status_code == 201 and replay.json() == initial.json()
    assert Order.objects.count() == 1 and IdempotencyRecord.objects.count() == 1
    for body in (payload(actors, total="241.00"), payload(actors, items=["Different"]),
                 payload(actors, delivery={"lat": 0, "lng": 0}), payload(actors, restaurant_id=str(actors.other_restaurant.pk))):
        assert_error(create(actors, body=body), 409, "idempotency_conflict")
    second = create(actors, user=actors.other_customer.user)
    assert second.status_code == 201 and second.json()["id"] != order_id
    assert Order.objects.count() == 2


@pytest.mark.parametrize("changes", [
    {"restaurant_id": "invalid"}, {"restaurant_id": str(uuid4())}, {"total": "0"}, {"total": "12.345"},
    {"delivery": {"lat": 91, "lng": 0}}, {"delivery": {"lat": "NaN", "lng": 0}},
    {"delivery": {"lat": 0}}, {"items": [123]}, {"items": [{}]}, {"items": "food"},
    {"delivery_lat": 0},
])
def test_invalid_order_inputs_do_not_create_rows(actors, changes):
    assert_error(create(actors, body=payload(actors, **changes)), 400, "validation_error")
    assert not Order.objects.exists() and not IdempotencyRecord.objects.exists()


def test_required_key_and_create_permissions(actors):
    api = client_for(actors.customer.user)
    assert_error(api.post("/api/orders", payload(actors), format="json"), 400)
    assert_error(create(actors, key=" "), 400)
    assert_error(create(actors, key="x" * 256), 400)
    for user in (actors.restaurant.user, actors.rider.user, actors.admin):
        assert_error(create(actors, user=user), 403)
    assert_error(client_for().post("/api/orders", payload(actors), format="json", HTTP_IDEMPOTENCY_KEY="key"), 401)
    assert not Order.objects.exists()
    # Minimal evaluator payload may omit item metadata.
    minimal = payload(actors)
    del minimal["items"]
    assert create(actors, body=minimal).json()["items"] == []


def test_paid_lifecycle_and_audit_history(actors):
    order_id = create(actors).json()["id"]
    assert_error(change(actors.restaurant.user, order_id, OrderStatus.ACCEPTED), 409, "payment_required")
    assert_error(change(actors.other_restaurant.user, order_id, OrderStatus.ACCEPTED), 403)
    assert_error(change(actors.customer.user, order_id, OrderStatus.ACCEPTED), 403)
    assert_error(change(actors.admin, order_id, OrderStatus.ACCEPTED), 403)
    assert_error(change(actors.restaurant.user, order_id, OrderStatus.READY), 409)
    Order.objects.filter(pk=order_id).update(paid_at=timezone.now())
    accepted = change(actors.restaurant.user, order_id, OrderStatus.ACCEPTED)
    assert accepted.status_code == 200 and accepted.json()["payment_status"] == "PAID"
    assert_error(change(actors.customer.user, order_id, OrderStatus.CANCELLED), 409)
    assert not DispatchJob.objects.filter(order_id=order_id).exists()
    ready = change(actors.restaurant.user, order_id, OrderStatus.READY, reason="Prepared")
    assert ready.status_code == 200 and ready.json()["assigned_rider_id"] is None
    assert DispatchJob.objects.get(order_id=order_id).status == JobStatus.QUEUED
    assert not DispatchOffer.objects.filter(order_id=order_id).exists()
    assert_error(change(actors.restaurant.user, order_id, OrderStatus.READY), 409)
    assert_error(change(actors.rider.user, order_id, OrderStatus.PICKED_UP), 403)
    # Simulate the future dispatch worker's committed assignment.
    Order.objects.filter(pk=order_id).update(assigned_rider=actors.rider)
    Rider.objects.filter(pk=actors.rider.pk).update(active_order_count=1)
    assert_error(change(actors.other_rider.user, order_id, OrderStatus.PICKED_UP), 403)
    assert_error(change(actors.restaurant.user, order_id, OrderStatus.PICKED_UP), 403)
    assert_error(change(actors.rider.user, order_id, OrderStatus.DELIVERED), 409)
    assert client_for(actors.rider.user).get(f"/api/orders/{order_id}").status_code == 200
    assert change(actors.rider.user, order_id, OrderStatus.PICKED_UP).status_code == 200
    assert_error(change(actors.restaurant.user, order_id, OrderStatus.CANCELLED), 409)
    assert_error(change(actors.admin, order_id, OrderStatus.CANCELLED), 409)
    assert_error(change(actors.other_rider.user, order_id, OrderStatus.DELIVERED), 403)
    assert change(actors.rider.user, order_id, OrderStatus.DELIVERED).status_code == 200
    assert_error(change(actors.rider.user, order_id, OrderStatus.DELIVERED), 409)
    assert_error(change(actors.admin, order_id, OrderStatus.CANCELLED), 409)
    actors.rider.refresh_from_db()
    assert actors.rider.active_order_count == 0
    history = list(OrderStatusHistory.objects.filter(order_id=order_id).order_by("created_at"))
    assert [row.to_status for row in history] == ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"]
    assert [row.from_status for row in history] == [None, "PLACED", "ACCEPTED", "READY", "PICKED_UP"]
    assert history[2].reason == "Prepared"


@pytest.mark.parametrize("role,state", [
    ("customer", "PLACED"), ("restaurant", "PLACED"), ("restaurant", "ACCEPTED"), ("restaurant", "READY"),
    ("admin", "PLACED"), ("admin", "ACCEPTED"), ("admin", "READY"),
])
def test_legal_cancellations_are_terminal(actors, role, state):
    order = make_order(actors, state, assigned=state == "READY")
    actor = getattr(actors, role)
    user = actor if role == "admin" else actor.user
    if state == "READY":
        Rider.objects.filter(pk=actors.rider.pk).update(active_order_count=1)
        DispatchJob.objects.create(order=order)
        DispatchOffer.objects.create(order=order, rider=actors.rider, expires_at=timezone.now() + timedelta(seconds=30), status=OfferStatus.ACCEPTED)
    response = change(user, order.pk, OrderStatus.CANCELLED, reason="Cancelled by test")
    assert response.status_code == 200 and response.json()["status"] == "CANCELLED"
    assert_error(change(user, order.pk, OrderStatus.CANCELLED), 409)
    assert_error(change(actors.restaurant.user, order.pk, OrderStatus.ACCEPTED), 409)
    assert order.status_history.get().from_status == state
    if state == "READY":
        actors.rider.refresh_from_db()
        assert actors.rider.active_order_count == 0
        assert order.offers.get().status == OfferStatus.CANCELLED
        assert DispatchJob.objects.get(order=order).status == JobStatus.DONE


def test_cancel_ready_order_revokes_pending_offer(actors):
    order = make_order(actors, "READY")
    job = DispatchJob.objects.create(order=order, status=JobStatus.RUNNING,
                                     lease_expires_at=timezone.now() + timedelta(seconds=30))
    offer = DispatchOffer.objects.create(order=order, rider=actors.rider, expires_at=timezone.now() + timedelta(seconds=30))
    assert change(actors.restaurant.user, order.pk, OrderStatus.CANCELLED).status_code == 200
    job.refresh_from_db()
    offer.refresh_from_db()
    assert job.status == JobStatus.DONE and job.lease_expires_at is None
    assert offer.status == OfferStatus.CANCELLED


def test_cancellation_and_status_authorization(actors):
    order = make_order(actors, "READY", assigned=True)
    for user in (actors.other_customer.user, actors.other_restaurant.user, actors.rider.user):
        assert_error(change(user, order.pk, OrderStatus.CANCELLED), 403)
    assert_error(change(actors.customer.user, order.pk, OrderStatus.CANCELLED), 409)
    assert_error(change(actors.restaurant.user, order.pk, "NOT_A_STATUS"), 400)
    assert_error(change(actors.restaurant.user, order.pk, OrderStatus.PLACED), 409)
    assert_error(change(actors.restaurant.user, uuid4(), OrderStatus.READY), 404)
    assert_error(client_for().post(f"/api/orders/{order.pk}/status", {"status": "CANCELLED"}, format="json"), 401)
    assert not order.status_history.exists()


def test_ready_transaction_rolls_back_on_enqueue_failure(actors, monkeypatch):
    order = make_order(actors, "ACCEPTED")
    def fail(*args, **kwargs):
        raise RuntimeError("simulated queue write failure")
    monkeypatch.setattr(DispatchJob.objects, "update_or_create", fail)
    with pytest.raises(RuntimeError, match="simulated queue"):
        change(actors.restaurant.user, order.pk, OrderStatus.READY)
    order.refresh_from_db()
    assert order.status == "ACCEPTED"
    assert not order.status_history.exists() and not DispatchJob.objects.filter(order=order).exists()


def test_order_routes_and_header_in_openapi(client):
    paths = client.get("/schema", HTTP_ACCEPT="application/json").json()["paths"]
    assert "/api/orders" in paths
    assert any(p["name"] == "Idempotency-Key" and p["in"] == "header" and p["required"] for p in paths["/api/orders"]["post"]["parameters"])
    assert "/api/orders/{id}" in paths and "/api/orders/{id}/status" in paths


def concurrent_requests(requests):
    assert connection.vendor == "postgresql", "Race tests require real PostgreSQL"
    barrier = Barrier(len(requests))

    def worker(args):
        token, url, body, headers = args
        close_old_connections()
        try:
            api = client_for(token=token)
            barrier.wait(timeout=15)
            response = api.post(url, body, format="json", **headers)
            return response.status_code, response.json()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        futures = [pool.submit(worker, args) for args in requests]
        return [future.result(timeout=30) for future in futures]


@pytest.mark.django_db(transaction=True)
def test_concurrent_identical_creation_returns_one_order(actors):
    token = str(AccessToken.for_user(actors.customer.user))
    request = (token, "/api/orders", payload(actors), {"HTTP_IDEMPOTENCY_KEY": "parallel"})
    results = concurrent_requests([request] * 6)
    assert all(code == 201 for code, _ in results), results
    assert len({body["id"] for _, body in results}) == 1
    assert Order.objects.count() == IdempotencyRecord.objects.count() == OrderStatusHistory.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_conflicting_creation_is_rejected(actors):
    token = str(AccessToken.for_user(actors.customer.user))
    args = [(token, "/api/orders", payload(actors, total=total), {"HTTP_IDEMPOTENCY_KEY": "parallel"}) for total in ("240.00", "241.00")]
    results = concurrent_requests(args)
    assert sorted(code for code, _ in results) == [201, 409], results
    assert Order.objects.count() == IdempotencyRecord.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_ready_creates_one_job_and_one_history(actors):
    order = make_order(actors, "ACCEPTED")
    token = str(AccessToken.for_user(actors.restaurant.user))
    req = (token, f"/api/orders/{order.pk}/status", {"status": "READY"}, {})
    results = concurrent_requests([req, req])
    assert sorted(code for code, _ in results) == [200, 409], results
    assert DispatchJob.objects.filter(order=order).count() == 1
    assert OrderStatusHistory.objects.filter(order=order, to_status="READY").count() == 1


@pytest.mark.django_db(transaction=True)
def test_accept_and_cancel_race_is_serialized(actors):
    order = make_order(actors)
    Order.objects.filter(pk=order.pk).update(paid_at=timezone.now())
    url = f"/api/orders/{order.pk}/status"
    requests = [(str(AccessToken.for_user(actors.restaurant.user)), url, {"status": "ACCEPTED"}, {}),
                (str(AccessToken.for_user(actors.customer.user)), url, {"status": "CANCELLED"}, {})]
    results = concurrent_requests(requests)
    assert sorted(code for code, _ in results) == [200, 409], results
    order.refresh_from_db()
    assert order.status in ("ACCEPTED", "CANCELLED") and order.status_history.count() == 1
