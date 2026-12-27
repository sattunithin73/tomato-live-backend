"""Native async Redis; optional local TCP connect compatibility mode."""
import asyncio
import socket

from django.conf import settings
from redis.asyncio import Redis
from redis.asyncio.connection import Connection
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff


class ThreadConnectConnection(Connection):
    """Only connect() is offloaded; Redis protocol reads/writes remain async.

    For restricted local Windows environments where synchronous socket connect
    works but asyncio's nonblocking connect does not. Not needed in production.
    """
    async def _connect(self):
        pending = asyncio.create_task(asyncio.to_thread(socket.create_connection,
                                                        (self.host, self.port), self.socket_connect_timeout))
        try:
            sock = await asyncio.shield(pending)
        except asyncio.CancelledError:
            def close_socket(task):
                if not task.cancelled() and task.exception() is None:
                    task.result().close()
            pending.add_done_callback(close_socket)
            raise
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setblocking(False)
            self._reader, self._writer = await asyncio.open_connection(sock=sock)
        except BaseException:
            sock.close()
            raise


def create_tracking_redis():
    options = {"decode_responses": True, "socket_connect_timeout": 2, "socket_timeout": 2,
               "max_connections": 2, "retry": Retry(NoBackoff(), 0)}
    if settings.TRACKING_CONNECT_IN_THREAD and settings.REDIS_URL.startswith("redis://"):
        options["connection_class"] = ThreadConnectConnection
    return Redis.from_url(settings.REDIS_URL, **options)
