from django.urls import path

from .views import ActorsView

urlpatterns = [path("api/eval/actors", ActorsView.as_view(), name="eval_actors")]
