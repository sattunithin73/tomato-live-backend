"""Read-only audit against the same database used by the simulator target."""
from collections import Counter, defaultdict
import os

from scripts.simulator import latency_stats


def capacity_peaks(intervals):
    """Sweep half-open intervals; capacity released at t is available at t."""
    events = defaultdict(list)
    for rider_id, start, end in intervals:
        if start is not None and (end is None or start < end):
            events[rider_id].append((start, 1))
            if end is not None:
                events[rider_id].append((end, -1))
    peaks = {}
    for rider_id, changes in events.items():
        active = peak = 0
        for _, delta in sorted(changes):
            active += delta
            peak = max(active, peak)
        peaks[rider_id] = peak
    return peaks


def audit_simulation(run_id, actors, observed_order_ids):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    import django
    django.setup()
    from django.db import connection, transaction
    from django.utils import timezone
    from apps.accounts.models import Customer
    from apps.dispatch.models import DispatchOffer, OfferStatus
    from apps.orders.models import Order, OrderStatus, OrderStatusHistory
    from apps.riders.models import Rider

    rider_ids = [actor["id"] for actor in actors["riders"]]
    customer_ids = [actor["id"] for actor in actors["customers"]]
    violations = Counter()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        now = timezone.now()
        riders = {str(r.pk): r for r in Rider.objects.filter(pk__in=rider_ids)}
        if len(riders) != len(rider_ids) or Customer.objects.filter(pk__in=customer_ids).count() != len(customer_ids):
            raise RuntimeError("Audit DB does not contain this run's actors. Target and database must match.")
        orders = list(Order.objects.filter(customer_id__in=customer_ids, idempotency_record__key__startswith=f"sim-{run_id}-"))
        order_ids = {str(order.pk) for order in orders}
        if order_ids != observed_order_ids:
            violations["created_order_observation_mismatch"] += len(order_ids ^ observed_order_ids)
        # Include external orders assigned to these unique riders as well, so a
        # shared environment cannot hide additional active capacity usage.
        offers = list(DispatchOffer.objects.filter(order_id__in=order_ids))
        rider_offers = list(DispatchOffer.objects.filter(rider_id__in=rider_ids))
        all_ids = order_ids | {str(offer.order_id) for offer in rider_offers}
        histories = defaultdict(list)
        for row in OrderStatusHistory.objects.filter(order_id__in=all_ids).order_by("created_at", "pk"):
            histories[str(row.order_id)].append(row)
        ready = {oid: next((h.created_at for h in rows if h.to_status == OrderStatus.READY), None) for oid, rows in histories.items()}
        terminal = {oid: next((h.created_at for h in rows if h.to_status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED)), None) for oid, rows in histories.items()}
        accepted = defaultdict(list)
        pending = Counter()
        for offer in offers:
            if (offer.expires_at - offer.offered_at).total_seconds() != 30:
                violations["offer_invalid_timeout"] += 1
            if offer.status == OfferStatus.ACCEPTED:
                accepted[str(offer.order_id)].append(offer)
            elif offer.status == OfferStatus.PENDING:
                pending[str(offer.order_id)] += 1
        latencies = []
        legal = {None: {"PLACED"}, "PLACED": {"ACCEPTED", "CANCELLED"}, "ACCEPTED": {"READY", "CANCELLED"},
                 "READY": {"PICKED_UP", "CANCELLED"}, "PICKED_UP": {"DELIVERED"}, "DELIVERED": set(), "CANCELLED": set()}
        for order in orders:
            oid = str(order.pk)
            matches = accepted[oid]
            if len(matches) > 1:
                violations["duplicate_accepted_offers"] += 1
            if pending[oid] > 1:
                violations["duplicate_pending_offers"] += 1
            if (order.assigned_rider_id is not None) != bool(matches) or any(o.rider_id != order.assigned_rider_id for o in matches):
                violations["assignment_offer_mismatch"] += 1
            for offer in matches:
                if offer.responded_at is None or offer.responded_at >= offer.expires_at or offer.responded_at < offer.offered_at:
                    violations["accepted_outside_offer_window"] += 1
                elif ready.get(oid) is None or offer.responded_at < ready[oid]:
                    violations["assignment_before_ready"] += 1
                else:
                    latencies.append((offer.responded_at - ready[oid]).total_seconds())
            prior = None
            for history in histories[oid]:
                if history.from_status != prior or history.to_status not in legal.get(prior, set()):
                    violations["illegal_history_transition"] += 1
                if history.to_status == OrderStatus.ACCEPTED and (order.paid_at is None or order.paid_at > history.created_at):
                    violations["acceptance_before_payment"] += 1
                prior = history.to_status
            if prior != order.status:
                violations["history_status_mismatch"] += 1
            if order.status not in (OrderStatus.PLACED, OrderStatus.CANCELLED) and not order.paid_at:
                violations["unpaid_accepted_order"] += 1
        intervals, reserved_intervals = [], []
        for offer in rider_offers:
            rid, oid = str(offer.rider_id), str(offer.order_id)
            accepted_at = offer.responded_at if offer.status == OfferStatus.ACCEPTED else None
            end = min(offer.expires_at, offer.responded_at or now, now)
            reserved_intervals.append((rid, offer.offered_at, end))
            if offer.status == OfferStatus.ACCEPTED:
                if accepted_at is None:
                    violations["accepted_offer_missing_timestamp"] += 1
                    continue
                interval = (rid, accepted_at, terminal.get(oid) or now)
                intervals.append(interval)
                reserved_intervals.append(interval)
        peaks = capacity_peaks(intervals)
        reservation_peaks = capacity_peaks(reserved_intervals)
        actual_counts = Counter(str(rid) for rid in Order.objects.filter(assigned_rider_id__in=rider_ids,
                               status__in=[OrderStatus.READY, OrderStatus.PICKED_UP]).values_list("assigned_rider_id", flat=True))
        for rid, rider in riders.items():
            if peaks.get(rid, 0) > rider.capacity:
                violations["historical_capacity_riders"] += 1
            if reservation_peaks.get(rid, 0) > rider.capacity:
                violations["historical_capacity_with_reservations_riders"] += 1
            if rider.active_order_count != actual_counts[rid] or actual_counts[rid] > rider.capacity:
                violations["current_capacity_counter_mismatch"] += 1
        return {"orders_created": len(orders), "orders_assigned": sum(bool(o.assigned_rider_id) for o in orders),
                "orders_delivered": sum(o.status == OrderStatus.DELIVERED for o in orders),
                "orders_pending": sum(o.status not in (OrderStatus.DELIVERED, OrderStatus.CANCELLED) for o in orders),
                "expired_offers": sum(o.status == OfferStatus.EXPIRED for o in offers),
                "overdue_pending_offers": sum(o.status == OfferStatus.PENDING and o.expires_at <= now for o in offers),
                "dispatch_latency_db": latency_stats(latencies), "peak_active_per_rider": max(peaks.values(), default=0),
                "peak_reserved_plus_active_per_rider": max(reservation_peaks.values(), default=0),
                "duplicate_assignments": violations["duplicate_accepted_offers"],
                "capacity_violations": violations["historical_capacity_riders"],
                "violations": {key: count for key, count in violations.items() if count},
                "scope": "Repeatable-read snapshot of run orders, accepted offers, status history and all offers/active counters of run riders. Historical intervals reconstructed from recorded timestamps."}
