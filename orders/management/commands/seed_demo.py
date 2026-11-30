import random
from datetime import date, timedelta

from django.core.management.base import BaseCommand

from orders.models import POItem, PurchaseOrder

MODELS = [("PT-3100", "Pressure transmitter 0-100 bar"), ("TT-210", "Temperature transmitter, RTD"),
          ("PG-232", "Pressure gauge 0-10 bar"), ("FM-880", "Electromagnetic flow meter DN50"),
          ("LT-500", "Level transmitter, guided wave"), ("DP-420", "Differential pressure transmitter"),
          ("TH-150", "Thermowell 316L, 150 mm"), ("CAL-90", "Portable pressure calibrator")]
SUPPLIERS = ["Precision Instruments LLC", "Gulf Process Controls", "Alpha Sensor Trading",
             "Delta Automation FZE", "Meridian Industrial Supply"]


class Command(BaseCommand):
    help = "Load demo purchase orders (stand-in for SAP data)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete existing POs first")

    def handle(self, *args, **opts):
        if opts["reset"]:
            PurchaseOrder.objects.all().delete()
        rnd = random.Random(7)
        for i in range(12):
            d = date(2026, 9, 1) + timedelta(days=i * 3)
            po, created = PurchaseOrder.objects.get_or_create(
                po_number=f"PO-26{4100 + i * 7}",
                defaults=dict(supplier=SUPPLIERS[i % 5], doc_status="Open", order_date=d,
                              delivery_due=d + timedelta(days=rnd.randint(10, 30))))
            if not created:
                continue
            n = rnd.randint(3, 7)
            for j in range(n):
                m = rnd.choice(MODELS)
                POItem.objects.create(po=po, item_code=f"ITM-{1000 + i * 10 + j}", description=m[1],
                                      expected_model=m[0], ean=f"62900{1000000 + i * 100 + j}")
        self.stdout.write(self.style.SUCCESS(f"{PurchaseOrder.objects.count()} purchase orders loaded."))
