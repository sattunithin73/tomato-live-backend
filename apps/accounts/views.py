from drf_spectacular.utils import extend_schema
from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.common.errors import ErrorResponseSerializer
from .models import Role, User
from .permissions import HasRole, IsActorOwnerOrAdmin
from .serializers import AccountSerializer


@extend_schema(tags=["Authentication"], summary="Obtain JWT access and refresh tokens")
class LoginView(TokenObtainPairView):
    pass


@extend_schema(tags=["Authentication"], summary="Refresh JWT access token")
class RefreshView(TokenRefreshView):
    pass


class AccountView(RetrieveAPIView):
    serializer_class = AccountSerializer
    queryset = User.objects.select_related("customer", "restaurant", "rider")
    permission_classes = [IsAuthenticated, HasRole, IsActorOwnerOrAdmin]
    allowed_roles = Role.values

    @extend_schema(tags=["Authentication"], summary="Read own account (or any account as admin)", responses={200: AccountSerializer, 401: ErrorResponseSerializer, 403: ErrorResponseSerializer, 404: ErrorResponseSerializer})
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class MeView(AccountView):
    def get_object(self):
        return self.request.user

    @extend_schema(tags=["Authentication"], summary="Read authenticated account", responses={200: AccountSerializer, 401: ErrorResponseSerializer})
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)
