import asyncio
import json

from test_tracking import Stream, connected, token, world  # Real ASGI/Redis fixture.


def test_tracking_reconnect_quota_uses_authenticated_user(world, settings):
    settings.ENABLE_RATE_LIMITING = True
    settings.RATE_LIMIT_TRACK = 1
    access = token(world.customer.user)
    admin_access = token(world.admin)

    async def scenario():
        async with connected(world.order.pk, access) as stream:
            assert (await stream.event("snapshot"))["order_id"] == str(world.order.pk)
        rejected = Stream(world.order.pk, access)
        start = await rejected.open()
        assert start["status"] == 429
        headers = {name.lower(): value for name, value in start["headers"]}
        assert int(headers[b"retry-after"]) >= 1
        body = await rejected.app.receive_output(timeout=5)
        assert json.loads(body["body"])["error"]["code"] == "throttled"
        await rejected.app.wait(timeout=5)
        async with connected(world.order.pk, admin_access) as stream:
            assert (await stream.event("snapshot"))["order_id"] == str(world.order.pk)

    try:
        asyncio.run(scenario())
    finally:
        keys = list(world.locations.client.scan_iter(match=f"{settings.REDIS_LOCATION_PREFIX}:throttle:*"))
        if keys:
            world.locations.client.delete(*keys)
