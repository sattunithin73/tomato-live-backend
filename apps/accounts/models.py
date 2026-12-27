import uuid

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models import Q


class Role(models.TextChoices):
    CUSTOMER = "CUSTOMER", "Customer"
    RESTAURANT = "RESTAURANT", "Restaurant"
    RIDER = "RIDER", "Rider"
    ADMIN = "ADMIN", "Admin"


class AccountManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", Role.ADMIN)
        if extra_fields["role"] != Role.ADMIN:
            raise ValueError("A superuser must have the ADMIN role.")
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.CUSTOMER, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = AccountManager()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(role__in=Role.values), name="user_valid_role"),
            models.CheckConstraint(
                condition=Q(is_superuser=False) | Q(role=Role.ADMIN, is_staff=True),
                name="user_superuser_is_admin",
            ),
        ]


class Customer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name="customer")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class Restaurant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name="restaurant")
    name = models.CharField(max_length=150)
    lat = models.FloatField()
    lng = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(lat__gte=-90, lat__lte=90), name="restaurant_valid_lat"),
            models.CheckConstraint(condition=Q(lng__gte=-180, lng__lte=180), name="restaurant_valid_lng"),
        ]
