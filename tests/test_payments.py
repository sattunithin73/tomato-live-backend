import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.db import close_old_connections, connection, connections
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.orders.models import Order, OrderStatus, OrderStatusHistory
from apps.payments.models import PaymentEvent
from apps.payments.signatures import make_signature, verify_signature
from scripts.mock_payment import build_body, parse_amount


pytestmark = pytest.mark.django_db
TEST_SECRET = "unit-test-signing-key-not-a-deployment-secret"
WEBHOOK = "/api/payments/webhook"


@pytest.fixture(autouse=True)
def payment_secret(settings):
    settings.PAYMENT_WEBHOOK_SECRET = TEST_SECRET


@pytest.fixture
def actors():
    customer = Customer.objects.create(user=User.objects.create_user(username=f"c-{uuid4().hex}", role=Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=User.objects.create_user(username=f"r-{uuid4().hex}", role=Role.RESTAURANT),
                                           name="Payment test restaurant", lat=17.385, lng=78.4867)
    return SimpleNamespace(customer=customer, restaurant=restaurant)


def auth_api(user):
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return api


def new_order(actors, key=None):
    response = auth_api(actors.customer.user).post("/api/orders", {
        "restaurant_id": str(actors.restaurant.pk), "items": [{"name": "Meal"}], "total": "450.00",
        "delivery": {"lat": 17.4, "lng": 78.5},
    }, format="json", HTTP_IDEMPOTENCY_KEY=key or uuid4().hex)
    assert response.status_code == 201, response.content
    return Order.objects.get(pk=response.json()["id"])


def event_body(order, event_id="evt_test", amount=450, event_type="payment.succeeded"):
    # Deliberately use whitespace and key order different from a canonical JSON
    # serialization to prove that the webhook signs the actual wire bytes.
    return json.dumps({"data": {"amount": amount, "order_id": str(order.pk)}, "type": event_type, "id": event_id},
                      indent=2).encode("utf-8") + b"\n"


def sign(raw, secret=TEST_SECRET, timestamp=None):
    """Independent mock provider, not the production verification helper."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), str(timestamp).encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def post(raw, header=None):
    headers = {"HTTP_X_SIGNATURE": header} if header is not None else {}
    return APIClient().generic("POST", WEBHOOK, data=raw, content_type="application/json", **headers)


def assert_error(response, status, code=None):
    assert response.status_code == status, response.content
    assert set(response.json()) == {"error"}
    if code:
        assert response.json()["error"]["code"] == code


def assert_unpaid(order):
    order.refresh_from_db()
    assert order.paid_at is None and order.status == OrderStatus.PLACED
    assert not PaymentEvent.objects.filter(order=order).exists()


def test_valid_payment_keeps_placed_then_restaurant_accepts(actors):
    order = new_order(actors)
    raw = event_body(order)
    response = post(raw, sign(raw))
    assert response.status_code == 200, response.content
    assert response.json() == {"id": "evt_test", "order_id": str(order.pk), "status": "processed", "payment_status": "PAID"}
    order.refresh_from_db()
    event = PaymentEvent.objects.get(provider_event_id="evt_test")
    assert order.paid_at == event.processed_at and order.status == OrderStatus.PLACED
    assert event.amount == Decimal("450.00") and event.order_id == order.pk
    assert list(order.status_history.values_list("to_status", flat=True)) == ["PLACED"]
    details = auth_api(actors.customer.user).get(f"/api/orders/{order.pk}").json()
    assert details["status"] == "PLACED" and details["payment_status"] == "PAID"
    accepted = auth_api(actors.restaurant.user).post(f"/api/orders/{order.pk}/status", {"status": "ACCEPTED"}, format="json")
    assert accepted.status_code == 200 and accepted.json()["status"] == "ACCEPTED"


def test_forged_signature_and_modified_raw_bytes_rejected(actors):
    order = new_order(actors)
    raw = event_body(order)
    assert_error(post(raw, sign(raw, secret="wrong-secret")), 401, "invalid_signature")
    assert_error(post(raw + b" ", sign(raw)), 401, "invalid_signature")
    assert_unpaid(order)


def test_missing_signature_rejected_before_parsing(actors):
    order = new_order(actors)
    assert_error(post(event_body(order)), 401, "invalid_signature")
    assert_error(post(b"not JSON"), 401, "invalid_signature")
    assert_unpaid(order)


@pytest.mark.parametrize("header", ["", "bad", "t=x,v1=" + "0" * 64, "t=1,v1=bad",
                                            "t=1,v1=" + "0" * 64 + ",v1=" + "1" * 64,
                                            "t=-1,v1=" + "0" * 64, "t=123456789012345,v1=" + "0" * 64])
def test_malformed_signatures(actors, header):
    order = new_order(actors)
    assert_error(post(event_body(order), header), 401, "invalid_signature")
    assert_unpaid(order)


@pytest.mark.parametrize("offset", [-360, 360])
def test_expired_or_future_signature_rejected(actors, offset):
    order = new_order(actors)
    raw = event_body(order)
    assert_error(post(raw, sign(raw, timestamp=int(time.time()) + offset)), 401, "invalid_signature")
    assert_unpaid(order)


def test_timestamp_tolerance_and_mock_signer():
    now = 1_800_000_000
    order_id = UUID("11111111-2222-4333-8444-555555555555")
    raw = build_body("evt_mock", order_id, parse_amount("450.25"))
    assert json.loads(raw, parse_float=Decimal)["data"]["amount"] == Decimal("450.25")
    for offset in (-300, 0, 300):
        header = make_signature(TEST_SECRET, now + offset, raw)
        assert header == sign(raw, timestamp=now + offset)
        assert verify_signature(TEST_SECRET, header, raw, now=now)
    for offset in (-301, 301):
        assert not verify_signature(TEST_SECRET, sign(raw, timestamp=now + offset), raw, now=now)


def test_replayed_event_acknowledged_without_second_payment(actors):
    order = new_order(actors)
    raw = event_body(order)
    header = sign(raw)
    assert post(raw, header).json()["status"] == "processed"
    order.refresh_from_db()
    paid_at = order.paid_at
    assert auth_api(actors.restaurant.user).post(f"/api/orders/{order.pk}/status", {"status": "ACCEPTED"}, format="json").status_code == 200
    replay = post(raw, header)
    assert replay.status_code == 200 and replay.json()["status"] == "duplicate"
    # A new signature over an equivalent JSON representation is also a retry.
    equivalent = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode()
    assert post(equivalent, sign(equivalent)).json()["status"] == "duplicate"
    order.refresh_from_db()
    assert order.paid_at == paid_at and order.status == OrderStatus.ACCEPTED
    assert PaymentEvent.objects.count() == 1
    assert_error(post(raw, sign(raw, timestamp=int(time.time()) - 360)), 401)


def test_reuse_event_id_with_different_data_and_second_success_rejected(actors):
    order = new_order(actors)
    other = new_order(actors)
    raw = event_body(order)
    assert post(raw, sign(raw)).status_code == 200
    altered = event_body(order, amount=451)
    assert_error(post(altered, sign(altered)), 409, "payment_event_conflict")
    collision = event_body(other)
    assert_error(post(collision, sign(collision)), 409, "payment_event_conflict")
    new_success = event_body(order, event_id="evt_second")
    assert_error(post(new_success, sign(new_success)), 409, "order_already_paid")
    assert PaymentEvent.objects.count() == 1
    assert_unpaid(other)


@pytest.mark.parametrize("amount", [449, 451, -1, 0, "450.001", "NaN", "not-money"])
def test_incorrect_or_invalid_amount_rejected(actors, amount):
    order = new_order(actors)
    raw = event_body(order, amount=amount)
    assert_error(post(raw, sign(raw)), 400, "validation_error")
    assert_unpaid(order)


def test_invalid_event_type_uuid_json_and_missing_order(actors):
    order = new_order(actors)
    for raw in (event_body(order, event_type="payment.failed"),
                json.dumps({"id": "evt", "type": "payment.succeeded", "data": {"order_id": "not-uuid", "amount": 450}}).encode(),
                event_body(order, event_id=123), event_body(order, event_id="   "), b"not-json"):
        assert_error(post(raw, sign(raw)), 400)
    missing = event_body(SimpleNamespace(pk=uuid4()))
    assert_error(post(missing, sign(missing)), 404)
    assert_unpaid(order)


def test_cancelled_order_and_unconfigured_secret(actors, settings):
    order = new_order(actors)
    assert auth_api(actors.customer.user).post(f"/api/orders/{order.pk}/status", {"status": "CANCELLED"}, format="json").status_code == 200
    raw = event_body(order)
    assert_error(post(raw, sign(raw)), 409, "order_not_payable")
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED and order.paid_at is None
    assert not PaymentEvent.objects.exists()
    settings.PAYMENT_WEBHOOK_SECRET = ""
    assert_error(post(raw, sign(raw)), 503, "payment_webhook_unavailable")


def test_restaurant_cannot_accept_unpaid_order(actors):
    order = new_order(actors)
    response = auth_api(actors.restaurant.user).post(f"/api/orders/{order.pk}/status", {"status": "ACCEPTED"}, format="json")
    assert_error(response, 409, "payment_required")
    assert_unpaid(order)


def test_payment_event_and_order_update_roll_back_together(actors, monkeypatch):
    order = new_order(actors)
    raw = event_body(order)
    def fail(*args, **kwargs):
        raise RuntimeError("simulated payment update failure")
    monkeypatch.setattr(Order, "save", fail)
    with pytest.raises(RuntimeError, match="simulated payment update failure"):
        post(raw, sign(raw))
    assert_unpaid(order)


def concurrent_posts(bodies):
    assert connection.vendor == "postgresql", "Concurrent webhook verification requires PostgreSQL"
    barrier = Barrier(len(bodies))

    def worker(raw):
        close_old_connections()
        try:
            header = sign(raw)
            barrier.wait(timeout=15)
            response = post(raw, header)
            return response.status_code, response.json()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
        futures = [pool.submit(worker, raw) for raw in bodies]
        return [future.result(timeout=30) for future in futures]


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_events_pay_once(actors):
    order = new_order(actors)
    raw = event_body(order)
    results = concurrent_posts([raw] * 6)
    assert all(status == 200 for status, _ in results), results
    assert [body["status"] for _, body in results].count("processed") == 1
    assert [body["status"] for _, body in results].count("duplicate") == 5
    assert PaymentEvent.objects.count() == 1
    order.refresh_from_db()
    assert order.paid_at == PaymentEvent.objects.get().processed_at and order.status == "PLACED"


@pytest.mark.django_db(transaction=True)
def test_concurrent_event_id_collision_across_orders(actors):
    first, second = new_order(actors), new_order(actors)
    results = concurrent_posts([event_body(first), event_body(second)])
    assert sorted(status for status, _ in results) == [200, 409], results
    assert PaymentEvent.objects.count() == 1
    assert Order.objects.filter(paid_at__isnull=False).count() == 1


def test_payment_openapi_documents_signature_header(client):
    response = client.get("/schema", HTTP_ACCEPT="application/json")
    operation = response.json()["paths"][WEBHOOK]["post"]
    assert any(p["name"] == "X-Signature" and p["in"] == "header" and p["required"] for p in operation["parameters"])
