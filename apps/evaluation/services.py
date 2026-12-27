import random
import uuid

from django.db import transaction
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.riders.models import Rider


def new_eval_user(role):
    user = User(username=f"eval-{role.lower()}-{uuid.uuid4().hex}", role=role)
    user.set_unusable_password()
    return user


def nearby_coordinates(near):
    """Small offsets (roughly within 1 km), normalized at world boundaries."""
    lat = max(-90, min(90, near["lat"] + random.uniform(-0.005, 0.005)))
    lng = (near["lng"] + random.uniform(-0.005, 0.005) + 180) % 360 - 180
    return lat, lng


@transaction.atomic
def create_actors(*, riders, restaurants, customers, near, rider_capacity):
    rider_users = [new_eval_user(Role.RIDER) for _ in range(riders)]
    restaurant_users = [new_eval_user(Role.RESTAURANT) for _ in range(restaurants)]
    customer_users = [new_eval_user(Role.CUSTOMER) for _ in range(customers)]
    User.objects.bulk_create(rider_users + restaurant_users + customer_users)
    rider_profiles = [Rider(user=user, capacity=rider_capacity) for user in rider_users]
    restaurant_profiles = []
    for user in restaurant_users:
        lat, lng = nearby_coordinates(near)
        restaurant_profiles.append(Restaurant(user=user, name=f"Eval Restaurant {user.pk.hex[:12]}", lat=lat, lng=lng))
    customer_profiles = [Customer(user=user) for user in customer_users]
    Rider.objects.bulk_create(rider_profiles)
    Restaurant.objects.bulk_create(restaurant_profiles)
    Customer.objects.bulk_create(customer_profiles)

    def actor(profile):
        return {"id": str(profile.pk), "token": str(AccessToken.for_user(profile.user))}

    return {
        "riders": [{**actor(profile), "capacity": profile.capacity} for profile in rider_profiles],
        "restaurants": [actor(profile) for profile in restaurant_profiles],
        "customers": [actor(profile) for profile in customer_profiles],
    }
