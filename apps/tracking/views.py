from django.http import JsonResponse, StreamingHttpResponse
from django.conf import settings
from asgiref.sync import sync_to_async
from rest_framework.exceptions import APIException

from apps.common.errors import error_body
from apps.common.throttling import check_quota
from .access import authenticate_tracking
from .stream import track_order


class TrackingResponse(StreamingHttpResponse):
    """Expose the actual async generator so ASGI's aclosing closes it directly."""
    def __init__(self, stream):
        self.stream = stream
        super().__init__(stream, content_type="text/event-stream; charset=utf-8", headers={
            "Cache-Control": "no-cache, no-store, no-transform",
            "X-Accel-Buffering": "no",
            "Vary": "Authorization",
        })

    def __aiter__(self):
        return self.stream  # Already yields UTF-8 bytes.


async def order_tracking(request, pk):
    if request.method != "GET":
        return JsonResponse(error_body(405), status=405, headers={"Allow": "GET"})
    if not hasattr(request, "scope"):
        return JsonResponse(error_body(503, message="Tracking requires the ASGI server."), status=503)
    try:
        principal = await authenticate_tracking(request, pk)
        if settings.ENABLE_RATE_LIMITING:
            await sync_to_async(check_quota, thread_sensitive=False)("order_tracking", user_id=principal.user_id)
    except APIException as exc:
        status = exc.status_code
        code = exc.get_codes()
        headers = {"WWW-Authenticate": 'Bearer realm="api"'} if status == 401 else {}
        if getattr(exc, "wait", None) is not None:
            headers["Retry-After"] = str(exc.wait)
        return JsonResponse(error_body(status, code=code if isinstance(code, str) else exc.default_code,
                                       message=str(exc.detail) if isinstance(exc.detail, str) else "Invalid access token."),
                            status=status, headers=headers)
    return TrackingResponse(track_order(principal, pk))
