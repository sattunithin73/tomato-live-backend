from django.core.management.base import BaseCommand, CommandError

from apps.riders.location_service import MAX_CLEANUP_BATCH, LocationUnavailable, get_location_service


class Command(BaseCommand):
    help = "Remove a bounded batch of stale Redis location entries; safe during active pings."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=MAX_CLEANUP_BATCH)

    def handle(self, *args, **options):
        try:
            count = get_location_service().cleanup_stale(batch_size=options["batch_size"])
        except (ValueError, LocationUnavailable) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"Removed {count} stale rider location(s)."))
