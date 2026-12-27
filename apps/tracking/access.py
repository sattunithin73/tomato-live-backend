"""Short database operations on shared executor threads, never held for a stream."""
from dataclasses import dataclass
from functools import wraps
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import close_old_connections, connections
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed, NotFound, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.accounts.models import Role, User
from apps.orders.models import Order


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    expires_at: int


def database_read(function):
    @wraps(function)
    def read(*args, **kwargs):
        close_old_connections()
        try:
            return function(*args, **kwargs)
        finally:
            connections.close_all()
    return sync_to_async(read, thread_sensitive=False)


def authorized_order(principal, order_id):
    if timezone.now().timestamp() >= principal.expires_at:
        raise AuthenticationFailed("Access token expired.")
    user = User.objects.filter(pk=principal.user_id, is_active=True).values("role").first()
    if user is None:
        raise AuthenticationFailed("Account is inactive.")
    if user["role"] not in (Role.CUSTOMER, Role.ADMIN):
        raise PermissionDenied("Only order owners and admins can track orders.")
    order = Order.objects.select_related("customer").filter(pk=order_id).first()
    if order is None:
        raise NotFound("Order does not exist.")
    if user["role"] == Role.CUSTOMER and order.customer.user_id != principal.user_id:
        raise PermissionDenied("You do not own this order.")
    return order


@database_read
def authenticate_tracking(request, order_id):
    credentials = JWTAuthentication().authenticate(request)
    if credentials is None:
        raise AuthenticationFailed("Bearer access token required.")
    user, token = credentials
    principal = Principal(user.pk, token["exp"])
    authorized_order(principal, order_id)
    return principal


read_order = database_read(authorized_order)
