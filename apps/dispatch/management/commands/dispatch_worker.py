import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from redis.exceptions import RedisError

from apps.dispatch.services import run_dispatch_once
from apps.dispatch.heartbeat import publish_heartbeat

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process the durable PostgreSQL dispatch queue in a separate process."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Claim and process at most one due job.")
        parser.add_argument("--poll-interval", type=float, default=0.25)

    def handle(self, *args, **options):
        interval = options["poll_interval"]
        if not 0.01 <= interval <= 60:
            raise CommandError("Poll interval must be between 0.01 and 60 seconds.")
        try:
            next_heartbeat = 0
            while True:
                close_old_connections()
                try:
                    processed = run_dispatch_once()
                except Exception:
                    logger.exception("dispatch_queue_failure")
                    if options["once"]:
                        raise
                    time.sleep(2)
                    continue
                if options["once"]:
                    return
                if time.monotonic() >= next_heartbeat:
                    try:
                        publish_heartbeat()
                    except RedisError:
                        logger.warning("worker_heartbeat_unavailable")
                    next_heartbeat = time.monotonic() + 5
                if not processed:
                    time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Dispatch worker stopped.")
