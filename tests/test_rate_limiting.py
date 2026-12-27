from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from rest_framework.exceptions import Throttled
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Role, User
from apps.common.throttling import RateLimitUnavailable, check_quota
from apps.riders.location_service import get_location_service
from apps.riders.models import Rider
from redis.exceptions import ConnectionError


@pytest.fixture
def limiter(settings):
    settings.ENABLE_RATE_LIMITING = True
    settings.REDIS_LOCATION_PREFIX = f"tomato:test:limit:{uuid4().hex}"
    settings.RATE_LIMIT_WINDOW_SECONDS = 60
    settings.RATE_LIMIT_USER = 100
    settings.RATE_LIMIT_DEFAULT = 2
    client = get_location_service().client
    assert client.ping()
    yield client
    keys = list(client.scan_iter(match=f"{settings.REDIS_LOCATION_PREFIX}:*"))
    if keys:
        client.delete(*keys)


def client_for(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return client


@pytest.mark.django_db
def test_user_endpoint_isolation_and_retry_after(limiter):
    one = User.objects.create_user(username="limit-one", role=Role.ADMIN)
    two = User.objects.create_user(username="limit-two", role=Role.ADMIN)
    a, b = client_for(one), client_for(two)
    assert a.get("/api/auth/me").status_code == 200
    assert a.get("/api/auth/me").status_code == 200
    result = a.get("/api/auth/me")
    assert result.status_code == 429 and result.json()["error"]["code"] == "throttled"
    assert 1 <= int(result["Retry-After"]) <= 60
    assert b.get("/api/auth/me").status_code == 200
    assert a.get(f"/api/accounts/{one.pk}").status_code == 200
    assert a.get(f"/api/accounts/{two.pk}").status_code == 200
    assert a.get(f"/api/accounts/{one.pk}").status_code == 429  # Same endpoint across UUIDs.


@pytest.mark.django_db
def test_rider_5_second_ping_budget(limiter, settings):
    settings.RATE_LIMIT_LOCATION = 120
    user = User.objects.create_user(username="ping-limit-rider", role=Role.RIDER)
    rider = Rider.objects.create(user=user, capacity=2)
    api = client_for(user)
    # Twelve arrivals in one minute are legitimate, even if bursty.
    for _ in range(12):
        assert api.post(f"/api/riders/{rider.pk}/location", {"lat": 17.385, "lng": 78.48}, format="json").status_code == 200


def test_atomic_quota_and_global_user_limit(limiter, settings):
    settings.RATE_LIMIT_DEFAULT = 5
    settings.RATE_LIMIT_USER = 6
    user = uuid4()
    def attempt(_):
        try:
            check_quota("order_create", user_id=user)
            return True
        except Throttled:
            return False
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert sum(pool.map(attempt, range(20))) == 5
    check_quota("order_detail", user_id=user)
    with pytest.raises(Throttled):
        check_quota("order_status", user_id=user)
    for key in limiter.scan_iter(match="*:throttle:*"):
        assert limiter.pttl(key) > 0


def test_anonymous_peer_and_disable(limiter, settings):
    settings.RATE_LIMIT_AUTH = 1
    check_quota("token_obtain_pair", peer="127.0.0.1")
    with pytest.raises(Throttled):
        check_quota("token_obtain_pair", peer="127.0.0.1")
    check_quota("token_obtain_pair", peer="127.0.0.2")
    settings.ENABLE_RATE_LIMITING = False
    check_quota("token_obtain_pair", peer="127.0.0.1")


def test_redis_unavailability_policy(limiter, settings, monkeypatch):
    def unavailable(*args, **kwargs):
        raise ConnectionError("simulated redis failure")
    monkeypatch.setattr(limiter, "eval", unavailable)
    check_quota("order_create", user_id=uuid4())  # Default preserves core operations.
    settings.RATE_LIMIT_FAIL_OPEN = False
    with pytest.raises(RateLimitUnavailable):
        check_quota("order_create", user_id=uuid4())
