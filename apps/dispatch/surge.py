"""Advisory demand pressure over a bounded window of due, dispatchable jobs."""
from collections import defaultdict
import math

from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q

from apps.accounts.models import Role
from apps.orders.models import OrderStatus
from apps.riders.location_service import LocationUnavailable, get_location_service
from apps.riders.models import Rider
from .models import DispatchJob, DispatchOffer, JobStatus, OfferStatus


def pressure_score(demand, slots):
    # A completely unserviceable cell should not monopolize dispatch. It will
    # still be processed via normal FIFO/aging/retries, and reconsidered later.
    return demand / slots if slots > 0 else 0.0


def available_slots(nearby, now):
    ids = [item["rider_id"] for item in nearby]
    rows = Rider.objects.filter(pk__in=ids, user__is_active=True, user__role=Role.RIDER).annotate(
        reserved=Count("offers", filter=Q(offers__status=OfferStatus.PENDING, offers__expires_at__gt=now)))
    return sum(max(0, capacity - active - reserved) for capacity, active, reserved in
               rows.values_list("capacity", "active_order_count", "reserved"))


def prioritize_due_jobs(now):
    """Return ordered job IDs, not locks or assignments.

    Sample the oldest due, unassigned READY orders; group pickup coordinates in
    small geographic cells. Score each bounded cell by sampled demand / online
    available slots. No Redis calls occur in the job-claim transaction.
    """
    pending = DispatchOffer.objects.filter(order_id=OuterRef("order_id"), status=OfferStatus.PENDING)
    rows = list(DispatchJob.objects.filter(status=JobStatus.QUEUED, available_at__lte=now,
                        order__status=OrderStatus.READY, order__assigned_rider__isnull=True)
                .filter(~Exists(pending)).order_by("available_at", "pk")
                .values_list("pk", "order__pickup_lat", "order__pickup_lng")[:settings.SURGE_LOOKAHEAD_JOBS])
    if len(rows) < 2:
        return []  # No reason to change ordinary FIFO.
    cells = defaultdict(list)
    for job_id, lat, lng in rows:
        cell = (math.floor(lat / settings.SURGE_CELL_DEGREES), math.floor(lng / settings.SURGE_CELL_DEGREES))
        cells[cell].append((job_id, lat, lng))
    if len(cells) < 2:
        return []
    scores = {}
    locations = get_location_service()
    try:
        for group in list(cells.values())[:settings.SURGE_MAX_CELLS]:
            lat = sum(row[1] for row in group) / len(group)
            lng = sum(row[2] for row in group) / len(group)
            nearby = locations.nearby_riders(lat, lng, radius_km=min(locations.radius_km, settings.SURGE_RADIUS_KM),
                                              limit=settings.SURGE_RIDER_LIMIT, prune_stale=False)
            score = pressure_score(len(group), available_slots(nearby, now))
            scores.update((row[0], score) for row in group)
    except (LocationUnavailable, ValueError):
        return []  # Advisory Redis trouble must not stop or reorder ordinary FIFO claims.
    # Stable ordering preserves oldest due work within equal pressure and
    # unscored groups. Aging in queue.py prevents perpetual bypass.
    return sorted((row[0] for row in rows), key=lambda job_id: -scores.get(job_id, 0.0))
