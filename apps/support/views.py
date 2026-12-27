from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Role
from apps.accounts.permissions import HasRole
from apps.common.errors import ErrorResponseSerializer
from apps.orders.models import Order, OrderStatus
from .ai import ask_order
from .serializers import DelayListSerializer, DelayQuerySerializer, SupportAnswerSerializer, SupportQuestionSerializer
from .tools import OrderTools


ERRORS = {400: ErrorResponseSerializer, 401: ErrorResponseSerializer, 403: ErrorResponseSerializer, 404: ErrorResponseSerializer}


class AskSupportView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.CUSTOMER]

    @extend_schema(tags=["Support"], summary="Ask about your order using grounded AI support",
                   description="Read-only authorized tools; answers use verified order facts. Mode openai, groq or deterministic fallback.",
                   request=SupportQuestionSerializer, responses={200: SupportAnswerSerializer, **ERRORS})
    def post(self, request):
        serializer = SupportQuestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        tools = OrderTools.for_order(request.user, data["order_id"])
        return Response(ask_order(tools, data["question"]))


class AdminDelaysView(APIView):
    permission_classes = [IsAuthenticated, HasRole]
    allowed_roles = [Role.ADMIN]

    @extend_schema(tags=["Support"], summary="List deterministic delay classifications for operations",
                   description="Admin-only. Active orders by default; order_id retrieves a specific order including terminal states. No AI calls.",
                   parameters=[DelayQuerySerializer], responses={200: DelayListSerializer, **ERRORS})
    def get(self, request):
        query = DelayQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        orders = Order.objects.select_related("customer").order_by("-created_at", "-pk")
        if "order_id" in data:
            order = orders.filter(pk=data["order_id"]).first()
            if order is None:
                raise NotFound("Order does not exist.")
            page, next_offset = [order], None
        else:
            limit, offset = data["limit"], data["offset"]
            rows = list(orders.exclude(status__in=[OrderStatus.CANCELLED, OrderStatus.DELIVERED])[offset:offset + limit + 1])
            page, next_offset = rows[:limit], offset + limit if len(rows) > limit and offset + limit <= 10000 else None
        results = []
        for order in page:
            tools = OrderTools(request.user, order)
            results.append({"order_id": str(order.pk), "status": order.status, **tools.invoke("classify_delay_reason", {}),
                            "eta_seconds": tools.invoke("get_order_eta", {})["eta_seconds"], "observed_at": tools.now.isoformat()})
        return Response({"results": results, "next_offset": next_offset})
