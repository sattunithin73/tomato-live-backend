from http import HTTPStatus

from asgiref.sync import iscoroutinefunction, markcoroutinefunction
from django.http import JsonResponse
from rest_framework import serializers
from rest_framework.views import exception_handler


ERROR_CODES = {
    400: "bad_request", 401: "not_authenticated", 403: "permission_denied",
    404: "not_found", 405: "method_not_allowed", 409: "conflict", 415: "unsupported_media_type",
    429: "throttled", 500: "server_error", 503: "service_unavailable",
}


def error_body(status, *, code=None, message=None, details=None):
    return {"error": {
        "code": code or ERROR_CODES.get(status, "request_failed"),
        "message": message or HTTPStatus(status).phrase,
        "details": details if details is not None else {},
    }}


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        # Unexpected exceptions remain visible to Django's server logging.
        return None
    data = response.data
    if isinstance(exc, serializers.ValidationError):
        response.data = error_body(response.status_code, code="validation_error", message="Invalid input.", details=data)
        return response
    codes = exc.get_codes() if hasattr(exc, "get_codes") else None
    code = codes if isinstance(codes, str) else getattr(exc, "default_code", None)
    detail = data.get("detail") if isinstance(data, dict) else None
    response.data = error_body(response.status_code, code=code, message=str(detail) if detail else None)
    return response


class APIErrorMiddleware:
    """Normalize Django-level errors (e.g. unmatched URLs) for API paths."""

    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        self.is_async = iscoroutinefunction(get_response)
        if self.is_async:
            markcoroutinefunction(self)

    def __call__(self, request):
        if self.is_async:
            return self.__acall__(request)
        return self.normalize(request, self.get_response(request))

    async def __acall__(self, request):
        return self.normalize(request, await self.get_response(request))

    @staticmethod
    def normalize(request, response):
        if request.path.startswith("/api/") and response.status_code >= 400 and not response.get("Content-Type", "").startswith("application/json"):
            result = JsonResponse(error_body(response.status_code), status=response.status_code)
            for header in ("WWW-Authenticate", "Allow", "Retry-After"):
                if header in response:
                    result[header] = response[header]
            return result
        return response


class ErrorDetailSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    details = serializers.JSONField()


class ErrorResponseSerializer(serializers.Serializer):
    error = ErrorDetailSerializer()
