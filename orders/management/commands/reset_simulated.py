from django.core.management.base import BaseCommand
from django.db import transaction

from orders.models import POItem


class Command(BaseCommand):
    help = ("Undo the old 'Simulate' button: clear the demo serial numbers it assigned (SIM...) so the POs "
            "go back to their normal, unscanned status. Real scans are left alone unless --all is given.")

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="clear EVERY serial number, not only SIM...")
        parser.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")

    def handle(self, *args, **opts):
        items = POItem.objects.filter(serial_number__isnull=False)
        if not opts["all"]:
            items = items.filter(serial_number__istartswith="SIM")
        n = items.count()
        pos = items.values("po_id").distinct().count()
        if opts["dry_run"]:
            self.stdout.write(f"Would reset {n} item(s) across {pos} PO(s).")
            return
        with transaction.atomic():
            items.update(serial_number=None, scanned_model="", scanned_at=None)
        self.stdout.write(self.style.SUCCESS(f"Reset {n} item(s) across {pos} PO(s) to unscanned."))