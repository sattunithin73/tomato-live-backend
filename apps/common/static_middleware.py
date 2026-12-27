"""Keep WhiteNoise static-file handling without adapting the ASGI request chain to sync."""
from asgiref.sync import iscoroutinefunction, sync_to_async
from django.utils.decorators import sync_and_async_middleware
from whitenoise.middleware import WhiteNoiseMiddleware


@sync_and_async_middleware
def static_middleware(get_response):
    if not iscoroutinefunction(get_response):
        return WhiteNoiseMiddleware(get_response)

    static_files = WhiteNoiseMiddleware(lambda request: None)

    async def middleware(request):
        response = await sync_to_async(static_files, thread_sensitive=False)(request)
        if response is not None:
            return response
        return await get_response(request)

    return middleware
