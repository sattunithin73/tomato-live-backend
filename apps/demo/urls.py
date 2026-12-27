from django.urls import path

from .views import DemoPaymentView, DemoTimelineView, dashboard

urlpatterns = [
    path("", dashboard, name="dashboard"),
    path("api/demo/orders/<uuid:pk>/pay", DemoPaymentView.as_view(), name="demo_payment"),
    path("api/demo/orders/<uuid:pk>/timeline", DemoTimelineView.as_view(), name="demo_timeline"),
]
