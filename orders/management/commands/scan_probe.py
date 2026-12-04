from django.core.management.base import BaseCommand

from orders import extract


class Command(BaseCommand):
    help = "Show what the scanner would read from a product-page URL (serial, model candidates, labelled fields)."

    def add_arguments(self, parser):
        parser.add_argument("url")

    def handle(self, *args, url, **opts):
        try:
            r = extract.extract(url)
        except extract.ExtractError as e:
            self.stderr.write(f"FAILED: {e}"); return
        self.stdout.write(f"Final URL : {r['url']}")
        self.stdout.write(f"Serial    : {r['serial']}")
        self.stdout.write(f"Models    : {r['models']}")
        self.stdout.write("Fields found on the page:")
        for k, v in r["details"].items():
            self.stdout.write(f"  {k}: {v}")
