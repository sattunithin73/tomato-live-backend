"""Two-order route compatibility based on bounded straight-line distances."""
from collections import defaultdict
from itertools import permutations

from django.conf import settings

from apps.orders.models import Order, OrderStatus
from apps.tracking.eta import haversine_km
from .models import DispatchOffer, OfferStatus


ACTIVE = (OrderStatus.READY, OrderStatus.PICKED_UP)
COORDINATES = ("pickup_lat", "pickup_lng", "delivery_lat", "delivery_lng")


def route_points(order):
    return ((order.pickup_lat, order.pickup_lng), (order.delivery_lat, order.delivery_lng))


def compatible_routes(first, second):
    """Both pickup/drop clusters and shared journey overhead must be small.

    Compare the shortest of the four pickup-pickup-drop-drop sequences
    against the longer standalone pickup-to-drop route. No traffic prediction.
    """
    pickup_a, drop_a = first
    pickup_b, drop_b = second
    if (haversine_km(pickup_a, pickup_b) > settings.BATCH_PICKUP_GAP_KM
            or haversine_km(drop_a, drop_b) > settings.BATCH_DELIVERY_GAP_KM):
        return False
    standalone = max(haversine_km(pickup_a, drop_a), haversine_km(pickup_b, drop_b))
    shared = min(sum(haversine_km(a, b) for a, b in zip(route, route[1:]))
                 for pickups in permutations((pickup_a, pickup_b))
                 for drops in permutations((drop_a, drop_b))
                 for route in [(*pickups, *drops)])
    return shared - standalone <= settings.BATCH_MAX_DETOUR_KM


def load_routes(rider_ids, now, *, exclude_order_id):
    """Bulk-read active assignments and live reservations; no other order locks.

    Caller holds the target rider lock for authoritative rechecks. Assignment,
    terminal status changes and reservation creation all serialize on that lock.
    """
    result = defaultdict(dict)
    rows = Order.objects.filter(assigned_rider_id__in=rider_ids, status__in=ACTIVE).exclude(pk=exclude_order_id)
    for rid, oid, plat, plng, dlat, dlng in rows.values_list("assigned_rider_id", "pk", *COORDINATES):
        result[rid][oid] = ((plat, plng), (dlat, dlng))
    reserved = DispatchOffer.objects.filter(rider_id__in=rider_ids, status=OfferStatus.PENDING,
                                            expires_at__gt=now).exclude(order_id=exclude_order_id)
    for rid, oid, plat, plng, dlat, dlng in reserved.values_list("rider_id", "order_id", *(f"order__{name}" for name in COORDINATES)):
        result[rid][oid] = ((plat, plng), (dlat, dlng))
    return result


def may_batch(order, rider, now):
    if not settings.ENABLE_ROUTE_BATCHING or rider.capacity != 2:
        return True
    existing = load_routes([rider.pk], now, exclude_order_id=order.pk).get(rider.pk, {})
    return not existing or (len(existing) == 1 and compatible_routes(route_points(order), next(iter(existing.values()))))


def prefer_compatible_batches(order, candidates, capacities, attempts, distances, now):
    """Within each retry tier, prefer a compatible loaded rider only if nearby.

    Idle riders retain distance ordering. Incompatible pairs are not offered;
    capacity other than exactly two follows the original dispatch policy.
    This ranking is advisory until the rider lock is acquired.
    """
    double_capacity = [rid for rid in candidates if capacities[rid] == 2]
    if not double_capacity:
        return candidates
    routes = load_routes(double_capacity, now, exclude_order_id=order.pk)
    target = route_points(order)
    groups = defaultdict(list)
    for rid in candidates:
        existing = routes.get(rid, {})
        compatible = len(existing) == 1 and compatible_routes(target, next(iter(existing.values())))
        if capacities[rid] == 2 and existing and not compatible:
            continue
        groups[attempts.get(rid, 0)].append((rid, compatible))
    ranked = []
    for tier in sorted(groups):
        group = groups[tier]
        nearest = min(distances[rid] for rid, _ in group)
        preferred = [rid for rid, match in group if match and distances[rid] <= nearest + settings.BATCH_EXTRA_PICKUP_KM]
        ranked.extend(preferred)
        ranked.extend(rid for rid, _ in group if rid not in preferred)
    return ranked
