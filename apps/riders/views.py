from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Role
from apps.accounts.permissions import HasRole
from apps.common.errors import ErrorResponseSerializer
from .location_service import LocationUnavailable, get_location_service
from .models import Rider
from .serializers import RiderLocationResponseSerializer, RiderLocationSerializer


class LocationServiceUnavailable(APIException):
    status_code = 503
    default_detail = "Rider location service is temporarily unavailable. Retry shortly."
    default_code = "location_unavailable"


class RiderLocationView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.RIDER]

    @extend_schema(tags=["Riders"], summary="Ingest the authenticated rider's location", request=RiderLocationSerializer,
                   description="Send a ping every five seconds. Redis timestamps freshness; a rider is offline after 60 seconds without a ping.",
                   responses={200: RiderLocationResponseSerializer, 400: ErrorResponseSerializer,
                              401: ErrorResponseSerializer, 403: ErrorResponseSerializer, 503: ErrorResponseSerializer})
    def post(self, request, pk):
        own_id = Rider.objects.filter(user_id=request.user.pk).values_list("pk", flat=True).first()
        if own_id != pk:
            raise PermissionDenied("Riders may only update their own location.")
        serializer = RiderLocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            snapshot = get_location_service().update_location(pk, **serializer.validated_data)
        except LocationUnavailable as exc:
            raise LocationServiceUnavailable() from exc
        return Response(snapshot)
