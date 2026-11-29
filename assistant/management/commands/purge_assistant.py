from django.core.management.base import BaseCommand
from django.utils import timezone

from assistant import oauth


class Command(BaseCommand):
    help = ("Delete the connector's expired codes and tokens, the connections not refreshed for 30 days and the "
            "assistants without a connection after 7 days (run by the nightly task).")

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Compte sans rien effacer.")

    def handle(self, *args, dry_run=False, **options):
        counts = oauth.purge(timezone.now(), dry_run=dry_run)
        suffix = " (--dry-run)" if dry_run else ""
        self.stdout.write(", ".join(f"{name} : {count}" for name, count in counts.items()) + suffix)
