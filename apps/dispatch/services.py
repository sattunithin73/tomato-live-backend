"""Order -> rider -> offer -> job is the lock order for every mutation."""
import json
import logging
import math
from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import Count, F, Q
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import NotFound

from apps.accounts.models import Role
from apps.orders.exceptions import OrderConflict
from apps.orders.models import Order, OrderStatus
from apps.riders.location_service import MAX_SEARCH_CANDIDATES, get_location_service
from apps.riders.models import Rider
from apps.tracking.events import notify_order_after_commit
from .models import DispatchJob, DispatchOffer, OfferStatus
from .queue import claim_due_job, finish_order, locked_claim, schedule_order, settle_job
from .batching import may_batch, prefer_compatible_batches

logger = logging.getLogger(__name__)
OFFER_SECONDS = 30
RETRY_SECONDS = 2


def dispatchable(order):
    return order.status == OrderStatus.READY and order.assigned_rider_id is None


def pending_count(rider, now):
    return DispatchOffer.objects.filter(rider=rider, status=OfferStatus.PENDING, expires_at__gt=now).count()


def active_rider(rider):
    return rider is not None and rider.user.is_active and rider.user.role == Role.RIDER


def lock_rider(rider_id, *, skip_locked=False):
    return Rider.objects.select_for_update(of=("self",), skip_locked=skip_locked).select_related("user").filter(pk=rider_id).first()


def log_after_commit(event, **fields):
    transaction.on_commit(lambda: logger.info("%s %s", event, json.dumps(fields), extra=fields))


def expire_offer(offer, now):
    offer.status = OfferStatus.EXPIRED
    offer.responded_at = now
    offer.save(update_fields=["status", "responded_at"])
    log_after_commit("offer_expired", order_id=str(offer.order_id), rider_id=str(offer.rider_id), offer_id=str(offer.pk))


@transaction.atomic
def inspect_claim(claim):
    """Expire an old reservation or wait for its deadline; never create two."""
    order = Order.objects.select_for_update().get(pk=claim.order_id)
    pending = DispatchOffer.objects.filter(order=order, status=OfferStatus.PENDING).first()
    if pending is not None:
        lock_rider(pending.rider_id)
        pending = DispatchOffer.objects.select_for_update().get(pk=pending.pk)
    job = locked_claim(claim)
    if job is None:
        return None
    if not dispatchable(order):
        settle_job(job)
        return None
    now = timezone.now()
    if pending is not None:
        if pending.expires_at > now:
            settle_job(job, due=pending.expires_at)
            return None
        expire_offer(pending, now)
    return order.pickup_lat, order.pickup_lng


def candidate_ids(order_id, nearby):
    """Bulk filter before locking, then prefer unattempted riders by distance."""
    ids = [UUID(row["rider_id"]) for row in nearby]
    now = timezone.now()
    available = dict(Rider.objects.filter(pk__in=ids, user__is_active=True, user__role=Role.RIDER)
                    .annotate(reserved=Count("offers", filter=Q(offers__status=OfferStatus.PENDING, offers__expires_at__gt=now)))
                    .filter(active_order_count__lt=F("capacity") - F("reserved")).values_list("pk", "capacity"))
    counts = dict(DispatchOffer.objects.filter(order_id=order_id, rider_id__in=ids)
                  .values("rider_id").annotate(count=Count("pk")).values_list("rider_id", "count"))
    # Python sort is stable: GEOSEARCH distance ordering breaks ties.
    ranked = sorted((rider_id for rider_id in ids if rider_id in available), key=lambda rider_id: counts.get(rider_id, 0))
    if settings.ENABLE_ROUTE_BATCHING and ranked:
        order = Order.objects.get(pk=order_id)
        distances = {UUID(row["rider_id"]): row["distance_km"] for row in nearby}
        return prefer_compatible_batches(order, ranked, available, counts, distances, now)
    return ranked


def within_radius(order, snapshot, radius_km):
    # A rider may have moved since discovery. Recheck the latest coordinates.
    lat1, lat2 = map(math.radians, (order.pickup_lat, snapshot["lat"]))
    delta_lng = math.radians(snapshot["lng"] - order.pickup_lng)
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, max(0, a)))) <= radius_km


@transaction.atomic
def try_offer(claim, rider_id, locations):
    """One candidate per transaction: do not accumulate conflicting rider locks."""
    order = Order.objects.select_for_update().get(pk=claim.order_id)
    rider = lock_rider(rider_id, skip_locked=True)
    if rider is None:
        return False
    if not active_rider(rider) or rider.active_order_count >= rider.capacity:
        return False
    snapshot = locations.get_location(rider.pk)
    job = locked_claim(claim)
    if job is None:
        return None  # Lease lost; stop rather than overwriting a newer claim.
    now = timezone.now()
    if not dispatchable(order):
        settle_job(job)
        return None
    if DispatchOffer.objects.filter(order=order, status=OfferStatus.PENDING).exists():
        return None
    if snapshot is None or not within_radius(order, snapshot, locations.radius_km):
        return False
    if rider.active_order_count + pending_count(rider, now) >= rider.capacity:
        return False
    if not may_batch(order, rider, now):
        return False
    now = timezone.now()
    offer = DispatchOffer.objects.create(order=order, rider=rider, offered_at=now,
                                         expires_at=now + timedelta(seconds=OFFER_SECONDS))
    settle_job(job, due=offer.expires_at)
    log_after_commit("offer_created", order_id=str(order.pk), rider_id=str(rider.pk), offer_id=str(offer.pk))
    return True


@transaction.atomic
def retry_claim(claim, reason):
    order = Order.objects.select_for_update().get(pk=claim.order_id)
    job = locked_claim(claim)
    if job is None:
        return
    if not dispatchable(order):
        settle_job(job)
        return
    due = timezone.now() + timedelta(seconds=RETRY_SECONDS)
    settle_job(job, due=due, error=reason)
    log_after_commit("dispatch_retry", order_id=str(order.pk), reason=reason, attempts=job.attempts)


def process_claim(claim):
    pickup = inspect_claim(claim)
    if pickup is None:
        return
    locations = get_location_service()
    nearby = locations.nearby_riders(*pickup, limit=MAX_SEARCH_CANDIDATES)
    for rider_id in candidate_ids(claim.order_id, nearby):
        result = try_offer(claim, rider_id, locations)
        if result is not False:
            return
    retry_claim(claim, "no_eligible_rider")


def run_dispatch_once():
    claim = claim_due_job()
    if claim is None:
        return False
    try:
        process_claim(claim)
    except Exception:
        logger.exception("dispatch_worker_failure %s", json.dumps({"job_id": str(claim.job_id), "order_id": str(claim.order_id)}))
        # A failed retry transaction is also safe: the abandoned lease expires.
        retry_claim(claim, "worker_failure")
    return True


def offer_response(offer):
    return {"offer_id": str(offer.pk), "order_id": str(offer.order_id), "rider_id": str(offer.rider_id), "status": offer.status}


@transaction.atomic
def accept_locked(order_id, rider_id, offer_id):
    order = Order.objects.select_for_update().get(pk=order_id)
    rider = lock_rider(rider_id)
    offer = DispatchOffer.objects.select_for_update().get(pk=offer_id, order=order, rider_id=rider_id)
    if offer.status == OfferStatus.ACCEPTED and order.assigned_rider_id == rider_id:
        return offer_response(offer), None
    if offer.status == OfferStatus.EXPIRED:
        return None, ("Offer has expired.", "offer_expired")
    if offer.status != OfferStatus.PENDING or not dispatchable(order):
        return None, ("Offer is no longer available.", "offer_unavailable")

    # Acquire the existing job lock last, before the final deadline check.
    DispatchJob.objects.select_for_update().filter(order=order).first()
    now = timezone.now()
    if offer.expires_at > now:
        snapshot = get_location_service().get_location(rider_id) if active_rider(rider) else None
        now = timezone.now()  # Check deadline again after the Redis round trip.
    else:
        snapshot = None
    reserved = pending_count(rider, now) if snapshot is not None else 0
    route_ok = may_batch(order, rider, now) if snapshot is not None else True
    now = timezone.now()
    if offer.expires_at <= now:
        expire_offer(offer, now)
        schedule_order(order, now)
        return None, ("Offer has expired.", "offer_expired")
    if snapshot is None or rider.active_order_count >= rider.capacity or rider.active_order_count + reserved > rider.capacity:
        offer.status = OfferStatus.DECLINED
        offer.responded_at = now
        offer.save(update_fields=["status", "responded_at"])
        schedule_order(order, now)
        return None, ("Rider is offline or has no available capacity.", "rider_unavailable")
    if not route_ok:
        offer.status = OfferStatus.DECLINED
        offer.responded_at = now
        offer.save(update_fields=["status", "responded_at"])
        schedule_order(order, now)
        return None, ("Rider's current route is incompatible with this order.", "route_incompatible")

    # The pending reservation becomes an active assignment, all under the rider lock.
    rider.active_order_count += 1
    rider.save(update_fields=["active_order_count", "updated_at"])
    order.assigned_rider = rider
    order.save(update_fields=["assigned_rider", "updated_at"])
    offer.status = OfferStatus.ACCEPTED
    offer.responded_at = now
    offer.save(update_fields=["status", "responded_at"])
    finish_order(order)
    notify_order_after_commit(order, "order.assigned")
    ready_at = order.status_history.filter(to_status=OrderStatus.READY).values_list("created_at", flat=True).first()
    log_after_commit("order_assigned", order_id=str(order.pk), rider_id=str(rider.pk), offer_id=str(offer.pk),
                     assignment_latency_ms=int((now - (ready_at or offer.offered_at)).total_seconds() * 1000))
    return offer_response(offer), None


def accept_offer(rider_id, offer_id):
    order_id = DispatchOffer.objects.filter(pk=offer_id, rider_id=rider_id).values_list("order_id", flat=True).first()
    if order_id is None:
        raise NotFound("Offer does not exist.")
    result, conflict = accept_locked(order_id, rider_id, offer_id)
    if conflict:
        # Raise outside atomic so expiry/retry scheduling is committed on HTTP 409.
        raise OrderConflict(conflict[0], code=conflict[1])
    return result
