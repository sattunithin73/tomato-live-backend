from django.urls import path

from .views import AdminDelaysView, AskSupportView

urlpatterns = [
    path("api/support/ask", AskSupportView.as_view(), name="support_ask"),
    path("api/support/delays", AdminDelaysView.as_view(), name="support_delays"),
]
