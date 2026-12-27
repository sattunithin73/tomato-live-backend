"""Redis worker liveness lease, not a guarantee that any order is dispatched."""
from django.conf import settings

from apps.riders.location_service import get_location_service


def heartbeat_key():
    return f"{settings.REDIS_LOCATION_PREFIX}:worker:heartbeat"


def publish_heartbeat():
    get_location_service().client.set(heartbeat_key(), "alive", ex=30)


def worker_is_ready():
    return bool(get_location_service().client.exists(heartbeat_key()))
