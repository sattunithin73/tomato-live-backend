"""Read-only tools bound to one authorized order; no model-supplied identifiers."""
from datetime import datetime, timezone as utc_timezone
from functools import cached_property

from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

from apps.accounts.models import Role
from apps.dispatch.models import OfferStatus
from apps.dispatch.services import candidate_ids
from apps.orders.models import Order, OrderStatus
from apps.riders.location_service import LocationUnavailable, MAX_SEARCH_CANDIDATES, get_location_service
from apps.tracking.eta import estimate_eta_seconds
from .delays import classify_delay


TOOL_DESCRIPTIONS = {
    "get_order_status": "Read the authorized order's recorded status, preparation and pickup state.",
    "get_payment_status": "Read the order's confirmed payment status and payment timestamp.",
    "get_rider_location": "Read the assigned rider's fresh position and availability, if available.",
    "get_order_eta": "Read the current estimated remaining journey in seconds or null if unavailable.",
    "get_order_timeline": "Read recorded order status transitions and timestamps.",
    "classify_delay_reason": "Read the deterministic operational delay classification and supporting evidence.",
}


FUNCTION_TOOLS = [{"type": "function", "function": {"name": name, "description": description,
    "strict": True, "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}}
    for name, description in TOOL_DESCRIPTIONS.items()]


class InvalidToolCall(ValueError):
    pass


def authorize_order(user, order):
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied("Active authentication required.")
    if user.role == Role.ADMIN:
        return
    if user.role != Role.CUSTOMER or order.customer.user_id != user.pk:
        raise PermissionDenied("You do not have access to this order's support tools.")


def iso(timestamp):
    return timestamp.isoformat() if timestamp is not None else None


class OrderTools:
    def __init__(self, user, order):
        authorize_order(user, order)
        self.order = order
        self.now = timezone.now()
        self._results = {}

    @classmethod
    def for_order(cls, user, order_id):
        order = Order.objects.select_related("customer").filter(pk=order_id).first()
        if order is None:
            raise NotFound("Order does not exist.")
        return cls(user, order)

    @cached_property
    def history(self):
        # Every legal status appears at most once. Do not expose actor IDs,
        # free-form cancellation notes or other user-supplied text to the model.
        rows = list(self.order.status_history.filter(created_at__lte=self.now).order_by("created_at", "pk")[:20])
        if rows and rows[-1].to_status != self.order.status:
            matching = [i for i, row in enumerate(rows) if row.to_status == self.order.status]
            rows = rows[:matching[-1] + 1] if matching else []
        return rows

    @cached_property
    def state_since(self):
        if self.order.status == OrderStatus.PLACED:
            return self.order.created_at
        return next((row.created_at for row in reversed(self.history) if row.to_status == self.order.status), None)

    @cached_property
    def assigned_since(self):
        if not self.order.assigned_rider_id:
            return None
        return self.order.offers.filter(status=OfferStatus.ACCEPTED, rider_id=self.order.assigned_rider_id,
                                        responded_at__lte=self.now).values_list("responded_at", flat=True).first()

    @cached_property
    def location_service(self):
        return get_location_service()

    @cached_property
    def location(self):
        order = self.order
        if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
            return {"availability": "TERMINAL_ORDER", "latitude": None, "longitude": None, "last_seen_at": None}
        if not order.assigned_rider_id:
            return {"availability": "UNASSIGNED", "latitude": None, "longitude": None, "last_seen_at": None}
        # Do not expose a rider who has since finished this delivery. Verify
        # the live assignment before and after the Redis position lookup.
        active_assignment = Order.objects.filter(pk=order.pk, assigned_rider_id=order.assigned_rider_id,
                                                 status__in=[OrderStatus.READY, OrderStatus.PICKED_UP])
        if not active_assignment.exists():
            return {"availability": "ORDER_CHANGED", "latitude": None, "longitude": None, "last_seen_at": None}
        try:
            point = self.location_service.get_location(order.assigned_rider_id, include_stale=True)
        except LocationUnavailable:
            return {"availability": "SERVICE_UNAVAILABLE", "latitude": None, "longitude": None, "last_seen_at": None}
        if not active_assignment.exists():
            return {"availability": "ORDER_CHANGED", "latitude": None, "longitude": None, "last_seen_at": None}
        online = point is not None and point["online"]
        return {"availability": "ONLINE" if online else "NO_FRESH_PING",
                "latitude": point["lat"] if online else None, "longitude": point["lng"] if online else None,
                "last_seen_at": iso(datetime.fromtimestamp(point["last_seen_ms"] / 1000, tz=utc_timezone.utc)) if point else None}

    @cached_property
    def eta(self):
        point = {"lat": self.location["latitude"], "lng": self.location["longitude"]} if self.location["availability"] == "ONLINE" else None
        return estimate_eta_seconds(self.order, point)

    def rider_available(self):
        try:
            nearby = self.location_service.nearby_riders(self.order.pickup_lat, self.order.pickup_lng,
                                                        limit=MAX_SEARCH_CANDIDATES, prune_stale=False)
            if candidate_ids(self.order.pk, nearby):
                return True
            # An online rider who currently holds this order's pending offer is
            # a candidate even if that reservation consumes their last seat.
            pending = self.order.offers.filter(status=OfferStatus.PENDING, expires_at__gt=timezone.now(),
                                               rider__user__is_active=True, rider__user__role=Role.RIDER).first()
            return bool(pending and self.location_service.get_location(pending.rider_id))
        except LocationUnavailable:
            return None
        except ValueError:
            return None  # Coordinates outside supported Redis GEO bounds.

    def get_order_status(self):
        state = self.order.status
        seen = {row.to_status for row in self.history} | {state}
        ready = bool(seen & {OrderStatus.READY, OrderStatus.PICKED_UP, OrderStatus.DELIVERED})
        picked = bool(seen & {OrderStatus.PICKED_UP, OrderStatus.DELIVERED})
        return {"status": state, "restaurant_prepared": ready if state != OrderStatus.CANCELLED or ready else None,
                "picked_up": picked if state != OrderStatus.CANCELLED or picked else None,
                "rider_assigned": self.order.assigned_rider_id is not None, "status_since": iso(self.state_since)}

    def get_payment_status(self):
        return {"payment_status": "PAID" if self.order.paid_at else "UNPAID", "paid_at": iso(self.order.paid_at)}

    def get_rider_location(self):
        return self.location

    def get_order_eta(self):
        return {"eta_seconds": self.eta, "estimate_only": True}

    def get_order_timeline(self):
        return {"transitions": [{"status": row.to_status, "at": iso(row.created_at)} for row in self.history]}

    def classify_delay_reason(self):
        return classify_delay(self.order, now=self.now, state_since=self.state_since, assigned_since=self.assigned_since,
                              location=self.location, eta_seconds=self.eta, availability=self.rider_available)

    def invoke(self, name, arguments):
        if name not in TOOL_DESCRIPTIONS or not isinstance(arguments, dict) or arguments:
            raise InvalidToolCall("Unknown tool or arguments; only the bound order is allowed.")
        if name not in self._results:
            self._results[name] = getattr(self, name)()
        return self._results[name]

    def facts(self):
        return {name: self.invoke(name, {}) for name in TOOL_DESCRIPTIONS}
