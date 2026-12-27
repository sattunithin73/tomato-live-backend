import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Rider(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="rider")
    capacity = models.PositiveSmallIntegerField(default=2)
    active_order_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(capacity__gte=1), name="rider_positive_capacity"),
            models.CheckConstraint(
                condition=Q(active_order_count__gte=0, active_order_count__lte=F("capacity")),
                name="rider_within_capacity",
            ),
        ]
