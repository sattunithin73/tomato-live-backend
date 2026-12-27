import pytest

from apps.dispatch.batching import compatible_routes
from apps.dispatch.models import DispatchJob, DispatchOffer, JobStatus, OfferStatus
from apps.dispatch.services import run_dispatch_once
from apps.orders.models import OrderStatus
from apps.orders.services import transition_order
from test_dispatch import accept, parallel, world  # Shared real DB/Redis fixture.


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def batching(settings):
    settings.ENABLE_ROUTE_BATCHING = True
    settings.BATCH_PICKUP_GAP_KM = 1.0
    settings.BATCH_DELIVERY_GAP_KM = 1.5
    settings.BATCH_MAX_DETOUR_KM = 2.0
    settings.BATCH_EXTRA_PICKUP_KM = .5


def varied_order(world, *, delivery_lat):
    order = world.order(ready=False)
    order.delivery_lat = delivery_lat
    order.save(update_fields=["delivery_lat"])
    return transition_order(world.restaurant.user, order.pk, OrderStatus.READY)


def test_route_geometry_rejects_distant_pickups_and_destinations():
    route = ((17.385, 78.4867), (17.396, 78.49))
    assert compatible_routes(route, ((17.386, 78.487), (17.397, 78.491)))
    assert not compatible_routes(route, ((17.42, 78.487), (17.397, 78.491)))
    assert not compatible_routes(route, ((17.386, 78.487), (17.43, 78.491)))


def test_compatible_loaded_rider_preferred_over_nearby_idle(world):
    loaded = world.rider(capacity=2, distance=.002)
    first = world.order()
    assert run_dispatch_once()
    assert accept(loaded, first.offers.get()).status_code == 200
    idle = world.rider(capacity=2, distance=.001)
    second = world.order()
    assert run_dispatch_once()
    offer = second.offers.get()
    assert offer.rider_id == loaded.pk != idle.pk
    assert accept(loaded, offer).status_code == 200
    loaded.refresh_from_db()
    assert loaded.active_order_count == 2
    transition_order(loaded.user, first.pk, OrderStatus.PICKED_UP)
    transition_order(loaded.user, first.pk, OrderStatus.DELIVERED)
    loaded.refresh_from_db()
    assert loaded.active_order_count == 1


def test_incompatible_order_goes_to_idle_rider(world):
    loaded = world.rider(capacity=2)
    first = world.order()
    run_dispatch_once()
    assert accept(loaded, first.offers.get()).status_code == 200
    idle = world.rider(capacity=2, distance=.002)
    incompatible = varied_order(world, delivery_lat=17.44)
    run_dispatch_once()
    assert incompatible.offers.get().rider_id == idle.pk


def test_distance_budget_preserves_nearest_choice(world):
    loaded = world.rider(capacity=2, distance=.01)
    first = world.order()
    run_dispatch_once()
    assert accept(loaded, first.offers.get()).status_code == 200
    idle = world.rider(capacity=2, distance=.001)
    compatible = world.order()
    run_dispatch_once()
    assert compatible.offers.get().rider_id == idle.pk


def test_parallel_incompatible_reservations_cannot_batch(world):
    rider = world.rider(capacity=2)
    first = world.order()
    second = varied_order(world, delivery_lat=17.44)
    parallel(run_dispatch_once, run_dispatch_once)
    pending = DispatchOffer.objects.filter(rider=rider, status=OfferStatus.PENDING)
    assert pending.count() == 1
    offered = pending.get()
    other = second if offered.order_id == first.pk else first
    assert not other.offers.exists()
    assert accept(rider, offered).status_code == 200
    rider.refresh_from_db()
    assert rider.active_order_count == 1


def test_accept_rechecks_route_under_rider_lock(world, settings):
    settings.ENABLE_ROUTE_BATCHING = False
    rider = world.rider(capacity=2)
    first = world.order()
    run_dispatch_once()
    assert accept(rider, first.offers.get()).status_code == 200
    other = varied_order(world, delivery_lat=17.44)
    run_dispatch_once()
    offer = other.offers.get()
    # Enabling the feature between offer creation and acceptance exercises the
    # locked recheck independently of advisory candidate ranking.
    settings.ENABLE_ROUTE_BATCHING = True
    response = accept(rider, offer)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "route_incompatible"
    offer.refresh_from_db(); rider.refresh_from_db()
    assert offer.status == OfferStatus.DECLINED and rider.active_order_count == 1
    assert DispatchJob.objects.get(order=other).status == JobStatus.QUEUED
