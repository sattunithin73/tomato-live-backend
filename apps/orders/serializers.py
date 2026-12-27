import json
import math
from collections.abc import Mapping
from decimal import Decimal

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import Order, OrderStatus


def normalize_json(value):
    """Normalize JSON numbers and object keys without changing array order."""
    if isinstance(value, dict):
        return {key: normalize_json(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [normalize_json(item) for item in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Numbers must be finite.")
        if value.is_integer():
            return int(value)
    return value


def alias_value(data, canonical, aliases):
    values = [data[key] for key in (canonical, *aliases) if key in data]
    if values and any(value != values[0] for value in values[1:]):
        raise serializers.ValidationError({canonical: "Conflicting field aliases."})
    if values:
        data[canonical] = values[0]


class OrderCoordinatesSerializer(serializers.Serializer):
    lat = serializers.FloatField(min_value=-90, max_value=90)
    lng = serializers.FloatField(min_value=-180, max_value=180)

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            data = dict(data)
            alias_value(data, "lat", ("latitude",))
            alias_value(data, "lng", ("longitude", "lon"))
        return super().to_internal_value(data)

    def validate(self, attrs):
        if not all(math.isfinite(value) for value in attrs.values()):
            raise serializers.ValidationError("Coordinates must be finite.")
        return {key: 0.0 if value == 0 else value for key, value in attrs.items()}


class OrderCreateSerializer(serializers.Serializer):
    restaurant_id = serializers.UUIDField()
    items = serializers.ListField(child=serializers.JSONField(), max_length=100, required=False, default=list,
                                  help_text="Optional item metadata: objects or non-empty item names; no menu catalog is required.")
    total = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    delivery = OrderCoordinatesSerializer()

    def to_internal_value(self, data):
        if not isinstance(data, Mapping):
            return super().to_internal_value(data)
        data = dict(data)
        alias_value(data, "restaurant_id", ("restaurant",))
        alias_value(data, "total", ("total_amount", "amount"))
        alias_value(data, "delivery", ("delivery_location", "dropoff", "dropoff_location"))
        flat = {}
        for field, names in (("lat", ("delivery_lat", "dropoff_lat", "customer_lat")), ("lng", ("delivery_lng", "dropoff_lng", "customer_lng"))):
            alias_value(data, names[0], names[1:])
            if names[0] in data:
                flat[field] = data[names[0]]
        if flat:
            if "delivery" in data:
                nested = data["delivery"]
                if not isinstance(nested, Mapping):
                    raise serializers.ValidationError({"delivery": "Expected an object."})
                nested = dict(nested)
                alias_value(nested, "lat", ("latitude",))
                alias_value(nested, "lng", ("longitude", "lon"))
                for key, value in flat.items():
                    if key in nested and nested[key] != value:
                        raise serializers.ValidationError({"delivery": "Conflicting delivery coordinates."})
                    nested[key] = value
                data["delivery"] = nested
            else:
                data["delivery"] = flat
        return super().to_internal_value(data)

    def validate_items(self, items):
        if any(not (isinstance(item, dict) and item or isinstance(item, str) and item.strip()) for item in items):
            raise serializers.ValidationError("Each item must be a non-empty object or item name.")
        try:
            normalized = normalize_json(items)
            encoded = json.dumps(normalized, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError) as exc:
            raise serializers.ValidationError("Items must contain valid JSON values.") from exc
        if len(encoded.encode("utf-8")) > 65536:
            raise serializers.ValidationError("Item metadata must be at most 64 KiB.")
        return normalized


class OrderStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.values)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255, default="")

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            data = dict(data)
            alias_value(data, "status", ("new_status",))
            if isinstance(data.get("status"), str):
                data["status"] = data["status"].strip().upper()
        return super().to_internal_value(data)


class OrderResponseSerializer(serializers.ModelSerializer):
    customer_id = serializers.UUIDField(read_only=True)
    restaurant_id = serializers.UUIDField(read_only=True)
    assigned_rider_id = serializers.UUIDField(read_only=True, allow_null=True)
    pickup = serializers.SerializerMethodField()
    delivery = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ("id", "status", "total", "customer_id", "restaurant_id", "assigned_rider_id", "items",
                  "pickup", "delivery", "payment_status", "paid_at", "created_at", "updated_at")
        read_only_fields = fields

    @extend_schema_field(OrderCoordinatesSerializer)
    def get_pickup(self, obj):
        return {"lat": obj.pickup_lat, "lng": obj.pickup_lng}

    @extend_schema_field(OrderCoordinatesSerializer)
    def get_delivery(self, obj):
        return {"lat": obj.delivery_lat, "lng": obj.delivery_lng}

    @extend_schema_field(serializers.ChoiceField(choices=["UNPAID", "PAID"]))
    def get_payment_status(self, obj):
        return "PAID" if obj.paid_at is not None else "UNPAID"
