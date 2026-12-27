"""Async Redis subscription and periodic authoritative snapshot reconciliation."""
import asyncio
import json
import logging
from datetime import datetime, timezone as utc_timezone

from django.conf import settings
from django.utils import timezone
from redis.exceptions import RedisError
from rest_framework.exceptions import APIException

from apps.orders.models import OrderStatus
from apps.riders.location_scripts import GET_LOCATION
from apps.riders.location_service import OFFLINE_AFTER_MS
from .access import read_order
from .eta import estimate_eta_seconds
from .redis_client import create_tracking_redis

logger = logging.getLogger(__name__)


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode("utf-8")


def active_rider_id(order):
    if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        return None  # Never expose a rider's later deliveries to a past customer.
    return order.assigned_rider_id


def snapshot(order, location):
    eta = estimate_eta_seconds(order, location)
    return {
        "order_id": str(order.pk), "status": order.status,
        "payment_status": "PAID" if order.paid_at else "UNPAID",
        "rider_id": str(order.assigned_rider_id) if order.assigned_rider_id else None,
        "latitude": location["lat"] if location else None,
        "longitude": location["lng"] if location else None,
        "lat": location["lat"] if location else None,
        "lng": location["lng"] if location else None,
        "eta": eta, "eta_seconds": eta,
        "last_location_at": datetime.fromtimestamp(location["last_seen_ms"] / 1000, tz=utc_timezone.utc).isoformat() if location else None,
        "order_updated_at": order.updated_at.isoformat(),
        "last_updated": timezone.now().isoformat(),
    }


def changed(previous, current):
    return any(previous.get(key) != value for key, value in current.items() if key != "last_updated")


def event_for(previous, current):
    if previous["status"] != current["status"]:
        return "status"
    if previous["rider_id"] != current["rider_id"]:
        return "assignment"
    if previous["payment_status"] != current["payment_status"]:
        return "payment"
    if previous["last_location_at"] != current["last_location_at"] or previous["latitude"] != current["latitude"] or previous["longitude"] != current["longitude"]:
        return "location"
    return "update"


class TrackingSubscription:
    def __init__(self, order_id):
        self.namespace = settings.REDIS_LOCATION_PREFIX
        self.order_channel = f"{self.namespace}:order:{order_id}"
        self.rider_channel = None
        self.redis = create_tracking_redis()
        self.pubsub = None

    async def disconnect(self):
        pubsub, self.pubsub = self.pubsub, None
        self.rider_channel = None
        if pubsub is not None:
            # Closing the dedicated connection removes all its subscriptions.
            await pubsub.aclose()

    async def connect_order(self):
        if self.pubsub is None:
            self.pubsub = self.redis.pubsub()
            await self.pubsub.subscribe(self.order_channel)
            acknowledgement = await self.pubsub.get_message(timeout=2)
            if not acknowledgement or acknowledgement.get("type") != "subscribe":
                raise RedisError("Order subscription was not acknowledged")

    async def sync_channels(self, rider_id):
        desired = f"{self.namespace}:rider:{rider_id}" if rider_id else None
        if self.rider_channel != desired:
            if self.rider_channel is not None:
                await self.pubsub.unsubscribe(self.rider_channel)
            if desired is not None:
                await self.pubsub.subscribe(desired)
            self.rider_channel = desired

    async def location(self, rider_id):
        if rider_id is None:
            return None
        keys = [f"{self.namespace}:geo", f"{self.namespace}:last_seen", f"{self.namespace}:snapshots"]
        raw = await self.redis.eval(GET_LOCATION, len(keys), *keys, str(rider_id), OFFLINE_AFTER_MS, 0)
        return json.loads(raw) if raw else None

    async def refresh(self, principal, order_id):
        try:
            # Wait for the order subscription before reading current state.
            await self.connect_order()
        except RedisError as exc:
            logger.warning("tracking_redis_unavailable order_id=%s error=%s", order_id, type(exc).__name__)
            await self.disconnect()
        order = await read_order(principal, order_id)
        rider_id = active_rider_id(order)
        location = None
        try:
            if self.pubsub is not None:
                await self.sync_channels(rider_id)
                location = await self.location(rider_id)
        except RedisError as exc:
            logger.warning("tracking_redis_unavailable order_id=%s error=%s", order_id, type(exc).__name__)
            await self.disconnect()
            location = None
        return snapshot(order, location)

    async def wait(self, timeout):
        if self.pubsub is None:
            await asyncio.sleep(timeout)
            return False
        try:
            message = await self.pubsub.get_message(timeout=timeout)
        except RedisError:
            await self.disconnect()
            return True  # Reconcile immediately (including unavailable location).
        return bool(message and message.get("type") == "message" and
                    message.get("channel") in (self.order_channel, self.rider_channel))

    async def close(self):
        try:
            await self.disconnect()
        finally:
            await self.redis.aclose()


async def track_order(principal, order_id):
    subscription = TrackingSubscription(order_id)
    loop = asyncio.get_running_loop()
    try:
        # Subscribe first, then take an authoritative snapshot. Events are wakeups,
        # not trusted data; every refresh checks ownership and current assignment.
        current = await subscription.refresh(principal, order_id)
        yield sse("snapshot", current)
        heartbeat_at = loop.time() + settings.TRACKING_HEARTBEAT_SECONDS
        reconcile_at = loop.time() + settings.TRACKING_RECONCILE_SECONDS
        while True:
            remaining = principal.expires_at - timezone.now().timestamp()
            if remaining <= 0:
                break
            timeout = max(0, min(heartbeat_at - loop.time(), reconcile_at - loop.time(), remaining))
            notified = await subscription.wait(timeout)
            now = loop.time()
            if notified or now >= reconcile_at:
                fresh = await subscription.refresh(principal, order_id)
                reconcile_at = loop.time() + settings.TRACKING_RECONCILE_SECONDS
                if changed(current, fresh):
                    event = event_for(current, fresh)
                    current = fresh
                    yield sse(event, current)
                else:
                    current = fresh
            if loop.time() >= heartbeat_at:
                # Heartbeat contains no stale private coordinates. Reconciliation
                # independently refreshes snapshots and verifies authorization.
                yield sse("heartbeat", {"order_id": str(order_id), "last_updated": timezone.now().isoformat()})
                heartbeat_at = loop.time() + settings.TRACKING_HEARTBEAT_SECONDS
    except APIException:
        # After headers are sent, stop the stream on expired/revoked access.
        return
    finally:
        await subscription.close()
