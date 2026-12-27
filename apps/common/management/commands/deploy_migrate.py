"""Serialize deploy migrations across overlapping instances in one database."""
from django.core.management import BaseCommand, call_command
from django.db import connection


class Command(BaseCommand):
    help = "Apply migrations under a PostgreSQL session advisory lock."

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [74590320261227])
            try:
                call_command("migrate", interactive=False, verbosity=options["verbosity"])
            finally:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [74590320261227])
