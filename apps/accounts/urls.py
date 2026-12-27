from django.urls import path

from .views import AccountView, LoginView, MeView, RefreshView

urlpatterns = [
    path("api/auth/token", LoginView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh", RefreshView.as_view(), name="token_refresh"),
    path("api/auth/me", MeView.as_view(), name="account_me"),
    path("api/accounts/<uuid:pk>", AccountView.as_view(), name="account_detail"),
]
