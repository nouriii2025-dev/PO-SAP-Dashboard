from django.contrib import admin
from .models import *


class POItemInline(admin.TabularInline):
    model = POItem
    extra = 0


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(admin.ModelAdmin):
    list_display = ("po_number", "supplier", "order_date", "delivery_due")
    search_fields = ("po_number", "supplier")
    inlines = [POItemInline]

@admin.register(SAPField)
class SAPFieldAdmin(admin.ModelAdmin):
    list_display = ("key", "label", "udf", "kind")
    search_fields = ("key", "label")