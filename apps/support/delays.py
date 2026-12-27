"""Deterministic, evidence-based operational delay classification."""
from django.conf import settings
from django.db import models

from apps.orders.models import OrderStatus


class DelayReason(models.TextChoices):
    NO_DELAY_DETECTED = "NO_DELAY_DETECTED", "No delay detected"
    PAYMENT_PENDING = "PAYMENT_PENDING", "Payment pending"
    RESTAURANT_PREPARATION_DELAY = "RESTAURANT_PREPARATION_DELAY", "Restaurant preparation delay"
    RIDER_UNAVAILABLE = "RIDER_UNAVAILABLE", "Rider unavailable"
    RIDER_NOT_RESPONDING = "RIDER_NOT_RESPONDING", "Rider location not responding"
    PICKUP_DELAY = "PICKUP_DELAY", "Pickup delay"
    DELIVERY_DELAY = "DELIVERY_DELAY", "Delivery delay"
    UNKNOWN = "UNKNOWN", "Unknown"


def decision(reason, detail):
    return {"delay_reason": reason, "detail": detail}


def elapsed_minutes(now, since):
    if since is None or since > now:
        return None
    return (now - since).total_seconds() / 60


def classify_delay(order, *, now, state_since, assigned_since, location, eta_seconds, availability):
    """Availability is a lazy read of current dispatch candidates, not a prediction."""
    state = order.status
    unknown = lambda: decision(DelayReason.UNKNOWN, "Recorded timing is incomplete, so I cannot determine whether the order is late.")
    no_delay = lambda: decision(DelayReason.NO_DELAY_DETECTED, "No delay is detected against the configured timing targets.")
    if state in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        return decision(DelayReason.NO_DELAY_DETECTED, "The order is no longer active; this is not a retrospective lateness assessment.")
    if order.paid_at is None:
        return decision(DelayReason.PAYMENT_PENDING, "Payment has not been confirmed; the restaurant cannot accept the order yet.")
    age = elapsed_minutes(now, state_since)
    if state == OrderStatus.PLACED:
        since_payment = elapsed_minutes(now, order.paid_at)
        if since_payment is None:
            return unknown()
        if since_payment >= settings.SUPPORT_RESTAURANT_ACCEPT_MINUTES:
            return decision(DelayReason.UNKNOWN, "Payment is confirmed, but restaurant acceptance is taking longer than the configured target; the reason is not recorded.")
        return no_delay()
    if state == OrderStatus.ACCEPTED:
        if age is None:
            return unknown()
        if age >= settings.SUPPORT_PREPARATION_MINUTES:
            return decision(DelayReason.RESTAURANT_PREPARATION_DELAY, "The restaurant accepted the order but has not marked it ready within the configured preparation target.")
        return no_delay()
    if state == OrderStatus.READY and order.assigned_rider_id is None:
        if age is None:
            return unknown()
        if age < settings.SUPPORT_DISPATCH_MINUTES:
            return no_delay()
        available = availability()
        if available is False:
            return decision(DelayReason.RIDER_UNAVAILABLE, "No online rider with spare capacity was found in the bounded dispatch search area.")
        if available is None:
            return decision(DelayReason.UNKNOWN, "The order is ready, but current rider availability could not be checked.")
        return decision(DelayReason.UNKNOWN, "The order is ready and has no confirmed rider assignment beyond the dispatch target; a candidate or pending offer exists, but the exact reason is not recorded.")
    if state in (OrderStatus.READY, OrderStatus.PICKED_UP):
        if location["availability"] == "ORDER_CHANGED":
            return decision(DelayReason.UNKNOWN, "The assignment or order state changed while reading the position; a fresh status check is needed.")
        if location["availability"] == "SERVICE_UNAVAILABLE":
            return decision(DelayReason.UNKNOWN, "The rider location service is unavailable; the current rider position and delay cause cannot be confirmed.")
        if location["availability"] != "ONLINE":
            return decision(DelayReason.RIDER_NOT_RESPONDING, "No fresh location ping is available from the assigned rider; the reason for the missing ping is not known.")
        if state == OrderStatus.READY:
            pickup_age = elapsed_minutes(now, assigned_since or state_since)
            if pickup_age is None:
                return unknown()
            if pickup_age >= settings.SUPPORT_PICKUP_MINUTES:
                return decision(DelayReason.PICKUP_DELAY, "The order has not been marked picked up within the configured pickup target.")
            return no_delay()
        if age is None or eta_seconds is None:
            return unknown()
        if age + eta_seconds / 60 >= settings.SUPPORT_DELIVERY_MINUTES:
            return decision(DelayReason.DELIVERY_DELAY, "Elapsed time since pickup plus the estimated remaining journey exceeds the configured delivery target; the exact cause is not known.")
        return no_delay()
    return unknown()
