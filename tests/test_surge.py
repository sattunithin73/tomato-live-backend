from datetime import timedelta

import pytest
from django.utils import timezone
from django.db import connection

from apps.dispatch.models import DispatchJob, JobStatus
from apps.dispatch.queue import claim_due_job
from apps.dispatch.services import process_claim
from apps.dispatch.surge import pressure_score, prioritize_due_jobs
from apps.orders.models import OrderStatus
from apps.orders.services import transition_order
from apps.riders.location_service import LocationUnavailable
from test_dispatch import force_expired, parallel, world


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def surge(settings):
    settings.ENABLE_SURGE_PRIORITY = True
    settings.SURGE_LOOKAHEAD_JOBS = 16
    settings.SURGE_MAX_CELLS = 4
    settings.SURGE_CELL_DEGREES = .01
    settings.SURGE_RADIUS_KM = 1
    settings.SURGE_RIDER_LIMIT = 100
    settings.SURGE_STARVATION_SECONDS = 120


def distant_order(world):
    order = world.order(ready=False)
    order.pickup_lat = 17.42
    order.delivery_lat = 17.425
    order.save(update_fields=["pickup_lat", "delivery_lat"])
    return transition_order(world.restaurant.user, order.pk, OrderStatus.READY)


def demand(world):
    world.rider(capacity=2)
    world.rider(capacity=1, distance=.035)
    low = world.order()
    high = [distant_order(world), distant_order(world)]
    return low, high


def test_pressure_formula_and_priority(world):
    assert pressure_score(2, 1) > pressure_score(1, 2)
    assert pressure_score(5, 0) == 0
    low, high = demand(world)
    ranked = prioritize_due_jobs(timezone.now())
    assert ranked[0] == high[0].dispatch_job.pk
    claim = claim_due_job()
    assert claim.order_id == high[0].pk != low.pk
    process_claim(claim)
    assert high[0].offers.count() == 1
    assert high[0].offers.get().rider.capacity == 1  # Still actual nearest rider.


def test_aging_prevents_starvation(world, settings):
    low, high = demand(world)
    DispatchJob.objects.filter(order=low).update(created_at=timezone.now() - timedelta(seconds=settings.SURGE_STARVATION_SECONDS + 1))
    assert claim_due_job().order_id == low.pk


def test_disabled_preserves_fifo(world, settings):
    low, high = demand(world)
    settings.ENABLE_SURGE_PRIORITY = False
    assert claim_due_job().order_id == low.pk


def test_expiration_and_abandoned_leases_prioritized(world):
    low, high = demand(world)
    selected = claim_due_job()
    process_claim(selected)
    offered = selected.order_id
    from apps.dispatch.models import DispatchOffer
    force_expired(DispatchOffer.objects.get(order_id=offered))
    assert claim_due_job().order_id == offered
    DispatchJob.objects.filter(order_id=offered).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    recovered = claim_due_job()
    assert recovered.order_id == offered and recovered.token != selected.token


def test_parallel_priority_claims_do_not_duplicate_jobs(world):
    demand(world)
    claims = parallel(claim_due_job, claim_due_job)
    assert all(claims) and len({item.job_id for item in claims}) == 2
    assert DispatchJob.objects.filter(status=JobStatus.RUNNING).count() == 2


def test_scoring_is_outside_claim_transaction_and_redis_failure_falls_back(world, monkeypatch):
    low, high = demand(world)
    def unavailable(*args, **kwargs):
        assert not connection.in_atomic_block
        raise LocationUnavailable("simulated Redis outage")
    monkeypatch.setattr("apps.dispatch.surge.get_location_service", lambda: world.locations)
    monkeypatch.setattr(world.locations, "nearby_riders", unavailable)
    assert claim_due_job().order_id == low.pk
