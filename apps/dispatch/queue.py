"""Durable queue. Claim transactions lock jobs only; processing locks orders first."""
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Case, Exists, IntegerField, OuterRef, Q, Value, When
from django.utils import timezone

from .models import DispatchJob, DispatchOffer, JobStatus, OfferStatus
from .surge import prioritize_due_jobs

LEASE_SECONDS = 15


@dataclass(frozen=True)
class JobClaim:
    job_id: UUID
    order_id: UUID
    token: UUID


def due_jobs(now):
    return DispatchJob.objects.filter(
        Q(status=JobStatus.QUEUED, available_at__lte=now)
        | Q(status=JobStatus.RUNNING, lease_expires_at__lte=now)
        | Q(status=JobStatus.RUNNING, lease_expires_at__isnull=True)
    )


def urgent_jobs(queryset, now):
    pending = DispatchOffer.objects.filter(order_id=OuterRef("order_id"), status=OfferStatus.PENDING)
    # Recovery, already-expired offer work and aged jobs do not compete on
    # pressure. FIFO by due time within this tier prevents new work starvation.
    return queryset.annotate(has_pending=Exists(pending)).filter(
        Q(status=JobStatus.RUNNING) | Q(has_pending=True)
        | Q(created_at__lte=now - timedelta(seconds=settings.SURGE_STARVATION_SECONDS)))


def claim_due_job():
    if not settings.ENABLE_SURGE_PRIORITY:
        return claim_locked()
    now = timezone.now()
    # Advisory, unlocked queries only. The actual claim rechecks eligibility,
    # urgency and lease state under a short job-only transaction.
    ranked = [] if urgent_jobs(due_jobs(now), now).exists() else prioritize_due_jobs(now)
    return claim_locked(surge=True, ranked=ranked)


@transaction.atomic
def claim_locked(*, surge=False, ranked=()):
    now = timezone.now()
    due = due_jobs(now).select_for_update(skip_locked=True)
    job = None
    if surge:
        job = urgent_jobs(due, now).order_by("available_at", "pk").first()
        if job is None and ranked:
            priority = Case(*(When(pk=job_id, then=Value(index)) for index, job_id in enumerate(ranked)),
                            output_field=IntegerField())
            job = due.filter(pk__in=ranked).order_by(priority, "available_at", "pk").first()
    if job is None:
        job = due.order_by("available_at", "pk").first()
    if job is None:
        return None
    job.status = JobStatus.RUNNING
    job.claim_token = uuid4()
    job.lease_expires_at = timezone.now() + timedelta(seconds=LEASE_SECONDS)
    job.attempts += 1
    job.save(update_fields=["status", "claim_token", "lease_expires_at", "attempts", "updated_at"])
    return JobClaim(job.pk, job.order_id, job.claim_token)


def locked_claim(claim):
    """Call after locking the order and any rider/offer, inside a transaction."""
    job = DispatchJob.objects.select_for_update().filter(pk=claim.job_id, order_id=claim.order_id).first()
    if (job is not None and job.status == JobStatus.RUNNING and job.claim_token == claim.token
            and job.lease_expires_at is not None and job.lease_expires_at > timezone.now()):
        return job
    return None


def settle_job(job, *, due=None, error=""):
    job.status = JobStatus.DONE if due is None else JobStatus.QUEUED
    if due is not None:
        job.available_at = due
    job.claim_token = None
    job.lease_expires_at = None
    job.last_error = error
    job.save(update_fields=["status", "available_at", "claim_token", "lease_expires_at", "last_error", "updated_at"])


def schedule_order(order, due):
    """Caller owns the order lock. Invalidate any previous claim."""
    DispatchJob.objects.update_or_create(order=order, defaults={
        "status": JobStatus.QUEUED, "available_at": due, "claim_token": None,
        "lease_expires_at": None, "last_error": "",
    })


def finish_order(order):
    DispatchJob.objects.filter(order=order).update(status=JobStatus.DONE, claim_token=None,
                                                  lease_expires_at=None, updated_at=timezone.now(), last_error="")
