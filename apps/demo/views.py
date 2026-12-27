"""Optional demo UI. Neither endpoint replaces a challenge API."""
import json
import time

from django.conf import settings
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Role
from apps.accounts.permissions import HasRole
from apps.common.errors import ErrorResponseSerializer
from apps.orders.models import Order
from apps.payments.exceptions import InvalidWebhookSignature, WebhookUnavailable
from apps.payments.serializers import PaymentWebhookSerializer, PaymentWebhookResponseSerializer
from apps.payments.services import process_payment_event
from apps.payments.signatures import make_signature, verify_signature


@never_cache
@require_safe
def dashboard(request):
    response = render(request, "demo/index.html", {"eval_enabled": settings.ENABLE_EVAL_ACTORS})
    # OSM requires an accurate cross-origin Referer. Only the origin is sent;
    # this public page never includes order IDs or tokens in its URL.
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def is_eval_actor(user, role):
    return (user.role == role and user.username.startswith(f"eval-{role.lower()}-")
            and not user.has_usable_password())


class DemoOrderView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.CUSTOMER]

    def initial(self, request, *args, **kwargs):
        if not settings.ENABLE_EVAL_ACTORS:
            raise NotFound()
        super().initial(request, *args, **kwargs)

    def get_demo_order(self, request, pk):
        order = get_object_or_404(Order.objects.select_related("customer__user", "restaurant__user"), pk=pk)
        if (order.customer.user_id != request.user.pk or not is_eval_actor(request.user, Role.CUSTOMER)
                or not is_eval_actor(order.restaurant.user, Role.RESTAURANT)):
            raise PermissionDenied("Only the demo order's evaluation customer may use this endpoint.")
        return order


class DemoPaymentView(DemoOrderView):
    @extend_schema(tags=["Demo"], summary="Simulate a signed payment for an evaluation order", request=None,
                   responses={200: PaymentWebhookResponseSerializer, 403: ErrorResponseSerializer,
                              404: ErrorResponseSerializer, 409: ErrorResponseSerializer, 503: ErrorResponseSerializer})
    def post(self, request, pk):
        order = self.get_demo_order(request, pk)
        secret = settings.PAYMENT_WEBHOOK_SECRET
        if not secret:
            raise WebhookUnavailable()
        # The mock provider runs here on the server. The amount and event ID are
        # derived from the authorized order, not from client-supplied data.
        body = json.dumps({"id": f"evt_demo_{order.pk.hex}", "type": "payment.succeeded",
                           "data": {"order_id": str(order.pk), "amount": str(order.total)}}).encode("utf-8")
        signature = make_signature(secret, int(time.time()), body)
        if not verify_signature(secret, signature, body):
            raise InvalidWebhookSignature()
        serializer = PaymentWebhookSerializer(data=json.loads(body))
        serializer.is_valid(raise_exception=True)
        return Response(process_payment_event(serializer.validated_data), headers={"Cache-Control": "no-store"})


class TimelineEntrySerializer(serializers.Serializer):
    from_status = serializers.CharField(allow_null=True)
    to_status = serializers.CharField()
    created_at = serializers.DateTimeField()


class DemoTimelineView(DemoOrderView):
    @extend_schema(tags=["Demo"], summary="Read the demo order's recorded status transitions",
                   responses={200: inline_serializer("DemoTimeline", fields={"order_id": serializers.UUIDField(),
                                                                            "history": TimelineEntrySerializer(many=True)}),
                              403: ErrorResponseSerializer, 404: ErrorResponseSerializer})
    def get(self, request, pk):
        order = self.get_demo_order(request, pk)
        history = order.status_history.order_by("created_at", "pk")
        return Response({"order_id": str(pk), "history": TimelineEntrySerializer(history, many=True).data},
                        headers={"Cache-Control": "no-store"})
