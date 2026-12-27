from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Role
from apps.accounts.permissions import HasRole, IsOrderParticipantOrAdmin
from apps.common.errors import ErrorResponseSerializer
from .models import Order
from .serializers import OrderCreateSerializer, OrderResponseSerializer, OrderStatusSerializer
from .services import create_order, transition_order, validate_idempotency_key


ORDER_ERRORS = {400: ErrorResponseSerializer, 401: ErrorResponseSerializer, 403: ErrorResponseSerializer,
                404: ErrorResponseSerializer, 409: ErrorResponseSerializer}


class OrderCreateView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.CUSTOMER]

    @extend_schema(tags=["Orders"], summary="Create an order idempotently", request=OrderCreateSerializer,
                   parameters=[OpenApiParameter(name="Idempotency-Key", type=OpenApiTypes.STR, location=OpenApiParameter.HEADER, required=True)],
                   responses={201: OrderResponseSerializer, **ORDER_ERRORS})
    def post(self, request):
        key = validate_idempotency_key(request.headers.get("Idempotency-Key"))
        serializer = OrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        body, status_code = create_order(request.user, key, serializer.validated_data)
        return Response(body, status=status_code)


class OrderDetailView(RetrieveAPIView):
    queryset = Order.objects.select_related("customer", "restaurant", "assigned_rider")
    serializer_class = OrderResponseSerializer
    permission_classes = [IsAuthenticated, IsOrderParticipantOrAdmin]

    @extend_schema(tags=["Orders"], summary="Read an order as a participant or admin", responses={200: OrderResponseSerializer, **ORDER_ERRORS})
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class OrderStatusView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Orders"], summary="Change order status using legal transitions and role ownership",
                   request=OrderStatusSerializer, responses={200: OrderResponseSerializer, **ORDER_ERRORS})
    def post(self, request, pk):
        serializer = OrderStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = transition_order(request.user, pk, serializer.validated_data["status"], serializer.validated_data["reason"])
        return Response(OrderResponseSerializer(order).data)
