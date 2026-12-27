"""Best-effort notifications; PostgreSQL remains the source of truth."""
import json
import logging

from django.db import transaction
from redis.exceptions import RedisError

from apps.riders.location_service import get_location_service

logger = logging.getLogger(__name__)


def order_channel(order_id):
    return f"{get_location_service().namespace}:order:{order_id}"


def publish_order_event(event):
    try:
        get_location_service().client.publish(order_channel(event["order_id"]), json.dumps(event))
    except RedisError:
        logger.warning("tracking_publish_failed", extra={"order_id": event["order_id"]}, exc_info=True)


def notify_order_after_commit(order, event_type):
    event = {"type": event_type, "order_id": str(order.pk), "status": order.status,
             "rider_id": str(order.assigned_rider_id) if order.assigned_rider_id else None}
    transaction.on_commit(lambda: publish_order_event(event))
