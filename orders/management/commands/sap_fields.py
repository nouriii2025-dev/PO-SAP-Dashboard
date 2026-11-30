from django.core.management.base import BaseCommand

from orders import fields
from orders.models import SAPField


class Command(BaseCommand):
    help = "Show which SAP line field feeds each requested dashboard column (run after sync_sap)."

    def handle(self, *args, **opts):
        if not SAPField.objects.filter(scope="item").exists():
            self.stdout.write("No SAP fields recorded yet - run `python manage.py sync_sap` first.")
            return
        spec = fields.item_spec()
        self.stdout.write("Requested columns")
        for c in (c for c in spec if c["group"] == "req"):
            self.stdout.write(f"  {c['label']:<22} <- {c['src'] or 'NOT RETURNED BY SAP (check the field name / label)'}")
        other = [c for c in spec if c["group"] in ("other", "master")]
        self.stdout.write(f"\n{len(other)} further fields available as optional columns:")
        for c in other:
            self.stdout.write(f"  {c['src']:<45} {c['label']}")