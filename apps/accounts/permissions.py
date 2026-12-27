from rest_framework.permissions import BasePermission

from .models import Role, User


class HasRole(BasePermission):
    """Views explicitly declare allowed_roles; no role is implicitly trusted."""

    def has_permission(self, request, view):
        return bool(request.user.is_authenticated and request.user.role in getattr(view, "allowed_roles", ()))


class IsActorOwnerOrAdmin(BasePermission):
    """Works with a User or an actor profile that has a user foreign key."""

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not user.is_authenticated:
            return False
        if user.role == Role.ADMIN:
            return True
        owner_id = obj.pk if isinstance(obj, User) else getattr(obj, "user_id", None)
        return owner_id == user.pk


class IsOrderParticipantOrAdmin(BasePermission):
    """Object-level read access; mutations must additionally check role/state."""

    def has_object_permission(self, request, view, order):
        return is_order_participant(request.user, order)


def is_order_participant(user, order):
    if not user.is_authenticated:
        return False
    if user.role == Role.ADMIN:
        return True
    if user.role == Role.CUSTOMER:
        return order.customer.user_id == user.pk
    if user.role == Role.RESTAURANT:
        return order.restaurant.user_id == user.pk
    if user.role == Role.RIDER:
        return order.assigned_rider_id is not None and order.assigned_rider.user_id == user.pk
    return False
