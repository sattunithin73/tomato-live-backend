import uuid

from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class OfferStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    ACCEPTED = "ACCEPTED", "Accepted"
    EXPIRED = "EXPIRED", "Expired"
    DECLINED = "DECLINED", "Declined"
    CANCELLED = "CANCELLED", "Cancelled"


class DispatchOffer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="offers")
    rider = models.ForeignKey("riders.Rider", on_delete=models.PROTECT, related_name="offers")
    status = models.CharField(max_length=10, choices=OfferStatus.choices, default=OfferStatus.PENDING)
    offered_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["rider", "status", "expires_at"], name="offer_rider_status_exp_idx"),
            models.Index(fields=["status", "expires_at"], name="offer_status_exp_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=OfferStatus.values), name="offer_valid_status"),
            models.CheckConstraint(condition=Q(expires_at__gt=F("offered_at")), name="offer_valid_expiry"),
            models.UniqueConstraint(fields=["order"], condition=Q(status=OfferStatus.PENDING), name="offer_one_pending_per_order"),
            models.UniqueConstraint(fields=["order"], condition=Q(status=OfferStatus.ACCEPTED), name="offer_one_accepted_per_order"),
        ]


class JobStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    DONE = "DONE", "Done"
    FAILED = "FAILED", "Failed"


class DispatchJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField("orders.Order", on_delete=models.PROTECT, related_name="dispatch_job")
    status = models.CharField(max_length=7, choices=JobStatus.choices, default=JobStatus.QUEUED)
    available_at = models.DateTimeField(default=timezone.now)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    claim_token = models.UUIDField(null=True, blank=True, editable=False)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "available_at"], name="job_status_available_idx"),
            models.Index(fields=["status", "lease_expires_at"], name="job_status_lease_idx"),
        ]
        constraints = [models.CheckConstraint(condition=Q(status__in=JobStatus.values), name="job_valid_status")]
