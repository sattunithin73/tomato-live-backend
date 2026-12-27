from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.orders.models import Order, OrderStatus
from apps.tracking.events import notify_order_after_commit
from .exceptions import PaymentConflict
from .models import PaymentEvent


def event_response(event, status):
    return {"id": event.provider_event_id, "order_id": str(event.order_id), "status": status, "payment_status": "PAID"}


def acknowledge_existing(event, *, order, event_type, amount):
    if (event.order_id != order.pk or event.event_type != event_type or event.amount != amount
            or event.processed_at is None or order.paid_at is None):
        raise PaymentConflict("Event ID was already used for a different or incomplete payment.", code="payment_event_conflict")
    return event_response(event, "duplicate")


@transaction.atomic
def process_payment_event(validated):
    """Apply one successful mock payment; callers must verify the signature first."""
    event_id = validated["id"]
    event_type = validated["type"]
    order_id = validated["data"]["order_id"]
    amount = validated["data"]["amount"]

    # The same lock is used by order transitions, including acceptance and
    # cancellation. A retry cannot race an unpaid-to-paid update.
    order = Order.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        raise NotFound("Order does not exist.")
    previous = PaymentEvent.objects.filter(provider_event_id=event_id).first()
    if previous is not None:
        return acknowledge_existing(previous, order=order, event_type=event_type, amount=amount)

    if amount != order.total:
        raise ValidationError({"data": {"amount": "Payment amount must match the order total."}})
    if order.paid_at is not None:
        raise PaymentConflict("Order is already paid by another event.", code="order_already_paid")
    if order.status != OrderStatus.PLACED:
        raise PaymentConflict("Payment can only be applied to a PLACED order.", code="order_not_payable")

    now = timezone.now()
    try:
        # Different orders have different row locks. The globally unique event
        # ID still prevents cross-order collisions. Use a savepoint so we can
        # safely inspect the winning event after a uniqueness violation.
        with transaction.atomic():
            event = PaymentEvent.objects.create(provider_event_id=event_id, event_type=event_type,
                                                order=order, amount=amount, processed_at=now)
    except IntegrityError:
        previous = PaymentEvent.objects.filter(provider_event_id=event_id).first()
        if previous is None:
            raise
        return acknowledge_existing(previous, order=order, event_type=event_type, amount=amount)

    order.paid_at = now
    order.save(update_fields=["paid_at", "updated_at"])
    notify_order_after_commit(order, "order.payment")
    return event_response(event, "processed")
