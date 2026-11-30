from django.db import models


class PurchaseOrder(models.Model):
    po_number = models.CharField(max_length=30, unique=True)
    supplier = models.CharField(max_length=120)
    order_date = models.DateField()
    delivery_due = models.DateField()
    currency = models.CharField(max_length=3, default="AED")
    # SAP B1 purchase order DocEntry (OPOR) - filled once SAP sync is enabled
    sap_doc_entry = models.PositiveIntegerField(null=True, blank=True, unique=True)
    supplier_code = models.CharField(max_length=30, blank=True)
    supplier_ref = models.CharField(max_length=100, blank=True)
    doc_status = models.CharField(max_length=20, blank=True)
    doc_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)
    sap_data = models.JSONField(default=dict, blank=True)   # full SAP header

    class Meta:
        ordering = ["po_number"]

    def __str__(self):
        return self.po_number


class POItem(models.Model):
    po = models.ForeignKey(PurchaseOrder, related_name="items", on_delete=models.CASCADE)
    item_code = models.CharField(max_length=40)
    description = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=14, decimal_places=3, default=1)
    expected_model = models.CharField(max_length=60)   # model / manufacturer part no. from SAP
    ean = models.CharField(max_length=40, blank=True)  # optional second match field (barcode)
    serial_number = models.CharField(max_length=80, null=True, blank=True, unique=True)
    scanned_model = models.CharField(max_length=60, blank=True)
    scanned_at = models.DateTimeField(null=True, blank=True)
    sap_line_num = models.PositiveIntegerField(null=True, blank=True)
    sap_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["id"]
        unique_together = [("po", "sap_line_num")]

    def save(self, *args, **kwargs):
        self.serial_number = (self.serial_number or "").strip() or None  # keep NULL, not ""
        super().save(*args, **kwargs)

    @property
    def status(self):
        return "Assigned" if self.serial_number else "Pending"

    def __str__(self):
        return f"{self.po.po_number} / {self.item_code}"

class SAPSyncLog(models.Model):
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    ok = models.BooleanField(default=True)
    po_count = models.PositiveIntegerField(default=0)
    item_count = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=300, blank=True)
    mode = models.CharField(max_length=12, blank=True)
    class Meta:
        ordering = ["-finished_at"]

class SyncState(models.Model):                               # NEW
    """Single row (pk=1): sync lock + bookkeeping shared by every worker process / thread."""
    running = models.BooleanField(default=False)
    heartbeat = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    mode = models.CharField(max_length=12, blank=True)
    trigger = models.CharField(max_length=12, blank=True)    # auto | manual | command
    progress = models.CharField(max_length=200, blank=True)
    cursor_date = models.DateField(null=True, blank=True)    # start date of the last good sync
    last_full_at = models.DateTimeField(null=True, blank=True)
    last_reconcile_at = models.DateTimeField(null=True, blank=True)


class SAPField(models.Model):
    """Every item-level field SAP returned on the last sync (standard, user-defined U_*, enriched)."""
    scope = models.CharField(max_length=10, default="item")
    key = models.CharField(max_length=120)
    label = models.CharField(max_length=200, blank=True)   # SAP's own label for U_ fields
    udf = models.BooleanField(default=False)
    kind = models.CharField(max_length=10, default="text")  # text | num | date | longtext

    class Meta:
        unique_together = [("scope", "key")]
        ordering = ["scope", "key"]

    def __str__(self):
        return f"{self.scope}:{self.key}"