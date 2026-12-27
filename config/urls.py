from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.common.views import HealthView, ReadinessView

urlpatterns = [
    path("", include("apps.demo.urls")),
    path("health", HealthView.as_view(), name="health"),
    path("ready", ReadinessView.as_view(), name="readiness"),
    path("schema", SpectacularAPIView.as_view(), name="schema"),
    path("docs", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("", include("apps.accounts.urls")),
    path("", include("apps.evaluation.urls")),
    path("", include("apps.orders.urls")),
    path("", include("apps.payments.urls")),
    path("", include("apps.riders.urls")),
    path("", include("apps.support.urls")),
    path("admin/", admin.site.urls),
]
