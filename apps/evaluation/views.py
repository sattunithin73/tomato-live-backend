from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.errors import ErrorResponseSerializer
from .serializers import ActorCreationResponseSerializer, ActorCreationSerializer
from .services import create_actors


class ActorsView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(tags=["Evaluation"], summary="Create test actors (evaluation deployments only)", request=ActorCreationSerializer, responses={201: ActorCreationResponseSerializer, 400: ErrorResponseSerializer, 404: ErrorResponseSerializer}, auth=[])
    def post(self, request):
        if not settings.ENABLE_EVAL_ACTORS:
            raise NotFound()
        serializer = ActorCreationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(create_actors(**serializer.validated_data), status=status.HTTP_201_CREATED, headers={"Cache-Control": "no-store"})
