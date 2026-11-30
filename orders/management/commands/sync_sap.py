import time
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from orders import autosync, sap


class Command(BaseCommand):
    help = "Pull purchase orders (with item lines) from SAP Business One."

    def add_arguments(self, parser):
        parser.add_argument("--purge-demo", action="store_true",
                            help="Also delete demo POs (rows not from SAP) that have no scanned items")
        parser.add_argument("--incremental", action="store_true",
                            help="Only POs changed in SAP since the last sync (full the first time)")
        parser.add_argument("--watch", action="store_true",
                            help="Keep running and sync every SAP_SYNC_INTERVAL seconds")

    def _once(self, mode, purge):
        r = autosync.run_sync(mode, "command", purge_demo=purge, progress=lambda m: self.stdout.write(m))
        if r is None:
            self.stdout.write("Another sync is already running - skipped.")
            return
        self.stdout.write(self.style.SUCCESS(
            f"{r['mode'].capitalize()} sync: {r['po_count']} POs, {r['item_count']} items in {r['seconds']}s"))

    def handle(self, *args, **opts):
        if opts["watch"]:
            self.stdout.write(f"Watching SAP every {settings.SAP_SYNC_INTERVAL}s - Ctrl+C to stop")
            while True:
                try:
                    self._once("auto", False)
                except sap.SAPError as e:
                    self.stderr.write(f"SAP sync failed: {e}")
                time.sleep(settings.SAP_SYNC_INTERVAL)
        try:
            self._once("incremental" if opts["incremental"] else "full", opts["purge_demo"])
        except sap.SAPError as e:
            raise CommandError(str(e))