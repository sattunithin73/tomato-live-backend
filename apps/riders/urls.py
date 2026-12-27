from django.urls import path

from .views import RiderLocationView
from apps.dispatch.views import AcceptOfferView, OffersView

urlpatterns = [
    path("api/riders/<uuid:pk>/location", RiderLocationView.as_view(), name="rider_location"),
    path("api/riders/<uuid:pk>/offers", OffersView.as_view(), name="rider_offers"),
    path("api/riders/<uuid:pk>/offers/<uuid:offer_id>/accept", AcceptOfferView.as_view(), name="accept_offer"),
]
