import math

from rest_framework import serializers

from .location_service import GEO_LATITUDE_LIMIT


class RiderLocationSerializer(serializers.Serializer):
    lat = serializers.FloatField(min_value=-GEO_LATITUDE_LIMIT, max_value=GEO_LATITUDE_LIMIT)
    lng = serializers.FloatField(min_value=-180, max_value=180)

    def validate(self, attrs):
        if not all(math.isfinite(value) for value in attrs.values()):
            raise serializers.ValidationError("Coordinates must be finite.")
        return attrs


class RiderLocationResponseSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["rider.location"])
    rider_id = serializers.UUIDField()
    lat = serializers.FloatField()
    lng = serializers.FloatField()
    last_seen_ms = serializers.IntegerField(help_text="Redis server-generated Unix timestamp in milliseconds.")
    online = serializers.BooleanField()
