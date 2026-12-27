import math

from rest_framework import serializers


class CoordinatesSerializer(serializers.Serializer):
    lat = serializers.FloatField(min_value=-90, max_value=90)
    lng = serializers.FloatField(min_value=-180, max_value=180)

    def validate(self, attrs):
        if not all(math.isfinite(value) for value in attrs.values()):
            raise serializers.ValidationError("Coordinates must be finite.")
        return attrs


class ActorCreationSerializer(serializers.Serializer):
    riders = serializers.IntegerField(min_value=0, max_value=1000)
    restaurants = serializers.IntegerField(min_value=0, max_value=1000)
    customers = serializers.IntegerField(min_value=0, max_value=1000)
    near = CoordinatesSerializer()
    rider_capacity = serializers.IntegerField(min_value=1, max_value=100)

    def validate(self, attrs):
        if sum(attrs[key] for key in ("riders", "restaurants", "customers")) > 1000:
            raise serializers.ValidationError("At most 1000 actors may be created per request.")
        return attrs


class ActorSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    token = serializers.CharField()


class RiderActorSerializer(ActorSerializer):
    capacity = serializers.IntegerField()


class ActorCreationResponseSerializer(serializers.Serializer):
    riders = RiderActorSerializer(many=True)
    restaurants = ActorSerializer(many=True)
    customers = ActorSerializer(many=True)
