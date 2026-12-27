import json
import math
from functools import lru_cache

from django.conf import settings
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from . import location_scripts


GEO_LATITUDE_LIMIT = 85.05112878  # Redis GEOADD uses Web Mercator latitude bounds.
OFFLINE_AFTER_MS = 60_000
MAX_SEARCH_CANDIDATES = 256
MAX_CLEANUP_BATCH = 512
PING_CLEANUP_BATCH = 16


class LocationUnavailable(RuntimeError):
    """Location data is temporarily unavailable; callers should retry."""


def validate_geo_coordinates(lat, lng):
    if not (math.isfinite(lat) and math.isfinite(lng)):
        raise ValueError("Coordinates must be finite.")
    if not (-GEO_LATITUDE_LIMIT <= lat <= GEO_LATITUDE_LIMIT and -180 <= lng <= 180):
        raise ValueError("Coordinates are outside Redis GEO bounds.")


class LocationService:
    """Single Redis source for high-frequency positions, discovery and tracking."""

    def __init__(self, client, namespace, radius_km):
        self.client = client
        self.namespace = namespace
        self.radius_km = radius_km
        self.geo_key = f"{namespace}:geo"
        self.last_seen_key = f"{namespace}:last_seen"
        self.snapshot_key = f"{namespace}:snapshots"
        self.keys = [self.geo_key, self.last_seen_key, self.snapshot_key]
        self._update_script = client.register_script(location_scripts.UPDATE_LOCATION)
        self._get_script = client.register_script(location_scripts.GET_LOCATION)
        self._nearby_script = client.register_script(location_scripts.NEARBY_RIDERS)
        self._cleanup_script = client.register_script(location_scripts.CLEANUP_STALE)

    def rider_channel(self, rider_id):
        """Subscribe internally only after authorizing access to an assigned order."""
        return f"{self.namespace}:rider:{rider_id}"

    def _run(self, script, *args):
        try:
            return script(keys=self.keys, args=args)
        except RedisError as exc:
            raise LocationUnavailable("Rider location service is temporarily unavailable.") from exc

    def update_location(self, rider_id, lat, lng):
        validate_geo_coordinates(lat, lng)
        raw = self._run(self._update_script, str(rider_id), lng, lat, OFFLINE_AFTER_MS,
                        PING_CLEANUP_BATCH, self.rider_channel(rider_id))
        return json.loads(raw)

    def get_location(self, rider_id, *, include_stale=False):
        """Return a consistent location; offline riders are absent by default."""
        raw = self._run(self._get_script, str(rider_id), OFFLINE_AFTER_MS, int(include_stale))
        return json.loads(raw) if raw else None

    def nearby_riders(self, lat, lng, *, radius_km=None, limit=100, prune_stale=True):
        """Ordered online GEO candidates, not authoritative capacity decisions."""
        validate_geo_coordinates(lat, lng)
        radius = self.radius_km if radius_km is None else radius_km
        if not math.isfinite(radius) or not 0 < radius <= 100:
            raise ValueError("Search radius must be positive and at most 100 km.")
        if not isinstance(limit, int) or not 1 <= limit <= MAX_SEARCH_CANDIDATES:
            raise ValueError(f"Search limit must be between 1 and {MAX_SEARCH_CANDIDATES}.")
        rows = self._run(self._nearby_script, lng, lat, radius, OFFLINE_AFTER_MS,
                         MAX_CLEANUP_BATCH if prune_stale else 0, MAX_SEARCH_CANDIDATES, limit)
        return [json.loads(row) for row in rows]

    def cleanup_stale(self, *, batch_size=MAX_CLEANUP_BATCH):
        """Remove at most one bounded batch of stale entries from all indexes."""
        if not isinstance(batch_size, int) or not 1 <= batch_size <= MAX_CLEANUP_BATCH:
            raise ValueError(f"Cleanup batch must be between 1 and {MAX_CLEANUP_BATCH}.")
        return int(self._run(self._cleanup_script, OFFLINE_AFTER_MS, batch_size))


@lru_cache(maxsize=8)
def _location_service(url, namespace, radius_km):
    # One connection pool per process; no new TCP connection for every ping.
    # Do not retry ambiguous writes internally; riders can send their next ping.
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2,
                            socket_timeout=2, health_check_interval=30, max_connections=128,
                            retry=Retry(NoBackoff(), 0))
    return LocationService(client, namespace, radius_km)


def get_location_service():
    return _location_service(settings.REDIS_URL, settings.REDIS_LOCATION_PREFIX, settings.DISPATCH_RADIUS_KM)
