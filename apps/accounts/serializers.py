from rest_framework import serializers

from .models import Role, User


class AccountSerializer(serializers.ModelSerializer):
    actor_id = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "username", "role", "actor_id")
        read_only_fields = fields

    def get_actor_id(self, obj) -> str | None:
        related_name = {Role.CUSTOMER: "customer", Role.RESTAURANT: "restaurant", Role.RIDER: "rider"}.get(obj.role)
        profile = getattr(obj, related_name, None) if related_name else None
        return str(profile.pk) if profile else None
