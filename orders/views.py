import json
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
import re
from . import sap
from .models import POItem, PurchaseOrder
from . import fields, sap
from .models import *
from . import autosync, extract
from django.conf import settings
from django.core.paginator import Paginator
SORTS = {c["attr"] for c in fields.HEADER if c["sortable"]}


def po_status(total, scanned):
    return "Open" if scanned == 0 else "Complete" if scanned == total else "Partial"


def annotated():
    return PurchaseOrder.objects.annotate(
        total=Count("items"), scanned=Count("items", filter=Q(items__serial_number__isnull=False)))


def po_row(p):
    return {"po_number": p.po_number, "supplier": p.supplier, "order_date": p.order_date.isoformat(),
            "delivery_due": p.delivery_due.isoformat(), "currency": p.currency, "item_count": p.total,
            "scanned_count": p.scanned, "status": po_status(p.total, p.scanned),
            "fields": fields.values(p, fields.HEADER)}

def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default

def _num(d):
    f = float(d)
    return int(f) if f.is_integer() else f


def item_dict(i, spec=None): 
    return {"id": i.id, "po_number": i.po.po_number, "code": i.item_code, "description": i.description, "quantity": _num(i.quantity),
            "model": i.expected_model, "ean": i.ean, "serial": i.serial_number or "",
            "scanned_model": i.scanned_model, "status": i.status,
            "fields": fields.values(i, spec or fields.item_spec())}


@ensure_csrf_cookie
def dashboard(request):
    return render(request, "orders/dashboard.html")


@require_GET
def po_list(request):
    g = request.GET
    qs = annotated()
    if q := g.get("q", "").strip():
        qs = qs.filter(Q(po_number__icontains=q) | Q(supplier__icontains=q) | Q(supplier_ref__icontains=q) |
               Q(supplier_code__icontains=q) |
               Q(id__in=POItem.objects.filter(Q(item_code__icontains=q) | Q(expected_model__icontains=q) |
                                              Q(description__icontains=q)).values("po_id")))
    if g.get("supplier"):
        qs = qs.filter(supplier=g["supplier"])
    if g.get("sap_status"):                       # SAP document status: Open / Closed / Cancelled
        qs = qs.filter(doc_status=g["sap_status"])
    st = g.get("status")
    if st == "Open":
        qs = qs.filter(scanned=0)
    elif st == "Complete":
        qs = qs.filter(total__gt=0, scanned=F("total"))
    elif st == "Partial":
        qs = qs.filter(scanned__gt=0, scanned__lt=F("total"))
    # Default: oldest posting date first, so "First" = oldest and "Last" = newest PO.
    # (po_number is text and DocNum restarts per series, so it cannot be used for "latest".)
    sort = g.get("sort") if g.get("sort") in SORTS else "order_date"
    sign = "-" if g.get("dir") == "desc" else ""
    qs = qs.order_by(sign + sort, sign + "sap_doc_entry", "id")   # SAP DocEntry = creation order; keeps pages stable on ties

    size = min(max(_int(g.get("page_size"), settings.PO_PAGE_SIZE), 1), 200)
    paginator = Paginator(qs, size)
    page = paginator.get_page(max(_int(g.get("page"), 1), 1))   # junk or <1 -> page 1; too big -> last page

    # KPIs ignore the filters. Open / Closed / Cancelled are SAP document statuses (PurchaseOrder.doc_status);
    # "Partial" / "Complete" / "NotScanned" are goods-receipt scan progress and are a separate thing.
    kpis = {"total": 0, "items": 0, "scanned": 0, "NotScanned": 0, "Partial": 0, "Complete": 0,
            "Open": 0, "Closed": 0, "Cancelled": 0, "Other": 0}
    for total, scanned in annotated().order_by().values_list("total", "scanned"):
        kpis["total"] += 1
        kpis["items"] += total
        kpis["scanned"] += scanned
        kpis[{"Open": "NotScanned"}.get(po_status(total, scanned), po_status(total, scanned))] += 1
    for row in PurchaseOrder.objects.order_by().values("doc_status").annotate(n=Count("id")):
        kpis[row["doc_status"] if row["doc_status"] in ("Open", "Closed", "Cancelled") else "Other"] += row["n"]
    suppliers = PurchaseOrder.objects.order_by("supplier").values_list("supplier", flat=True).distinct()
    return JsonResponse({"results": [po_row(p) for p in page], "kpis": kpis,
                         "page": {"number": page.number, "pages": paginator.num_pages, "size": size,
                                  "count": paginator.count, "start": page.start_index(), "end": page.end_index()},
                         "suppliers": list(suppliers),
                         "columns": fields.schema()})


@require_GET
def po_detail(request, po_number):
    po = get_object_or_404(PurchaseOrder, po_number=po_number)
    stale = False
    if po.sap_doc_entry and sap.configured():
        try:
            po = sap.refresh_purchase_order(po)
        except sap.SAPError:
            stale = True
    spec = fields.item_spec()
    vals = fields.values(po, fields.HEADER)
    header = [dict({k: c[k] for k in ("key", "label", "type")}, value=vals[c["key"]]) for c in fields.HEADER]
    return JsonResponse({"po_number": po.po_number, "supplier": po.supplier, "currency": po.currency,
                         "order_date": po.order_date.isoformat(), "delivery_due": po.delivery_due.isoformat(),
                         "sap_doc_entry": po.sap_doc_entry, "synced_at": po.synced_at,
                         "stale": stale, "header": header, "extra": fields.extras(po.sap_data, fields.HEADER),
                         "items": [item_dict(i, spec) for i in po.items.all()], "columns": fields.schema(spec)})


@require_GET
def sap_status(request):
    last = SAPSyncLog.objects.first()
    last_ok = SAPSyncLog.objects.filter(ok=True).first()
    st = SyncState.objects.filter(pk=1).first()
    running = autosync.is_running(st)
    return JsonResponse({
        "configured": sap.configured(), "auto": settings.SAP_AUTO_SYNC, "interval": settings.SAP_SYNC_INTERVAL,
        "running": running, "progress": st.progress if running else "", "mode": st.mode if running else "",
        "total_pos": PurchaseOrder.objects.filter(sap_doc_entry__isnull=False).count(),
        "last_ok_at": last_ok and last_ok.finished_at,
        "last": last and {"ok": last.ok, "at": last.finished_at, "po_count": last.po_count,
                          "item_count": last.item_count, "message": last.message, "mode": last.mode}})


@require_POST
def sap_sync(request):
    """'Sync now': starts a background sync and returns at once; the page polls /api/sap/status/."""
    if not sap.configured():
        return JsonResponse({"error": "SAP is not configured."}, status=400)
    started = autosync.trigger(full=request.GET.get("full") == "1")
    return JsonResponse({"started": started, "running": True}, status=202)


# automated scan assignment logic is in the next section, below the view functions
def _norm(v):
    """Compare model numbers ignoring case, spaces, dashes, slashes etc."""
    return re.sub(r"[^A-Z0-9]", "", str(v).upper())


def _matching_ids(key, qs):
    """Items whose SAP model / item code / EAN equals key: exact first, then ignoring punctuation."""
    exact = list(qs.filter(Q(expected_model__iexact=key) | Q(item_code__iexact=key) | Q(ean__iexact=key))
                 .values_list("id", flat=True))
    if exact:
        return exact
    nk = _norm(key)
    if len(nk) < 3:
        return []
    return [pk for pk, m, c, e in qs.values_list("id", "expected_model", "item_code", "ean")
            if nk in (_norm(m), _norm(c), _norm(e))]


def _read_scan(request):
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return None, None, None, JsonResponse({"error": "Invalid JSON."}, status=400)
    serial, key = str(data.get("serial", "")).strip(), str(data.get("model", "")).strip()
    if not serial or not key:
        return None, None, None, JsonResponse({"error": "Both a serial number and a model number are required."}, status=400)
    return serial, key, str(data.get("po_number", "")).strip(), None


def _item_matches(item, key):
    """True when key equals this item's SAP model / item code / EAN (case and punctuation ignored)."""
    nk = _norm(key)
    return bool(nk) and any(v and (v.upper() == key.upper() or _norm(v) == nk) for v in (item.expected_model, item.item_code, item.ean))

def _assign(item, serial, key):
    item.serial_number, item.scanned_model, item.scanned_at = serial, key, timezone.now()
    item.save()
    sap.on_item_assigned(item)
    return JsonResponse({"item": item_dict(item), "po_number": item.po.po_number})


def _scan_in_po(po, serial, key):
    """Assign the serial to the pending item of THIS PO matching the model."""
    with transaction.atomic():
        if POItem.objects.filter(serial_number__iexact=serial).exists():
            return JsonResponse({"error": f"Serial {serial} is already assigned to another item."}, status=409)
        mine = po.items.select_for_update()
        ids = _matching_ids(key, mine)
        item = mine.filter(id__in=ids, serial_number__isnull=True).select_related("po").first()
        if item is None:
            if ids:
                return JsonResponse({"error": f"Every item matching {key} in {po.po_number} is already scanned."}, status=409)
            others = POItem.objects.filter(serial_number__isnull=True).exclude(po=po)
            oid = _matching_ids(key, others)
            other = others.filter(id__in=oid).select_related("po").first() if oid else None
            msg = f"No item in {po.po_number} matches {key}."
            return JsonResponse({"error": msg + (f" It belongs to {other.po.po_number}." if other else ""),
                                 "other_po": other.po.po_number if other else None}, status=404)
        return _assign(item, serial, key)


@require_POST
def po_scan(request, po_number):
    """Scan inside one PO: assign the serial to the pending item of THIS PO matching the model."""
    po = get_object_or_404(PurchaseOrder, po_number=po_number)
    serial, key, _, err = _read_scan(request)
    if err:
        return err
    return _scan_in_po(po, serial, key)


def _scan_anywhere(serial, key, po_number=""):
    """Dashboard-wide scan: find the PO item from the model number alone and mark it scanned.
    Closed / Cancelled POs are skipped. If the model is pending on several POs the caller gets
    the list (HTTP 300 + "choices") and re-sends with po_number set."""
    with transaction.atomic():
        allq = POItem.objects.select_for_update().select_related("po")
        ids = _matching_ids(key, allq)
        if not ids:                       # values may have been scanned the other way round
            swapped = _matching_ids(serial, allq)
            if swapped:
                serial, key, ids = key, serial, swapped
        if POItem.objects.filter(serial_number__iexact=serial).exists():
            return JsonResponse({"error": f"Serial {serial} is already assigned to another item."}, status=409)
        if not ids:
            return JsonResponse({"error": f"No PO item matches model {key}."}, status=404)
        hit = allq.filter(id__in=ids)
        pending = hit.filter(serial_number__isnull=True)
        live = pending.exclude(po__doc_status__in=("Closed", "Cancelled"))
        if po_number:
            live = live.filter(po__po_number=po_number)
        pos = list(dict.fromkeys(live.order_by("po__order_date", "po_id", "id").values_list("po_id", flat=True)))
        if not pos:
            if not pending.exists():
                return JsonResponse({"error": f"Every item matching {key} is already scanned."}, status=409)
            c = pending.first().po
            return JsonResponse({"error": f"{key} is only pending on {c.po_number}, which is {c.doc_status or 'not open'} in SAP."}, status=409)
        if len(pos) > 1:
            rows = [live.filter(po_id=pk).first() for pk in pos[:10]]
            return JsonResponse({"error": f"{key} is pending on {len(pos)} purchase orders - pick the right one.",
                                 "choices": [{"po_number": r.po.po_number, "supplier": r.po.supplier, "code": r.item_code,
                                              "description": r.description, "order_date": r.po.order_date.isoformat()} for r in rows]},
                                status=300)
        return _assign(live.filter(po_id=pos[0]).first(), serial, key)


@require_POST
def scan_any(request):
    serial, key, po_number, err = _read_scan(request)
    if err:
        return err
    return _scan_anywhere(serial, key, po_number)


def _with_extracted(resp, extracted):
    """Add what was read from the scanned page to a JSON response so the UI can show / reuse it."""
    data = json.loads(resp.content)
    data["extracted"] = extracted
    return JsonResponse(data, status=resp.status_code)


@require_POST
def scan_url(request):
    """Scan of a product-page URL (QR code). The server opens the page, reads the serial number and model
    number, matches the model to a pending SAP item and assigns the serial - no row or field is selected.
    Body: {"url": ..., "po_number": ..., "scoped": true|false}. scoped = the scan happens inside that PO."""
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    url, po_number, scoped = str(data.get("url", "")).strip(), str(data.get("po_number", "")).strip(), bool(data.get("scoped"))
    if not url:
        return JsonResponse({"error": "No web address was scanned."}, status=400)
    po = get_object_or_404(PurchaseOrder, po_number=po_number) if scoped else None
    pool = (po.items.all() if po else POItem.objects.exclude(po__doc_status__in=("Closed", "Cancelled"))
            ).filter(serial_number__isnull=True)
    wanted = {}
    for m, c, e in pool.values_list("expected_model", "item_code", "ean"):
        for v in (m, c, e):
            if v and _norm(v):
                wanted.setdefault(_norm(v), v)
    try:
        info = extract.extract(url, wanted)
    except extract.ExtractError as e:
        return JsonResponse({"error": str(e)}, status=422)
    serial, models = info["serial"], info["models"]
    shown = {"serial": serial or "", "model": "", "models": models[:6], "url": info["url"]}
    if not serial:
        return JsonResponse({"error": "No serial number was found on the scanned page.", "extracted": shown}, status=422)
    if not models:
        return JsonResponse({"error": f"Serial {serial} was read, but no model number was found on the page.",
                             "extracted": shown}, status=422)
    model = next((m for m in models if _matching_ids(m, pool)), None)
    if model is None:                          # nothing pending matches - run the first so the usual error explains why
        model = models[0]
    shown["model"] = model
    resp = _scan_in_po(po, serial, model) if po else _scan_anywhere(serial, model, po_number)
    return _with_extracted(resp, shown)


@require_POST
def item_serial(request, item_id):
    """Manual entry straight into a table row: the user picked the row, so only the model is verified
    against that item. Both fields blank clears the assignment."""
    serial, key = "", ""
    try:
        data = json.loads(request.body or "{}")
        serial, key = str(data.get("serial", "")).strip(), str(data.get("model", "")).strip()
    except ValueError:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    with transaction.atomic():
        item = get_object_or_404(POItem.objects.select_for_update().select_related("po"), pk=item_id)
        if not serial and not key:                       # clear
            item.serial_number, item.scanned_model, item.scanned_at = None, "", None
            item.save()
            return JsonResponse({"item": item_dict(item), "po_number": item.po.po_number})
        if not serial or not key:
            return JsonResponse({"error": "Enter both the serial number and the model number."}, status=400)
        if not _item_matches(item, key):
            return JsonResponse({"error": f"Model {key} does not match this item (SAP model: {item.expected_model})."}, status=409)
        if POItem.objects.filter(serial_number__iexact=serial).exclude(pk=item.pk).exists():
            return JsonResponse({"error": f"Serial {serial} is already assigned to another item."}, status=409)
        changed = item.serial_number != serial
        item.serial_number, item.scanned_model = serial, key
        if changed or not item.scanned_at:
            item.scanned_at = timezone.now()
        item.save()
        if changed:
            sap.on_item_assigned(item)
        return JsonResponse({"item": item_dict(item), "po_number": item.po.po_number})