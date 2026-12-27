from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role
from apps.accounts.permissions import HasRole, IsOrderParticipantOrAdmin
from apps.dispatch.models import DispatchJob, DispatchOffer, OfferStatus
from apps.orders.models import IdempotencyRecord, Order, OrderStatus
from apps.payments.models import PaymentEvent
from apps.riders.models import Rider


User = get_user_model()
ACTORS = {"riders": 2, "restaurants": 1, "customers": 2, "near": {"lat": 17.385, "lng": 78.4867}, "rider_capacity": 2}


def assert_error(response, expected_status, expected_code=None):
    assert response.status_code == expected_status, response.content
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    if expected_code:
        assert body["error"]["code"] == expected_code


def test_eval_disabled_by_default(settings):
    settings.ENABLE_EVAL_ACTORS = False
    assert_error(APIClient().post("/api/eval/actors", ACTORS, format="json"), 404, "not_found")


@pytest.mark.parametrize("updates", [
    {"riders": -1}, {"restaurants": 1001}, {"customers": "three"}, {"rider_capacity": 0},
    {"near": {"lat": 91, "lng": 0}}, {"near": {"lat": 17}}, {"near": {"lat": "NaN", "lng": 0}},
    {"riders": 1000, "restaurants": 1},
])
def test_eval_rejects_invalid_input(settings, updates):
    settings.ENABLE_EVAL_ACTORS = True
    response = APIClient().post("/api/eval/actors", {**ACTORS, **updates}, format="json")
    assert_error(response, 400, "validation_error")


def test_unknown_api_route_has_json_error():
    assert_error(APIClient().get("/api/does-not-exist"), 404, "not_found")


def test_schema_documents_exact_routes(client):
    response = client.get("/schema", HTTP_ACCEPT="application/json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    for path in ("/api/auth/token", "/api/auth/token/refresh", "/api/auth/me", "/api/eval/actors"):
        assert path in paths


@pytest.mark.django_db
def test_eval_creates_requested_actors_and_usable_access_tokens(settings):
    settings.ENABLE_EVAL_ACTORS = True
    api = APIClient()
    payload = {**ACTORS, "riders": 100, "restaurants": 5, "customers": 20}
    response = api.post("/api/eval/actors", payload, format="json")
    assert response.status_code == 201, response.content
    body = response.json()
    assert set(body) == {"riders", "restaurants", "customers"}
    assert {key: len(value) for key, value in body.items()} == {"riders": 100, "restaurants": 5, "customers": 20}
    assert User.objects.count() == 125
    all_ids = set()
    for key, model, role in (("riders", Rider, Role.RIDER), ("restaurants", Restaurant, Role.RESTAURANT), ("customers", Customer, Role.CUSTOMER)):
        for item in body[key]:
            assert set(item) == ({"id", "token", "capacity"} if key == "riders" else {"id", "token"})
            actor_id = UUID(item["id"])
            assert actor_id not in all_ids
            all_ids.add(actor_id)
            profile = model.objects.select_related("user").get(pk=actor_id)
            assert profile.user.role == role
            assert not profile.user.has_usable_password()
            assert AccessToken(item["token"])["user_id"] == str(profile.user_id)
            if key == "riders":
                assert item["capacity"] == profile.capacity == 2
            if key == "restaurants":
                assert abs(profile.lat - payload["near"]["lat"]) <= 0.0051
                assert abs(profile.lng - payload["near"]["lng"]) <= 0.0051
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {body[key][0]['token']}")
        me = api.get("/api/auth/me")
        assert me.status_code == 200, me.content
        assert me.json()["role"] == role
        assert me.json()["actor_id"] == body[key][0]["id"]
    api.credentials()
    second = api.post("/api/eval/actors", ACTORS, format="json")
    assert second.status_code == 201
    assert not all_ids.intersection(UUID(item["id"]) for items in second.json().values() for item in items)
    assert User.objects.count() == 130


@pytest.mark.django_db
def test_login_refresh_authentication_and_object_ownership():
    password = "unique-strong-test-password-9823"
    owner = User.objects.create_user(username="owner", password=password, role=Role.CUSTOMER)
    other = User.objects.create_user(username="other", password=password, role=Role.RESTAURANT)
    admin = User.objects.create_superuser(username="admin", password=password)
    assert admin.role == Role.ADMIN and admin.is_staff and admin.is_superuser
    api = APIClient()
    assert_error(api.get("/api/auth/me"), 401)
    api.credentials(HTTP_AUTHORIZATION="Bearer invalid")
    assert_error(api.get("/api/auth/me"), 401)
    expired = AccessToken.for_user(owner)
    expired.set_exp(from_time=timezone.now() - timedelta(hours=1), lifetime=timedelta(seconds=1))
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {expired}")
    assert_error(api.get("/api/auth/me"), 401)
    api.credentials()
    assert_error(api.post("/api/auth/token", {"username": owner.username, "password": "wrong"}, format="json"), 401)
    tokens = api.post("/api/auth/token", {"username": owner.username, "password": password}, format="json")
    assert tokens.status_code == 200
    assert set(tokens.json()) == {"access", "refresh"}
    refreshed = api.post("/api/auth/token/refresh", {"refresh": tokens.json()["refresh"]}, format="json")
    assert refreshed.status_code == 200
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed.json()['access']}")
    assert api.get(f"/api/accounts/{owner.pk}").status_code == 200
    assert_error(api.get(f"/api/accounts/{other.pk}"), 403, "permission_denied")
    assert_error(api.get(f"/api/accounts/{uuid4()}"), 404)
    assert api.get("/api/auth/me").json()["id"] == str(owner.pk)
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(admin)}")
    assert api.get(f"/api/accounts/{other.pk}").status_code == 200
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed.json()['access']}")
    assert_error(api.get("/api/auth/me"), 401)


@pytest.mark.django_db
def test_role_and_order_participant_permissions():
    customer = Customer.objects.create(user=User.objects.create_user(username="c", role=Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=User.objects.create_user(username="r", role=Role.RESTAURANT), name="Test", lat=17.4, lng=78.4)
    rider = Rider.objects.create(user=User.objects.create_user(username="d", role=Role.RIDER), capacity=2)
    outsider = User.objects.create_user(username="outsider", role=Role.CUSTOMER)
    admin = User.objects.create_superuser(username="a", password="secure-test-9348")
    order = Order.objects.create(customer=customer, restaurant=restaurant, assigned_rider=rider, total=Decimal("125.50"), pickup_lat=restaurant.lat, pickup_lng=restaurant.lng, delivery_lat=17.41, delivery_lng=78.41)
    request = lambda user: SimpleNamespace(user=user)
    role_permission = HasRole()
    assert role_permission.has_permission(request(rider.user), SimpleNamespace(allowed_roles=[Role.RIDER]))
    assert not role_permission.has_permission(request(customer.user), SimpleNamespace(allowed_roles=[Role.RIDER]))
    participant = IsOrderParticipantOrAdmin()
    for user in (customer.user, restaurant.user, rider.user, admin):
        assert participant.has_object_permission(request(user), None, order)
    assert not participant.has_object_permission(request(outsider), None, order)
    order.assigned_rider = None
    assert not participant.has_object_permission(request(rider.user), None, order)


@pytest.mark.django_db
def test_database_protects_capacity_payment_and_money():
    customer = Customer.objects.create(user=User.objects.create_user(username="c", role=Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=User.objects.create_user(username="r", role=Role.RESTAURANT), name="Test", lat=0, lng=0)
    rider = Rider.objects.create(user=User.objects.create_user(username="d", role=Role.RIDER), capacity=2)
    with pytest.raises(IntegrityError), transaction.atomic():
        Rider.objects.filter(pk=rider.pk).update(active_order_count=3)
    fields = {"customer": customer, "restaurant": restaurant, "pickup_lat": restaurant.lat, "pickup_lng": restaurant.lng, "delivery_lat": 0, "delivery_lng": 0}
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.create(**fields, total=Decimal("12.50"), status=OrderStatus.ACCEPTED)
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.create(**fields, total=Decimal("-1.00"))
    order = Order.objects.create(**fields, total=Decimal("12.50"), paid_at=timezone.now(), status=OrderStatus.ACCEPTED)
    order.refresh_from_db()
    assert order.total == Decimal("12.50")


@pytest.mark.django_db
def test_dispatch_payment_and_idempotency_uniqueness():
    customer = Customer.objects.create(user=User.objects.create_user(username="cust", role=Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=User.objects.create_user(username="rest", role=Role.RESTAURANT), name="Test", lat=0, lng=0)
    rider = Rider.objects.create(user=User.objects.create_user(username="rider", role=Role.RIDER))
    other_rider = Rider.objects.create(user=User.objects.create_user(username="other-rider", role=Role.RIDER))
    fields = {"customer": customer, "restaurant": restaurant, "pickup_lat": restaurant.lat, "pickup_lng": restaurant.lng, "delivery_lat": 0, "delivery_lng": 0, "total": Decimal("99.00")}
    order = Order.objects.create(**fields)
    second_order = Order.objects.create(**fields)
    offer = DispatchOffer.objects.create(order=order, rider=rider, expires_at=timezone.now() + timedelta(seconds=30))
    with pytest.raises(IntegrityError), transaction.atomic():
        DispatchOffer.objects.create(order=order, rider=other_rider, expires_at=offer.expires_at)
    offer.status = OfferStatus.ACCEPTED
    offer.save(update_fields=["status"])
    with pytest.raises(IntegrityError), transaction.atomic():
        DispatchOffer.objects.create(order=order, rider=other_rider, expires_at=offer.expires_at, status=OfferStatus.ACCEPTED)
    DispatchJob.objects.create(order=order)
    with pytest.raises(IntegrityError), transaction.atomic():
        DispatchJob.objects.create(order=order)
    event = {"provider_event_id": "event-1", "event_type": "payment.succeeded", "order": order, "amount": Decimal("99.00")}
    PaymentEvent.objects.create(**event)
    with pytest.raises(IntegrityError), transaction.atomic():
        PaymentEvent.objects.create(**event)
    IdempotencyRecord.objects.create(customer=customer, key="same-key", request_hash="a" * 64, order=order)
    with pytest.raises(IntegrityError), transaction.atomic():
        IdempotencyRecord.objects.create(customer=customer, key="same-key", request_hash="b" * 64, order=second_order)
