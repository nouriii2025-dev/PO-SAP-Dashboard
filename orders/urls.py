from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/sap/status/", views.sap_status, name="sap-status"),
    path("api/sap/sync/", views.sap_sync, name="sap-sync"),
    path("api/pos/", views.po_list, name="po-list"),
    path("api/pos/<str:po_number>/", views.po_detail, name="po-detail"),
    path("api/pos/<str:po_number>/scan/", views.po_scan, name="po-scan"),
    path("api/items/<int:item_id>/serial/", views.item_serial, name="item-serial"),
    path("api/scan/", views.scan_any, name="scan-any"),
    path("api/scan/url/", views.scan_url, name="scan-url"),
]