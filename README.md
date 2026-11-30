# PO Dashboard (Django + HTML/CSS/JS)

    python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python manage.py migrate
    python manage.py seed_demo          # demo POs (use --reset to reload)
    python manage.py createsuperuser    # optional, for /admin/
    python manage.py runserver          # http://127.0.0.1:8000

SAP later: fill in `orders/sap.py` (`sync_purchase_orders`, `on_item_assigned`) and set the SAP_* env vars.
Scanning: open a PO -> "Scan instruments". A label like `SN:123|MN:PT-3100`, or two scans (serial, then model / item code / EAN).
