from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Role
from apps.accounts.permissions import HasRole
from apps.common.errors import ErrorResponseSerializer
from apps.orders.models import OrderStatus
from apps.riders.location_service import LocationUnavailable
from apps.riders.models import Rider
from apps.riders.views import LocationServiceUnavailable
from .models import DispatchOffer, OfferStatus
from .services import accept_offer


class OfferSerializer(serializers.Serializer):
    offer_id = serializers.UUIDField()
    order_id = serializers.UUIDField()


class OffersResponseSerializer(serializers.Serializer):
    offers = OfferSerializer(many=True)


class AcceptedOfferSerializer(OfferSerializer):
    rider_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=[OfferStatus.ACCEPTED])


class RiderOfferView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.RIDER]

    def check_rider(self, request, pk):
        if not Rider.objects.filter(pk=pk, user_id=request.user.pk).exists():
            raise PermissionDenied("Riders may only access their own offers.")


class OffersView(RiderOfferView):
    @extend_schema(tags=["Dispatch"], summary="List current unexpired rider offers",
                   responses={200: OffersResponseSerializer, 401: ErrorResponseSerializer, 403: ErrorResponseSerializer})
    def get(self, request, pk):
        self.check_rider(request, pk)
        offers = DispatchOffer.objects.filter(rider_id=pk, status=OfferStatus.PENDING, expires_at__gt=timezone.now(),
                                              order__status=OrderStatus.READY, order__assigned_rider__isnull=True)
        return Response({"offers": [{"offer_id": str(offer_id), "order_id": str(order_id)}
                                    for offer_id, order_id in offers.order_by("offered_at").values_list("pk", "order_id")]})


class AcceptOfferView(RiderOfferView):
    @extend_schema(tags=["Dispatch"], summary="Accept a rider offer within 30 seconds", request=None,
                   responses={200: AcceptedOfferSerializer, 401: ErrorResponseSerializer, 403: ErrorResponseSerializer,
                              404: ErrorResponseSerializer, 409: ErrorResponseSerializer, 503: ErrorResponseSerializer})
    def post(self, request, pk, offer_id):
        self.check_rider(request, pk)
        try:
            return Response(accept_offer(pk, offer_id))
        except LocationUnavailable as exc:
            raise LocationServiceUnavailable() from exc
