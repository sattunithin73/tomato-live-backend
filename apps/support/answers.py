"""Render customer answers exclusively from verified tool facts."""
import math

from apps.orders.models import OrderStatus


FOCUSES = ("status", "delay", "preparation", "pickup", "eta", "payment", "location", "timeline")

STATUS_TEXT = {
    OrderStatus.PLACED: "Your order has been placed and is awaiting restaurant acceptance.",
    OrderStatus.ACCEPTED: "The restaurant has accepted your order; it has not yet marked the food ready.",
    OrderStatus.READY: "The restaurant has marked your food ready for pickup.",
    OrderStatus.PICKED_UP: "Your rider has picked up the food; delivery is not yet confirmed.",
    OrderStatus.DELIVERED: "Your order is marked delivered.",
    OrderStatus.CANCELLED: "Your order is cancelled.",
}


def fallback_focus(question):
    text = question.lower()
    for focus, words in (
        ("delay", ("late", "delay", "taking so long", "taking long", "why")),
        ("eta", ("when", "arrive", "arrival", "eta", "how long", "time")),
        ("pickup", ("picked up", "pickup", "pick up", "collected")),
        ("preparation", ("prepare", "ready", "cook", "restaurant")),
        ("payment", ("paid", "payment", "refund")),
        ("timeline", ("timeline", "history")),
        ("location", ("where", "location", "track", "rider")),
    ):
        if any(word in text for word in words):
            return focus
    return "status"


def render_answer(facts, focus):
    status = facts["get_order_status"]
    state = status["status"]
    payment = facts["get_payment_status"]
    location = facts["get_rider_location"]
    eta = facts["get_order_eta"]["eta_seconds"]
    delay = facts["classify_delay_reason"]
    status_text = STATUS_TEXT[state]

    prepared = {True: "Yes, the restaurant has marked the food ready.", False: "The restaurant has not yet marked the food ready.",
                None: "The records do not confirm whether the restaurant prepared the food before cancellation."}[status["restaurant_prepared"]]
    picked = {True: "Yes, pickup is recorded.", False: "Pickup has not been recorded.",
              None: "The records do not confirm pickup before cancellation."}[status["picked_up"]]
    payment_text = "Payment is confirmed." if payment["payment_status"] == "PAID" else "Payment is not confirmed."
    if state == OrderStatus.DELIVERED:
        eta_text = "There is no remaining delivery ETA (0 seconds)."
    elif state == OrderStatus.CANCELLED:
        eta_text = "There is no arrival estimate for a cancelled order."
    elif eta is None:
        eta_text = "I cannot estimate the arrival time without a fresh assigned rider location."
    else:
        minutes = math.ceil(eta / 60)
        eta_text = f"Estimated remaining journey: about {minutes} minute{'s' if minutes != 1 else ''} ({eta} seconds). This is not a live traffic prediction or a guaranteed arrival time."

    location_text = {
        "UNASSIGNED": "No rider has been assigned yet.",
        "NO_FRESH_PING": "An assigned rider has no fresh location ping, so I cannot confirm their current position.",
        "SERVICE_UNAVAILABLE": "The location service is temporarily unavailable; I cannot confirm the rider's position.",
        "TERMINAL_ORDER": "Live rider tracking is no longer available for this order.",
        "ORDER_CHANGED": "The order or assignment changed while reading the location. Please check the latest status.",
    }.get(location["availability"], "")
    if location["availability"] == "ONLINE":
        location_text = f"The rider's last fresh GPS position is {location['latitude']:.5f}, {location['longitude']:.5f} (UTC timestamp: {location['last_seen_at']})."
    timeline = facts["get_order_timeline"]["transitions"]
    timeline_text = "Recorded timeline: " + "; ".join(f"{entry['status']} at {entry['at']}" for entry in timeline) + "." if timeline else "The status history is not available."

    highlighted = {"status": status_text, "delay": delay["detail"], "preparation": prepared, "pickup": picked,
                   "eta": eta_text, "payment": payment_text, "location": location_text, "timeline": timeline_text}[focus]
    # Always report the authoritative state, ETA and delay evidence, even if
    # the model chose an unexpected focus. Never interpolate model prose.
    parts = [highlighted, status_text]
    if state == OrderStatus.READY and not status["rider_assigned"]:
        parts.append("No rider has been assigned yet.")
    if state == OrderStatus.PLACED:
        parts.append(payment_text)
    parts.extend([delay["detail"], eta_text])
    return " ".join(dict.fromkeys(part for part in parts if part))
