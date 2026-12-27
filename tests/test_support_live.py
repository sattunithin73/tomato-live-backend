"""Real provider function calling with synthetic order data, when configured."""
import os
from uuid import uuid4

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.orders.models import Order


@pytest.mark.django_db
@pytest.mark.parametrize("provider", ["openai", "groq"])
def test_real_provider_function_call_smoke(settings, provider):
    settings.SUPPORT_AI_PROVIDER = provider
    if provider == "groq" and os.getenv("RUN_GROQ_SMOKE") != "1":
        pytest.skip("Set RUN_GROQ_SMOKE=1 to opt into real Groq requests")
    if not getattr(settings, f"{provider.upper()}_API_KEY").strip():
        pytest.skip(f"{provider.upper()}_API_KEY is not configured; no real provider call made")
    customer = Customer.objects.create(user=User.objects.create_user(username=f"smoke-c-{uuid4().hex}", role=Role.CUSTOMER))
    restaurant = Restaurant.objects.create(user=User.objects.create_user(username=f"smoke-r-{uuid4().hex}", role=Role.RESTAURANT),
                                           name="Synthetic restaurant", lat=17.38, lng=78.48)
    order = Order.objects.create(customer=customer, restaurant=restaurant, total=100, pickup_lat=17.38, pickup_lng=78.48,
                                 delivery_lat=17.39, delivery_lng=78.49)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(customer.user)}")
    result = api.post("/api/support/ask", {"order_id": str(order.pk), "question": "Where is my order?"}, format="json")
    assert result.status_code == 200
    data = result.json()
    assert data["mode"] == provider, "Real provider call did not complete; fallback is not a successful AI smoke test"
    assert data["ai_tools"] and data["status"] == "PLACED" and data["delay_reason"] == "PAYMENT_PENDING"
