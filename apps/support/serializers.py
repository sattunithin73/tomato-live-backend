from rest_framework import serializers

from apps.orders.models import OrderStatus
from .delays import DelayReason


class QuestionField(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class SupportQuestionSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    question = QuestionField(min_length=1, max_length=1000, trim_whitespace=True)


class SupportAnswerSerializer(serializers.Serializer):
    answer = serializers.CharField()
    order_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=OrderStatus.values)
    delay_reason = serializers.ChoiceField(choices=DelayReason.values)
    mode = serializers.ChoiceField(choices=["openai", "groq", "fallback"])
    ai_tools = serializers.ListField(child=serializers.CharField())
    eta_seconds = serializers.IntegerField(allow_null=True)
    payment_status = serializers.ChoiceField(choices=["PAID", "UNPAID"])
    observed_at = serializers.DateTimeField()


class DelayQuerySerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=False)
    limit = serializers.IntegerField(min_value=1, max_value=50, default=20)
    offset = serializers.IntegerField(min_value=0, max_value=10000, default=0)


class DelayClassificationSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=OrderStatus.values)
    delay_reason = serializers.ChoiceField(choices=DelayReason.values)
    detail = serializers.CharField()
    eta_seconds = serializers.IntegerField(allow_null=True)
    observed_at = serializers.DateTimeField()


class DelayListSerializer(serializers.Serializer):
    results = DelayClassificationSerializer(many=True)
    next_offset = serializers.IntegerField(allow_null=True)
