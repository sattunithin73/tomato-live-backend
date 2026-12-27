from django.urls import path

from .views import OrderCreateView, OrderDetailView, OrderStatusView
from apps.tracking.views import order_tracking

urlpatterns = [
    path("api/orders", OrderCreateView.as_view(), name="order_create"),
    path("api/orders/<uuid:pk>", OrderDetailView.as_view(), name="order_detail"),
    path("api/orders/<uuid:pk>/status", OrderStatusView.as_view(), name="order_status"),
    path("api/orders/<uuid:pk>/track", order_tracking, name="order_tracking"),
]
