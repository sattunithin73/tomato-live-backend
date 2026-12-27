import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class OrderStatus(models.TextChoices):
    PLACED = "PLACED", "Placed"
    ACCEPTED = "ACCEPTED", "Accepted"
    READY = "READY", "Ready"
    PICKED_UP = "PICKED_UP", "Picked up"
    DELIVERED = "DELIVERED", "Delivered"
    CANCELLED = "CANCELLED", "Cancelled"


class Order(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey("accounts.Customer", on_delete=models.PROTECT, related_name="orders")
    restaurant = models.ForeignKey("accounts.Restaurant", on_delete=models.PROTECT, related_name="orders")
    assigned_rider = models.ForeignKey("riders.Rider", on_delete=models.PROTECT, related_name="orders", null=True, blank=True)
    status = models.CharField(max_length=12, choices=OrderStatus.choices, default=OrderStatus.PLACED)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    items = models.JSONField(default=list)
    pickup_lat = models.FloatField()
    pickup_lng = models.FloatField()
    delivery_lat = models.FloatField()
    delivery_lng = models.FloatField()
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "created_at"], name="order_status_created_idx"),
            models.Index(fields=["customer", "-created_at"], name="order_customer_created_idx"),
            models.Index(fields=["assigned_rider", "status"], name="order_rider_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=OrderStatus.values), name="order_valid_status"),
            models.CheckConstraint(condition=Q(total__gt=0), name="order_positive_total"),
            models.CheckConstraint(condition=Q(pickup_lat__gte=-90, pickup_lat__lte=90), name="order_valid_pickup_lat"),
            models.CheckConstraint(condition=Q(pickup_lng__gte=-180, pickup_lng__lte=180), name="order_valid_pickup_lng"),
            models.CheckConstraint(condition=Q(delivery_lat__gte=-90, delivery_lat__lte=90), name="order_valid_lat"),
            models.CheckConstraint(condition=Q(delivery_lng__gte=-180, delivery_lng__lte=180), name="order_valid_lng"),
            models.CheckConstraint(
                condition=Q(status__in=[OrderStatus.PLACED, OrderStatus.CANCELLED]) | Q(paid_at__isnull=False),
                name="order_payment_before_accept",
            ),
            models.CheckConstraint(
                condition=~Q(status__in=[OrderStatus.PICKED_UP, OrderStatus.DELIVERED]) | Q(assigned_rider__isnull=False),
                name="order_rider_before_pickup",
            ),
        ]


class OrderStatusHistory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="status_history")
    from_status = models.CharField(max_length=12, choices=OrderStatus.choices, null=True, blank=True)
    to_status = models.CharField(max_length=12, choices=OrderStatus.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["order", "created_at"], name="history_order_created_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(from_status__isnull=True) | Q(from_status__in=OrderStatus.values), name="history_valid_from_status"),
            models.CheckConstraint(condition=Q(to_status__in=OrderStatus.values), name="history_valid_to_status"),
        ]


class IdempotencyRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey("accounts.Customer", on_delete=models.PROTECT)
    key = models.CharField(max_length=255)
    request_hash = models.CharField(max_length=64)
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="idempotency_record")
    response_body = models.JSONField(default=dict)
    response_status = models.PositiveSmallIntegerField(default=201)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["customer", "key"], name="idempotency_customer_key_unique")]
