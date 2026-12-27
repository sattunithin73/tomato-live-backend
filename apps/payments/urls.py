from django.urls import path

from .views import PaymentWebhookView

urlpatterns = [path("api/payments/webhook", PaymentWebhookView.as_view(), name="payment_webhook")]
