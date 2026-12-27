from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers


PAYMENT_SUCCEEDED = "payment.succeeded"


class PaymentDataSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))


class PaymentWebhookSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=255, trim_whitespace=False)
    type = serializers.ChoiceField(choices=[PAYMENT_SUCCEEDED])
    data = PaymentDataSerializer()

    def to_internal_value(self, data):
        if isinstance(data, Mapping) and "id" in data and not isinstance(data["id"], str):
            raise serializers.ValidationError({"id": "Event ID must be a string."})
        return super().to_internal_value(data)

    def validate_id(self, value):
        if not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise serializers.ValidationError("Event ID must be non-empty and contain no control characters.")
        try:
            value.encode("utf-8")
        except UnicodeError as exc:
            raise serializers.ValidationError("Event ID must be valid UTF-8.") from exc
        return value


class PaymentWebhookResponseSerializer(serializers.Serializer):
    id = serializers.CharField()
    order_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=["processed", "duplicate"])
    payment_status = serializers.ChoiceField(choices=["PAID"])
