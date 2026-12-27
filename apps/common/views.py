from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db import connection, DatabaseError
from redis.exceptions import RedisError
from apps.dispatch.heartbeat import worker_is_ready
from apps.riders.location_service import get_location_service


class HealthView(APIView):
    """Process liveness only; not a database or Redis readiness check."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Application liveness",
        responses={200: inline_serializer("HealthResponse", fields={"status": serializers.CharField()})},
    )
    def get(self, request):
        return Response({"status": "ok"})


class ReadinessView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(summary="Database, Redis and dispatch worker readiness",
                   responses={200: inline_serializer("ReadinessResponse", fields={"status": serializers.CharField(), "database": serializers.BooleanField(), "redis": serializers.BooleanField(), "worker": serializers.BooleanField()}), 503: inline_serializer("ReadinessUnavailable", fields={"status": serializers.CharField(), "database": serializers.BooleanField(), "redis": serializers.BooleanField(), "worker": serializers.BooleanField()})})
    def get(self, request):
        checks = {"database": False, "redis": False, "worker": False}
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                checks["database"] = cursor.fetchone() == (1,)
        except DatabaseError:
            pass
        try:
            checks["redis"] = bool(get_location_service().client.ping())
            checks["worker"] = worker_is_ready()
        except RedisError:
            pass
        ready = all(checks.values())
        return Response({"status": "ready" if ready else "unavailable", **checks}, status=200 if ready else 503,
                        headers={"Cache-Control": "no-store"})
