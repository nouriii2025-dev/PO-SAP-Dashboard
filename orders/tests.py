import json
from datetime import date
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from . import extract
from .models import POItem, PurchaseOrder

WIKA_TABLE = """<html><body><h1>Product pass</h1>
<table><tr><th>Instrument</th><td>Pressure gauge</td></tr>
<tr><th>Serial number</th><td>3H0045MUKIU</td></tr>
<tr><th>Model number</th><td>232.50.063</td></tr>
<tr><th>Item number</th><td>9012345</td></tr></table></body></html>"""

NEXT_JSON = """<html><body><div id="root"></div>
<script id="__NEXT_DATA__" type="application/json">{"props":{"product":{"serialNumber":"SN-778","modelNumber":"PT-3100",
"specs":[{"label":"Range","value":"0 to 10 barg"}]}}}</script></body></html>"""

SHELL_ONLY_TEXT = "<html><body><p>Welcome</p><p>Order PT-3100 shipped</p></body></html>"


class ExtractTests(SimpleTestCase):
    def run_extract(self, url, html, wanted=None):
        with mock.patch.object(extract, "fetch_page", return_value=(url, html)), \
             mock.patch.object(extract, "_check_url"):
            return extract.extract(url, wanted)

    def test_table_labels_and_serial_from_query(self):
        r = self.run_extract("https://productpass.wika.com/?s=3H0045MUKIU", WIKA_TABLE)
        self.assertEqual(r["serial"], "3H0045MUKIU")
        self.assertEqual(r["models"][:2], ["232.50.063", "9012345"])      # model number before item number

    def test_serial_from_page_when_not_in_url(self):
        r = self.run_extract("https://x.example/p/1", WIKA_TABLE)
        self.assertEqual(r["serial"], "3H0045MUKIU")

    def test_embedded_json(self):
        r = self.run_extract("https://x.example/p/1", NEXT_JSON)
        self.assertEqual((r["serial"], r["models"]), ("SN-778", ["PT-3100"]))

    def test_wanted_fallback_finds_model_in_plain_text(self):
        r = self.run_extract("https://x.example/?sn=A1B2C3", SHELL_ONLY_TEXT, {"PT3100": "PT-3100", "TT210": "TT-210"})
        self.assertEqual((r["serial"], r["models"]), ("A1B2C3", ["PT-3100"]))

    def test_blocks_internal_and_non_http(self):
        for bad in ("http://127.0.0.1/x", "http://localhost:8080/", "http://169.254.169.254/latest", "ftp://a.b/c", "http://10.0.0.5/"):
            with self.assertRaises(extract.ExtractError, msg=bad):
                extract._check_url(bad)

    @override_settings(SCAN_URL_ALLOWED_HOSTS="productpass.wika.com")
    def test_allow_list(self):
        with self.assertRaises(extract.ExtractError):
            extract._check_url("https://evil.example/?s=1")


class ScanUrlApiTests(TestCase):
    def setUp(self):
        d = date(2026, 11, 1)
        self.po1 = PurchaseOrder.objects.create(po_number="4001", supplier="WIKA", order_date=d, delivery_due=d, doc_status="Open")
        self.po2 = PurchaseOrder.objects.create(po_number="4002", supplier="WIKA", order_date=d, delivery_due=d, doc_status="Open")
        self.a = POItem.objects.create(po=self.po1, item_code="I-1", description="Gauge", expected_model="232.50.063", sap_line_num=0)
        self.b = POItem.objects.create(po=self.po1, item_code="I-2", description="Gauge", expected_model="232.50.063", sap_line_num=1)
        self.c = POItem.objects.create(po=self.po2, item_code="I-3", description="Other", expected_model="TT-210", sap_line_num=0)

    def post(self, **body):
        return self.client.post("/api/scan/url/", json.dumps(body), content_type="application/json")

    def fake(self, html, url="https://productpass.wika.com/?s=3H0045MUKIU"):
        return mock.patch.object(extract, "fetch_page", return_value=(url, html)), mock.patch.object(extract, "_check_url")

    def test_scan_inside_po_fills_serial_without_selecting_a_row(self):
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            r = self.post(url="https://productpass.wika.com/?s=3H0045MUKIU", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 200, r.content)
        self.a.refresh_from_db()
        self.assertEqual((self.a.serial_number, self.a.scanned_model), ("3H0045MUKIU", "232.50.063"))
        self.assertEqual(r.json()["extracted"]["serial"], "3H0045MUKIU")

    def test_second_unit_of_same_model_goes_to_next_pending_item(self):
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            self.post(url="https://productpass.wika.com/?s=AAA111", po_number="4001", scoped=True)
            r = self.post(url="https://productpass.wika.com/?s=BBB222", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 200, r.content)
        self.b.refresh_from_db()
        self.assertEqual(self.b.serial_number, "BBB222")

    def test_model_matches_ignoring_punctuation(self):
        POItem.objects.filter(pk=self.a.pk).update(expected_model="23250063")
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            r = self.post(url="https://productpass.wika.com/?s=ZZZ999", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 200, r.content)

    def test_global_scan_finds_po_from_model(self):
        f, c = self.fake(NEXT_JSON.replace("PT-3100", "TT-210"), "https://x.example/p?s=Q1")
        with f, c:
            r = self.post(url="https://x.example/p?s=Q1")
        self.assertEqual(r.status_code, 200, r.content)
        self.c.refresh_from_db()
        self.assertEqual(self.c.serial_number, "Q1")

    def test_global_scan_ambiguous_model_returns_choices_and_extracted(self):
        POItem.objects.filter(pk=self.c.pk).update(expected_model="232.50.063")
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            r = self.post(url="https://productpass.wika.com/?s=3H0045MUKIU")
        self.assertEqual(r.status_code, 300)
        j = r.json()
        self.assertEqual(len(j["choices"]), 2)
        self.assertEqual((j["extracted"]["serial"], j["extracted"]["model"]), ("3H0045MUKIU", "232.50.063"))

    def test_model_not_in_po_reports_what_was_read(self):
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            r = self.post(url="https://productpass.wika.com/?s=3H0045MUKIU", po_number="4002", scoped=True)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["extracted"]["model"], "232.50.063")

    def test_no_serial_on_page(self):
        f, c = self.fake("<html><body>nothing here</body></html>", "https://x.example/p")
        with f, c:
            r = self.post(url="https://x.example/p", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 422)

    def test_duplicate_serial_rejected(self):
        POItem.objects.filter(pk=self.c.pk).update(serial_number="3H0045MUKIU")
        f, c = self.fake(WIKA_TABLE)
        with f, c:
            r = self.post(url="https://productpass.wika.com/?s=3H0045MUKIU", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 409)

    def test_internal_url_blocked_end_to_end(self):
        r = self.post(url="http://127.0.0.1:8000/admin/", po_number="4001", scoped=True)
        self.assertEqual(r.status_code, 422)

    def test_legacy_endpoints_still_work(self):
        r = self.client.post("/api/pos/4001/scan/", json.dumps({"serial": "S9", "model": "232.50.063"}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        r = self.client.post("/api/scan/", json.dumps({"serial": "S10", "model": "TT-210"}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
