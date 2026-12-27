"""Atomic Redis window counters; endpoint identity never includes resource IDs."""
import hashlib
import logging
import math

from django.conf import settings
from redis.exceptions import RedisError
from rest_framework.exceptions import APIException, Throttled
from rest_framework.throttling import BaseThrottle

from apps.riders.location_service import get_location_service

logger = logging.getLogger(__name__)

# Both buckets are checked and incremented in the same Redis script. A denied
# request consumes neither quota. First use starts the finite-duration window.
TAKE_QUOTA = """
local window = tonumber(ARGV[1])
local wait = 0
for i, key in ipairs(KEYS) do
    local count = tonumber(redis.call('GET', key) or '0')
    if count >= tonumber(ARGV[i + 1]) then
        local ttl = redis.call('PTTL', key)
        if ttl < 0 then
            redis.call('PEXPIRE', key, window)
            ttl = window
        end
        wait = math.max(wait, ttl, 1)
    end
end
if wait > 0 then return wait end
for _, key in ipairs(KEYS) do
    redis.call('INCR', key)
    if redis.call('PTTL', key) < 0 then redis.call('PEXPIRE', key, window) end
end
return 0
"""

ENDPOINT_SETTINGS = {
    "rider_location": "RATE_LIMIT_LOCATION", "rider_offers": "RATE_LIMIT_OFFERS",
    "token_obtain_pair": "RATE_LIMIT_AUTH", "token_refresh": "RATE_LIMIT_AUTH",
    "payment_webhook": "RATE_LIMIT_WEBHOOK", "eval_actors": "RATE_LIMIT_EVAL",
    "support_ask": "RATE_LIMIT_SUPPORT", "order_tracking": "RATE_LIMIT_TRACK",
}


class RateLimitUnavailable(APIException):
    status_code = 503
    default_code = "rate_limit_unavailable"
    default_detail = "Rate limiting is temporarily unavailable."


def check_quota(endpoint, *, user_id=None, peer=None):
    if not settings.ENABLE_RATE_LIMITING:
        return
    # For users, combine a global user bucket and a per-endpoint bucket. For
    # unauthenticated routes, use the actual peer, not a spoofable XFF header.
    identity = f"user:{user_id}" if user_id is not None else f"peer:{peer or 'unknown'}"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    prefix = f"{settings.REDIS_LOCATION_PREFIX}:throttle:{{{digest}}}"
    keys = [f"{prefix}:{endpoint}"]
    limits = [getattr(settings, ENDPOINT_SETTINGS.get(endpoint, "RATE_LIMIT_DEFAULT"))]
    if user_id is not None:
        keys.append(f"{prefix}:user_total")
        limits.append(settings.RATE_LIMIT_USER)
    try:
        wait_ms = get_location_service().client.eval(TAKE_QUOTA, len(keys), *keys,
                                                     settings.RATE_LIMIT_WINDOW_SECONDS * 1000, *limits)
    except RedisError as exc:
        if settings.RATE_LIMIT_FAIL_OPEN:
            logger.warning("rate_limit_unavailable endpoint=%s", endpoint)
            return
        raise RateLimitUnavailable() from exc
    if wait_ms:
        raise Throttled(wait=math.ceil(wait_ms / 1000))


class EndpointThrottle(BaseThrottle):
    def allow_request(self, request, view):
        if not settings.ENABLE_RATE_LIMITING:
            return True
        endpoint = request.resolver_match.url_name if request.resolver_match else None
        if not request.path.startswith("/api/") or not endpoint:
            return True
        if endpoint == "eval_actors" and not settings.ENABLE_EVAL_ACTORS:
            return True  # Retain exact disabled evaluation endpoint behavior.
        user_id = request.user.pk if request.user.is_authenticated else None
        check_quota(endpoint, user_id=user_id, peer=request.META.get("REMOTE_ADDR"))
        return True


def add_rate_limit_schema(result, generator, request, public):
    for path, operations in result.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for operation in operations.values():
            if not isinstance(operation, dict) or "responses" not in operation:
                continue
            operation["responses"]["429"] = {
                "description": "Configured request quota exceeded (when rate limiting is enabled).",
                "headers": {"Retry-After": {"schema": {"type": "integer"}, "description": "Seconds until quota resets."}},
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
            }
    return result
