from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.errors import ErrorResponseSerializer
from .exceptions import InvalidWebhookSignature, WebhookUnavailable
from .serializers import PaymentWebhookResponseSerializer, PaymentWebhookSerializer
from .services import process_payment_event
from .signatures import verify_signature


class PaymentWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    @extend_schema(tags=["Payments"], summary="Receive a signed mock payment event", auth=[],
                   description="HMAC-SHA256 over timestamp, a literal dot and the exact raw request body. Timestamps must be within five minutes. Valid identical retries are acknowledged without changing payment again.",
                   parameters=[OpenApiParameter(name="X-Signature", type=OpenApiTypes.STR, location=OpenApiParameter.HEADER, required=True, description="t=<unix seconds>,v1=<64-character hex HMAC-SHA256>")],
                   request=PaymentWebhookSerializer,
                   responses={200: PaymentWebhookResponseSerializer, 400: ErrorResponseSerializer, 401: ErrorResponseSerializer,
                              404: ErrorResponseSerializer, 409: ErrorResponseSerializer, 415: ErrorResponseSerializer, 503: ErrorResponseSerializer})
    def post(self, request):
        if not settings.PAYMENT_WEBHOOK_SECRET:
            raise WebhookUnavailable()
        # Read the raw body before DRF parses it; reserializing request.data
        # would change bytes such as whitespace, key order or numeric spelling.
        raw_body = request.body
        if not verify_signature(settings.PAYMENT_WEBHOOK_SECRET, request.headers.get("X-Signature"), raw_body):
            raise InvalidWebhookSignature()
        serializer = PaymentWebhookSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(process_payment_event(serializer.validated_data))
