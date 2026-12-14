import time

from django.core.management.base import BaseCommand

from apps.consultations.services import bill_all_active_sessions


class Command(BaseCommand):
    help = "Bill every in-progress session (idempotent). Use --loop for a simple periodic trigger."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running instead of billing once.")
        parser.add_argument("--interval", type=int, default=10, help="Seconds between runs with --loop.")

    def handle(self, *args, **options):
        while True:
            count = bill_all_active_sessions()
            self.stdout.write(f"billed {count} active session(s)")
            if not options["loop"]:
                return
            time.sleep(options["interval"])
