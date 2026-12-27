import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Role, User
from apps.riders.location_service import (GEO_LATITUDE_LIMIT, MAX_CLEANUP_BATCH,
                                          MAX_SEARCH_CANDIDATES, OFFLINE_AFTER_MS,
                                          LocationUnavailable, get_location_service)
from apps.riders.models import Rider


@pytest.fixture
def locations(settings):
    # Never flush Redis or delete another developer's keys. Every test gets an
    # isolated namespace on the real Redis instance.
    settings.REDIS_LOCATION_PREFIX = f"tomato:test:locations:{uuid4().hex}"
    settings.DISPATCH_RADIUS_KM = 5.0
    service = get_location_service()
    assert service.client.ping() is True
    try:
        yield service
    finally:
        service.client.delete(*service.keys)


@pytest.fixture
def rider(db):
    return Rider.objects.create(user=User.objects.create_user(username=f"r-{uuid4().hex}", role=Role.RIDER))


def auth_api(user=None):
    api = APIClient()
    if user is not None:
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return api


def ping(api, rider_id, **body):
    return api.post(f"/api/riders/{rider_id}/location", body, format="json")


def server_ms(service):
    seconds, microseconds = service.client.time()
    return seconds * 1000 + microseconds // 1000


def age_rider(service, rider_id, age_ms):
    # Simulate time passing without sleeping for 60 seconds. The production
    # freshness check still uses Redis TIME, not a mocked Python clock.
    service.client.zadd(service.last_seen_key, {str(rider_id): server_ms(service) - age_ms})


def assert_error(response, status, code=None):
    assert response.status_code == status, response.content
    assert set(response.json()) == {"error"}
    if code:
        assert response.json()["error"]["code"] == code


def test_location_endpoint_uses_server_timestamp_and_no_database_writes(rider, locations):
    api = auth_api(rider.user)
    start = server_ms(locations)
    with CaptureQueriesContext(connection) as queries:
        response = ping(api, rider.pk, lat=17.385, lng=78.4867, last_seen_ms=1, timestamp=1)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["rider_id"] == str(rider.pk) and body["online"] is True
    assert body["lat"] == 17.385 and body["lng"] == 78.4867
    assert start <= body["last_seen_ms"] <= server_ms(locations)
    assert locations.get_location(rider.pk) == body
    assert locations.client.zscore(locations.last_seen_key, str(rider.pk)) == body["last_seen_ms"]
    lng, lat = locations.client.geopos(locations.geo_key, str(rider.pk))[0]
    assert lng == pytest.approx(body["lng"], abs=0.00001) and lat == pytest.approx(body["lat"], abs=0.00001)
    assert not any(query["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ")) for query in queries.captured_queries)


@pytest.mark.parametrize("body", [{"lat": 91, "lng": 0}, {"lat": 85.1, "lng": 0}, {"lat": -86, "lng": 0},
                                   {"lat": 0, "lng": 181}, {"lat": 0, "lng": -181}, {"lat": "NaN", "lng": 0},
                                   {"lat": 0, "lng": "Infinity"}, {"lat": 0}, {"lat": "bad", "lng": 0}])
def test_invalid_coordinates_are_rejected(rider, locations, body):
    assert_error(ping(auth_api(rider.user), rider.pk, **body), 400, "validation_error")
    assert locations.get_location(rider.pk) is None


def test_geo_coordinate_boundaries(rider, locations):
    api = auth_api(rider.user)
    assert ping(api, rider.pk, lat=GEO_LATITUDE_LIMIT, lng=180).status_code == 200
    assert ping(api, rider.pk, lat=-GEO_LATITUDE_LIMIT, lng=-180).status_code == 200
    assert locations.get_location(rider.pk)["lng"] == -180


def test_only_own_rider_may_ping(rider, locations):
    other = Rider.objects.create(user=User.objects.create_user(username=f"other-{uuid4().hex}", role=Role.RIDER))
    assert_error(ping(auth_api(), rider.pk, lat=0, lng=0), 401)
    for role in (Role.CUSTOMER, Role.RESTAURANT, Role.ADMIN):
        user = User.objects.create_user(username=f"{role}-{uuid4().hex}", role=role)
        assert_error(ping(auth_api(user), rider.pk, lat=0, lng=0), 403)
    assert_error(ping(auth_api(other.user), rider.pk, lat=0, lng=0), 403)
    assert_error(ping(auth_api(rider.user), uuid4(), lat=0, lng=0), 403)
    assert locations.client.zcard(locations.geo_key) == 0


def test_refresh_ping_updates_both_indexes_and_exact_snapshot(rider, locations):
    api = auth_api(rider.user)
    first = ping(api, rider.pk, lat=17.38, lng=78.48).json()
    age_rider(locations, rider.pk, OFFLINE_AFTER_MS + 1)
    assert locations.get_location(rider.pk) is None
    second = ping(api, rider.pk, lat=17.39, lng=78.49).json()
    assert second["last_seen_ms"] >= first["last_seen_ms"] and second["online"] is True
    assert locations.get_location(rider.pk) == second
    assert locations.client.zcard(locations.geo_key) == locations.client.zcard(locations.last_seen_key) == 1
    assert locations.client.hlen(locations.snapshot_key) == 1


def test_nearest_riders_sorted_and_radius_configurable(locations):
    close, middle, far, outside = [str(uuid4()) for _ in range(4)]
    center = (17.385, 78.4867)
    for rider_id, delta in [(far, 0.025), (close, 0.001), (outside, 0.2), (middle, 0.01)]:
        locations.update_location(rider_id, center[0] + delta, center[1])
    result = locations.nearby_riders(*center)
    assert [row["rider_id"] for row in result] == [close, middle, far]
    assert [row["distance_km"] for row in result] == sorted(row["distance_km"] for row in result)
    assert all(row["online"] for row in result)
    assert [row["rider_id"] for row in locations.nearby_riders(*center, radius_km=0.5)] == [close]
    assert [row["rider_id"] for row in locations.nearby_riders(*center, limit=1)] == [close]
    with pytest.raises(ValueError):
        locations.nearby_riders(*center, limit=MAX_SEARCH_CANDIDATES + 1)


def test_dispatch_radius_setting(locations, settings):
    nearby = str(uuid4())
    far = str(uuid4())
    locations.update_location(nearby, 17.385, 78.4867)
    locations.update_location(far, 17.41, 78.4867)
    settings.DISPATCH_RADIUS_KM = 1.0
    assert [row["rider_id"] for row in get_location_service().nearby_riders(17.385, 78.4867)] == [nearby]


def test_freshness_boundaries_and_offline_search(locations):
    fresh, boundary, stale = [str(uuid4()) for _ in range(3)]
    for rider_id in (fresh, boundary, stale):
        locations.update_location(rider_id, 17.385, 78.4867)
    age_rider(locations, fresh, 59_000)
    age_rider(locations, boundary, 60_000)
    age_rider(locations, stale, 61_000)
    assert locations.get_location(fresh)["online"] is True
    assert locations.get_location(boundary) is None
    assert locations.get_location(stale) is None
    assert locations.get_location(stale, include_stale=True)["online"] is False
    result = locations.nearby_riders(17.385, 78.4867)
    assert [row["rider_id"] for row in result] == [fresh]
    assert locations.client.zscore(locations.geo_key, boundary) is None
    assert locations.client.hget(locations.snapshot_key, stale) is None


def test_cleanup_is_bounded_and_does_not_remove_fresh_riders(locations):
    fresh = str(uuid4())
    stale = [str(uuid4()) for _ in range(4)]
    for rider_id in [fresh, *stale]:
        locations.update_location(rider_id, 0, 0)
    for rider_id in stale:
        age_rider(locations, rider_id, OFFLINE_AFTER_MS + 1_000)
    assert locations.cleanup_stale(batch_size=2) == 2
    assert locations.client.zcard(locations.geo_key) == 3
    assert locations.cleanup_stale(batch_size=2) == 2
    assert locations.cleanup_stale() == 0
    assert locations.client.zcard(locations.geo_key) == 1
    assert locations.client.hlen(locations.snapshot_key) == 1
    assert locations.get_location(fresh)["online"] is True
    with pytest.raises(ValueError):
        locations.cleanup_stale(batch_size=MAX_CLEANUP_BATCH + 1)


def test_pubsub_notifies_tracking_for_rider_channel(rider, locations):
    with locations.client.pubsub() as subscriber:
        subscriber.subscribe(locations.rider_channel(rider.pk))
        assert subscriber.get_message(timeout=2)["type"] == "subscribe"
        result = ping(auth_api(rider.user), rider.pk, lat=17.385, lng=78.4867)
        assert result.status_code == 200
        event = subscriber.get_message(timeout=2)
        assert event is not None and event["type"] == "message"
        assert event["channel"] == locations.rider_channel(rider.pk)
        assert json.loads(event["data"]) == result.json() == locations.get_location(rider.pk)


def test_concurrent_pings_have_consistent_indexes(locations):
    rider_id = str(uuid4())
    barrier = Barrier(12)

    def worker(index):
        barrier.wait(timeout=15)
        return locations.update_location(rider_id, 17.385 + index / 1000, 78.4867 + index / 1000)

    with ThreadPoolExecutor(max_workers=12) as pool:
        responses = list(pool.map(worker, range(12)))
    latest = locations.get_location(rider_id)
    assert latest in responses
    assert latest["last_seen_ms"] == max(row["last_seen_ms"] for row in responses)
    assert locations.client.zscore(locations.last_seen_key, rider_id) == latest["last_seen_ms"]
    lng, lat = locations.client.geopos(locations.geo_key, rider_id)[0]
    assert lng == pytest.approx(latest["lng"], abs=0.00001) and lat == pytest.approx(latest["lat"], abs=0.00001)
    assert locations.client.zcard(locations.geo_key) == locations.client.zcard(locations.last_seen_key) == 1


def test_cleanup_racing_new_ping_never_deletes_new_location(locations):
    rider_id = str(uuid4())
    for index in range(8):
        locations.update_location(rider_id, 0, 0)
        age_rider(locations, rider_id, OFFLINE_AFTER_MS + 1_000)
        barrier = Barrier(2)

        def clean():
            barrier.wait(timeout=10)
            return locations.cleanup_stale()

        def update():
            barrier.wait(timeout=10)
            return locations.update_location(rider_id, 1 + index / 100, 2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            cleaning = pool.submit(clean)
            updating = pool.submit(update)
            cleaning.result(timeout=15)
            expected = updating.result(timeout=15)
        assert locations.get_location(rider_id) == expected


def test_redis_unavailable_returns_consistent_error(rider, settings, locations):
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    response = ping(auth_api(rider.user), rider.pk, lat=0, lng=0)
    assert_error(response, 503, "location_unavailable")
    with pytest.raises(LocationUnavailable):
        get_location_service().nearby_riders(0, 0)
    assert locations.get_location(rider.pk) is None


def test_rider_location_openapi_schema(client):
    response = client.get("/schema", HTTP_ACCEPT="application/json")
    assert response.status_code == 200
    operation = response.json()["paths"]["/api/riders/{id}/location"]["post"]
    assert "200" in operation["responses"] and "503" in operation["responses"]
