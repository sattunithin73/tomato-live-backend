"""Route-length approximation, not routing or traffic prediction."""
import math

from django.conf import settings

from apps.orders.models import OrderStatus


def haversine_km(start, end):
    lat1, lng1 = map(math.radians, start)
    lat2, lng2 = map(math.radians, end)
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, max(0, a))))


def estimate_eta_seconds(order, location):
    if order.status == OrderStatus.DELIVERED:
        return 0
    if location is None or order.status == OrderStatus.CANCELLED:
        return None
    rider = (location["lat"], location["lng"])
    pickup = (order.pickup_lat, order.pickup_lng)
    delivery = (order.delivery_lat, order.delivery_lng)
    distance = haversine_km(rider, delivery) if order.status == OrderStatus.PICKED_UP else (
        haversine_km(rider, pickup) + haversine_km(pickup, delivery))
    return math.ceil(distance * settings.TRACKING_ROAD_MULTIPLIER / settings.TRACKING_AVERAGE_SPEED_KMH * 3600)
