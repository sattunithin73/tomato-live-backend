from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, connections, transaction
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Customer, Restaurant, Role, User
from apps.dispatch.models import DispatchJob, DispatchOffer, JobStatus, OfferStatus
from apps.dispatch.queue import claim_due_job
from apps.dispatch.services import process_claim, retry_claim, run_dispatch_once
from apps.orders.models import Order, OrderStatus
from apps.orders.services import transition_order
from apps.riders.location_service import get_location_service
from apps.riders.models import Rider

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def world(settings):
    assert connection.vendor == "postgresql"
    settings.REDIS_LOCATION_PREFIX = f"tomato:test:dispatch:{uuid4().hex}"
    locations = get_location_service()
    assert locations.client.ping()

    class World:
        def user(self, role):
            return User.objects.create_user(username=f"{role}-{uuid4().hex}", role=role)

        def rider(self, capacity=1, distance=0, online=True):
            rider = Rider.objects.create(user=self.user(Role.RIDER), capacity=capacity)
            if online:
                locations.update_location(rider.pk, 17.385 + distance, 78.4867)
            return rider

        def order(self, ready=True):
            order = Order.objects.create(customer=self.customer, restaurant=self.restaurant, status=OrderStatus.ACCEPTED,
                                         total=100, paid_at=timezone.now(), pickup_lat=17.385, pickup_lng=78.4867,
                                         delivery_lat=17.39, delivery_lng=78.49)
            return transition_order(self.restaurant.user, order.pk, OrderStatus.READY) if ready else order

    world = World()
    world.customer = Customer.objects.create(user=world.user(Role.CUSTOMER))
    world.restaurant = Restaurant.objects.create(user=world.user(Role.RESTAURANT), name="Kitchen", lat=17.385, lng=78.4867)
    world.locations = locations
    try:
        yield world
    finally:
        locations.client.delete(*locations.keys)


def api(user=None):
    client = APIClient()
    if user:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return client


def accept(rider, offer):
    return api(rider.user).post(f"/api/riders/{rider.pk}/offers/{offer.pk}/accept")


def offers(rider):
    return api(rider.user).get(f"/api/riders/{rider.pk}/offers")


def parallel(*functions):
    barrier = Barrier(len(functions), timeout=15)

    def invoke(function):
        close_old_connections()
        try:
            connection.ensure_connection()
            barrier.wait()
            return function()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        futures = [pool.submit(invoke, fn) for fn in functions]
        return [future.result(timeout=30) for future in futures]


def force_expired(offer):
    old = timezone.now() - timedelta(seconds=31)
    DispatchOffer.objects.filter(pk=offer.pk).update(offered_at=old, expires_at=old + timedelta(seconds=30))
    DispatchJob.objects.filter(order_id=offer.order_id).update(available_at=timezone.now() - timedelta(seconds=1))


def test_ready_enqueues_and_worker_offers_nearest_online(world):
    world.rider(online=False)
    nearest = world.rider(distance=.001)
    world.rider(distance=.002)
    order = world.order()
    assert not order.offers.exists()
    call_command("dispatch_worker", once=True)
    offer = order.offers.get()
    assert offer.rider_id == nearest.pk
    assert offer.expires_at - offer.offered_at == timedelta(seconds=30)
    job = DispatchJob.objects.get(order=order)
    assert job.status == JobStatus.QUEUED and job.available_at == offer.expires_at and job.claim_token is None
    assert offers(nearest).json() == {"offers": [{"offer_id": str(offer.pk), "order_id": str(order.pk)}]}
    assert not run_dispatch_once()


def test_offer_ownership_and_duplicate_acceptance(world):
    rider, other = world.rider(), world.rider(distance=.01)
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    assert api().get(f"/api/riders/{rider.pk}/offers").status_code == 401
    assert api(other.user).get(f"/api/riders/{rider.pk}/offers").status_code == 403
    assert api(world.customer.user).get(f"/api/riders/{rider.pk}/offers").status_code == 403
    assert accept(other, offer).status_code == 404
    result = accept(rider, offer)
    assert result.status_code == 200, result.content
    assert accept(rider, offer).json() == result.json()
    order.refresh_from_db(); rider.refresh_from_db()
    assert order.assigned_rider_id == rider.pk and order.status == OrderStatus.READY
    assert rider.active_order_count == 1 and offers(rider).json() == {"offers": []}
    assert DispatchJob.objects.get(order=order).status == JobStatus.DONE


def test_late_accept_commits_expiry_and_next_candidate(world):
    first, second = world.rider(), world.rider(distance=.001)
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    force_expired(offer)
    assert offers(first).json() == {"offers": []}
    result = accept(first, offer)
    assert result.status_code == 409 and result.json()["error"]["code"] == "offer_expired"
    offer.refresh_from_db()
    assert offer.status == OfferStatus.EXPIRED and offer.responded_at is not None
    job = DispatchJob.objects.get(order=order)
    assert job.status == JobStatus.QUEUED and job.available_at <= timezone.now()
    assert run_dispatch_once()
    new_offer = order.offers.get(status=OfferStatus.PENDING)
    assert new_offer.rider_id == second.pk
    assert accept(first, offer).status_code == 409
    assert accept(second, new_offer).status_code == 200


def test_expiration_worker_rotates_before_repeating(world):
    riders = [world.rider(distance=i * .001) for i in range(3)]
    order = world.order()
    for expected in [*riders, riders[0]]:
        assert run_dispatch_once()
        offer = order.offers.get(status=OfferStatus.PENDING)
        assert offer.rider_id == expected.pk
        force_expired(offer)
    assert order.offers.filter(status=OfferStatus.EXPIRED).count() == 3


def test_pending_reservation_and_delivery_release(world):
    rider = world.rider()
    first, second = world.order(), world.order()
    assert run_dispatch_once() and run_dispatch_once()
    assert first.offers.count() == 1 and not second.offers.exists()
    assert DispatchJob.objects.get(order=second).last_error == "no_eligible_rider"
    assert accept(rider, first.offers.get()).status_code == 200
    transition_order(rider.user, first.pk, OrderStatus.PICKED_UP)
    transition_order(rider.user, first.pk, OrderStatus.DELIVERED)
    rider.refresh_from_db()
    assert rider.active_order_count == 0
    DispatchJob.objects.filter(order=second).update(available_at=timezone.now())
    run_dispatch_once()
    assert second.offers.get().rider_id == rider.pk


def test_multiple_workers_and_capacity_race(world):
    rider = world.rider(capacity=2)
    orders = [world.order() for _ in range(6)]
    assert all(parallel(*([run_dispatch_once] * len(orders))))
    pending = list(DispatchOffer.objects.filter(status=OfferStatus.PENDING))
    # SKIP LOCKED may defer competing candidates; retry due work once locks clear.
    DispatchJob.objects.filter(status=JobStatus.QUEUED, last_error="no_eligible_rider").update(available_at=timezone.now())
    while run_dispatch_once():
        pass
    pending = list(DispatchOffer.objects.filter(status=OfferStatus.PENDING))
    assert len(pending) == 2 and len({offer.order_id for offer in pending}) == 2
    results = parallel(*(lambda offer=offer: accept(rider, offer) for offer in pending))
    assert [result.status_code for result in results] == [200, 200]
    rider.refresh_from_db()
    assert rider.active_order_count == 2
    assert Order.objects.filter(assigned_rider=rider).count() == 2


def test_simultaneous_same_offer_acceptance(world):
    rider = world.rider()
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    first, second = parallel(lambda: accept(rider, offer), lambda: accept(rider, offer))
    assert first.status_code == second.status_code == 200 and first.json() == second.json()
    rider.refresh_from_db()
    assert rider.active_order_count == 1
    assert order.offers.filter(status=OfferStatus.ACCEPTED).count() == 1


def test_competing_accepts_recheck_capacity_even_for_inconsistent_reservations(world):
    rider = world.rider()
    orders = [world.order(), world.order()]
    # Inject inconsistent pending reservations to prove defensive accept checks.
    pending = [DispatchOffer.objects.create(order=order, rider=rider, expires_at=timezone.now() + timedelta(seconds=30)) for order in orders]
    results = parallel(*(lambda offer=offer: accept(rider, offer) for offer in pending))
    assert sorted(result.status_code for result in results) == [200, 409]
    rider.refresh_from_db()
    assert rider.active_order_count == 1 and Order.objects.filter(assigned_rider=rider).count() == 1


def test_cancel_race_releases_assignment_or_reservation(world):
    rider = world.rider()
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    def cancel():
        return api(world.restaurant.user).post(f"/api/orders/{order.pk}/status", {"status": "CANCELLED"}, format="json")
    accepted, cancelled = parallel(lambda: accept(rider, offer), cancel)
    assert accepted.status_code in (200, 409) and cancelled.status_code == 200
    order.refresh_from_db(); rider.refresh_from_db(); offer.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED and rider.active_order_count == 0
    assert offer.status == OfferStatus.CANCELLED and DispatchJob.objects.get(order=order).status == JobStatus.DONE
    assert accept(rider, offer).status_code == 409


def test_worker_cancel_race(world):
    rider = world.rider()
    order = world.order()
    parallel(run_dispatch_once, lambda: transition_order(world.restaurant.user, order.pk, OrderStatus.CANCELLED))
    order.refresh_from_db(); rider.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED and rider.active_order_count == 0
    assert not order.offers.filter(status=OfferStatus.PENDING).exists()
    assert DispatchJob.objects.get(order=order).status == JobStatus.DONE


def test_claim_skip_locked_and_restart_fencing(world):
    rider = world.rider()
    order = world.order()
    claims = parallel(claim_due_job, claim_due_job)
    old = next(claim for claim in claims if claim is not None)
    assert sum(claim is not None for claim in claims) == 1
    assert claim_due_job() is None
    DispatchJob.objects.filter(pk=old.job_id).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    new = claim_due_job()
    assert new.token != old.token
    process_claim(old); retry_claim(old, "stale")
    assert not order.offers.exists()
    assert DispatchJob.objects.get(pk=old.job_id).claim_token == new.token
    process_claim(new)
    retry_claim(old, "stale")
    offer = order.offers.get()
    assert offer.rider_id == rider.pk and DispatchJob.objects.get(pk=old.job_id).available_at == offer.expires_at


def test_duplicate_job_and_pending_offer_constraints(world):
    rider, other = world.rider(), world.rider()
    order = world.order()
    with pytest.raises(IntegrityError), transaction.atomic():
        DispatchJob.objects.create(order=order)
    run_dispatch_once()
    with pytest.raises(IntegrityError), transaction.atomic():
        DispatchOffer.objects.create(order=order, rider=other, expires_at=timezone.now() + timedelta(seconds=30))
    assert order.offers.count() == 1


def test_offline_acceptance_requeues_and_no_rider_retry(world):
    rider = world.rider()
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    world.locations.client.zadd(world.locations.last_seen_key, {str(rider.pk): 0})
    result = accept(rider, offer)
    assert result.status_code == 409
    offer.refresh_from_db()
    assert offer.status == OfferStatus.DECLINED
    run_dispatch_once()
    job = DispatchJob.objects.get(order=order)
    assert job.status == JobStatus.QUEUED and job.available_at > timezone.now() and job.last_error == "no_eligible_rider"


def test_notification_runs_only_after_commit(world, monkeypatch):
    from apps.tracking import events
    rider = world.rider()
    order = world.order()
    run_dispatch_once()
    offer = order.offers.get()
    published = []
    monkeypatch.setattr(events, "publish_order_event", published.append)
    with transaction.atomic():
        assert accept(rider, offer).status_code == 200
        assert published == []
        transaction.set_rollback(True)
    assert published == []
    assert accept(rider, offer).status_code == 200
    assert published == [{"type": "order.assigned", "order_id": str(order.pk), "status": "READY", "rider_id": str(rider.pk)}]
