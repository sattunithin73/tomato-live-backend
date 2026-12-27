import hashlib
import json

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.accounts.models import Customer, Restaurant, Role
from apps.accounts.permissions import is_order_participant
from apps.dispatch.models import DispatchOffer, OfferStatus
from apps.dispatch.queue import finish_order, schedule_order
from apps.riders.models import Rider
from apps.tracking.events import notify_order_after_commit
from .exceptions import OrderConflict
from .models import IdempotencyRecord, Order, OrderStatus, OrderStatusHistory
from .serializers import OrderResponseSerializer


NEXT_STATUS = {
    OrderStatus.PLACED: OrderStatus.ACCEPTED,
    OrderStatus.ACCEPTED: OrderStatus.READY,
    OrderStatus.READY: OrderStatus.PICKED_UP,
    OrderStatus.PICKED_UP: OrderStatus.DELIVERED,
}
ROLE_FOR_STATUS = {
    OrderStatus.ACCEPTED: Role.RESTAURANT,
    OrderStatus.READY: Role.RESTAURANT,
    OrderStatus.PICKED_UP: Role.RIDER,
    OrderStatus.DELIVERED: Role.RIDER,
}
CANCEL_STATES = {
    Role.CUSTOMER: {OrderStatus.PLACED},
    Role.RESTAURANT: {OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.READY},
    Role.ADMIN: {OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.READY},
}


def request_fingerprint(validated):
    payload = {
        "restaurant_id": str(validated["restaurant_id"]),
        "items": validated["items"],
        "total": format(validated["total"], ".2f"),
        "delivery": validated["delivery"],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_idempotency_key(raw):
    key = (raw or "").strip()
    if not key or len(key) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in key):
        raise ValidationError({"Idempotency-Key": "A non-empty key of at most 255 characters is required."})
    return key


@transaction.atomic
def create_order(user, key, validated):
    if user.role != Role.CUSTOMER:
        raise PermissionDenied("Only customers can create orders.")
    # Lock the customer before reading the potentially absent key. Requests for
    # the same customer serialize; the DB unique constraint is a second guard.
    customer = Customer.objects.select_for_update().filter(user=user).first()
    if customer is None:
        raise PermissionDenied("Customer profile is required.")
    fingerprint = request_fingerprint(validated)
    previous = IdempotencyRecord.objects.filter(customer=customer, key=key).first()
    if previous is not None:
        if previous.request_hash != fingerprint:
            raise OrderConflict("Idempotency-Key was already used with a different request.", code="idempotency_conflict")
        return previous.response_body, previous.response_status

    restaurant = Restaurant.objects.filter(pk=validated["restaurant_id"]).first()
    if restaurant is None:
        raise ValidationError({"restaurant_id": "Restaurant does not exist."})
    order = Order.objects.create(
        customer=customer, restaurant=restaurant, items=validated["items"], total=validated["total"],
        pickup_lat=restaurant.lat, pickup_lng=restaurant.lng,
        delivery_lat=validated["delivery"]["lat"], delivery_lng=validated["delivery"]["lng"],
    )
    OrderStatusHistory.objects.create(order=order, to_status=OrderStatus.PLACED, changed_by=user)
    body = dict(OrderResponseSerializer(order).data)
    IdempotencyRecord.objects.create(customer=customer, key=key, request_hash=fingerprint, order=order,
                                     response_body=body, response_status=201)
    return body, 201


def authorize_transition(user, order, target):
    if not is_order_participant(user, order):
        raise PermissionDenied("You do not have access to this order.")
    if order.status in (OrderStatus.CANCELLED, OrderStatus.DELIVERED):
        raise OrderConflict("Terminal orders cannot be modified.")
    if target == OrderStatus.CANCELLED:
        if user.role not in CANCEL_STATES:
            raise PermissionDenied("This role cannot cancel orders.")
        if order.status not in CANCEL_STATES[user.role]:
            raise OrderConflict("Cancellation is not allowed at this order status.")
        return
    if ROLE_FOR_STATUS.get(target) is None:
        raise OrderConflict("Invalid order state transition.")
    if user.role != ROLE_FOR_STATUS[target]:
        raise PermissionDenied("This role cannot perform the requested transition.")
    if NEXT_STATUS.get(order.status) != target:
        raise OrderConflict(f"Cannot transition from {order.status} to {target}.")
    if target == OrderStatus.ACCEPTED and order.paid_at is None:
        raise OrderConflict("Payment must succeed before acceptance.", code="payment_required")


def release_rider_capacity(order, now):
    if order.assigned_rider_id is not None:
        # The order is already locked. Dispatch acceptance must use the same
        # order-before-rider lock order. Guard against decrementing below zero.
        Rider.objects.filter(pk=order.assigned_rider_id, active_order_count__gt=0).update(
            active_order_count=F("active_order_count") - 1, updated_at=now)


@transaction.atomic
def transition_order(user, order_id, target, reason=""):
    # Do not lock nullable joined rider rows: PostgreSQL disallows FOR UPDATE
    # on a nullable outer join. Lock the order itself and then its related rows.
    order = Order.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        raise NotFound("Order does not exist.")
    authorize_transition(user, order, target)
    if target in (OrderStatus.CANCELLED, OrderStatus.DELIVERED):
        rider_ids = set(DispatchOffer.objects.filter(order=order, status=OfferStatus.PENDING).values_list("rider_id", flat=True))
        if order.assigned_rider_id:
            rider_ids.add(order.assigned_rider_id)
        # Lock relevant rider rows before touching offers or the queue.
        list(Rider.objects.select_for_update().filter(pk__in=rider_ids).order_by("pk"))
    previous = order.status
    now = timezone.now()
    order.status = target
    order.save(update_fields=["status", "updated_at"])
    OrderStatusHistory.objects.create(order=order, from_status=previous, to_status=target, changed_by=user, reason=reason)
    if target == OrderStatus.READY:
        schedule_order(order, now)
    elif target == OrderStatus.CANCELLED:
        release_rider_capacity(order, now)
        DispatchOffer.objects.filter(order=order, status__in=[OfferStatus.PENDING, OfferStatus.ACCEPTED]).update(
            status=OfferStatus.CANCELLED, responded_at=now)
        finish_order(order)
    elif target == OrderStatus.DELIVERED:
        release_rider_capacity(order, now)
    notify_order_after_commit(order, "order.status")
    return order
