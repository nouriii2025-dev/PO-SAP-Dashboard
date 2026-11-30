import json
import logging
import queue
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import POItem, PurchaseOrder, SAPField, SAPSyncLog, SyncState

log = logging.getLogger(__name__)


class SAPError(Exception):
    """Anything that goes wrong talking to SAP. Never contains credentials."""


def configured():
    return all(getattr(settings, k, "") for k in
               ("SAP_BASE_URL", "SAP_COMPANY_DB", "SAP_USER", "SAP_PASSWORD"))


def _root():
    base = settings.SAP_BASE_URL.strip().rstrip("/")
    i = base.lower().find("/b1s")
    if i != -1:
        base = base[:i]              # accepts the full URL from the SAP team
    return f"{base}/b1s/{settings.SAP_API_VERSION}"


def _msg(r):
    try:
        return str(r.json()["error"]["message"]["value"])[:200]
    except Exception:
        return (r.text or "")[:200].strip()


# ---------------------------------------------------------------------------------------------
# Service Layer access.  One _Client = one logged-in session.  The sync uses a small pool of
# long-lived clients (sessions are reused between syncs, so we never leak Service Layer logins);
# web requests (opening a PO) use their own client so they never wait behind a running sync.
# ---------------------------------------------------------------------------------------------
class _Client:
    def __init__(self):
        self.session = None
        self.lock = threading.Lock()

    def _login(self):
        if not configured():
            raise SAPError("SAP is not configured - set SAP_BASE_URL, SAP_COMPANY_DB, SAP_USER and SAP_PASSWORD.")
        s = requests.Session()
        s.verify = settings.SAP_VERIFY_SSL
        if s.verify is False:
            requests.packages.urllib3.disable_warnings()
        try:
            r = s.post(f"{_root()}/Login", timeout=settings.SAP_TIMEOUT,
                       json={"CompanyDB": settings.SAP_COMPANY_DB,
                             "UserName": settings.SAP_USER,
                             "Password": settings.SAP_PASSWORD})
        except requests.RequestException as e:
            raise SAPError(f"cannot reach SAP ({type(e).__name__}) - check SAP_BASE_URL / network / SSL setting")
        if r.status_code != 200:
            raise SAPError(f"SAP login failed ({r.status_code}): {_msg(r)}")
        self.session = s

    def get(self, path, query=None, page_size=None):
        url = f"{_root()}/{path}"
        if query:
            url += "?" + "&".join(f"{k}={quote(str(v), safe=chr(39) + '(),/')}" for k, v in query.items())
        with self.lock:
            for attempt in (0, 1):
                if self.session is None:
                    self._login()
                try:
                    r = self.session.get(url, timeout=settings.SAP_TIMEOUT,
                                         headers={"Prefer": f"odata.maxpagesize={page_size or settings.SAP_PAGE_SIZE}"})
                except requests.RequestException as e:
                    self.session = None
                    raise SAPError(f"cannot reach SAP ({type(e).__name__})")
                if r.status_code == 401 and attempt == 0:
                    self.session = None      # session expired -> log in again once
                    continue
                break
        if r.status_code >= 400:
            raise SAPError(f"SAP returned {r.status_code}: {_msg(r)}")
        return r.json()


_main = _Client()                       # web requests (PO detail refresh)
_pool_lock = threading.Lock()
_pool = None                            # (executor, queue of clients)


def _get(path, query=None):
    return _main.get(path, query)


def _get_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            n = settings.SAP_SYNC_WORKERS
            q = queue.Queue()
            for _ in range(n):
                q.put(_Client())
            _pool = (ThreadPoolExecutor(n, thread_name_prefix="sap-sync"), q)
        return _pool


def _pmap(fn, jobs):
    """fn(client, job) for every job, in parallel over the session pool; results keep job order."""
    jobs = list(jobs)
    if not jobs:
        return []
    ex, q = _get_pool()

    def run(job):
        c = q.get()
        try:
            return fn(c, job)
        finally:
            q.put(c)
    futs = [ex.submit(run, j) for j in jobs]
    return [f.result() for f in futs]


def _one(fn):
    return _pmap(lambda c, _: fn(c), [None])[0]


def _fetch_seq(c, path, q, key=None, limit=None, progress=None, docs=None, skip=0):
    """Sequential paging on ONE client. Only an EMPTY page ends the loop (or `limit` rows, when the
    caller knows the exact maximum). Short pages and @odata.nextLink are not trusted - the server may
    cap the page size - and a repeated page means SAP ignored $skip."""
    docs = list(docs or [])
    got = {d[key] for d in docs} if key else set()
    prev = None
    while True:
        if limit is not None and len(docs) >= limit:
            return docs
        qq = dict(q)
        if skip:
            qq["$skip"] = skip
        chunk = c.get(path, qq).get("value") or []
        if not chunk:
            return docs
        if key:
            new = [d for d in chunk if d[key] not in got]
            if not new:
                if limit is not None:        # lookup by an explicit key list: nothing new = that was everything
                    return docs              # (some requested codes simply do not exist in SAP)
                raise SAPError(f"SAP returned the same page twice for {path} - paging is not working")
            got.update(d[key] for d in new)
            docs += new
        else:
            sig = json.dumps(chunk[0], sort_keys=True, default=str)
            if sig == prev:
                raise SAPError(f"SAP returned the same page twice for {path} - paging is not working")
            prev = sig
            docs += chunk
        skip += len(chunk)
        if progress:
            progress(f"  fetched {len(docs)} rows from {path}...")


def _fetch_pages(path, q, key, progress=None, page_size=None):
    """All rows of a big collection. Reads the first page to learn the real page size, asks SAP for
    the row count, then fetches the remaining pages IN PARALLEL. Anything unexpected (no count, a
    short page in the middle, duplicates) falls back to the safe sequential loop."""
    def first(c):
        return c.get(path, q, page_size).get("value") or []
    head = _one(first)
    if not head:
        return []
    step = len(head)
    total = None
    if settings.SAP_SYNC_WORKERS > 1:
        try:
            cq = {k: v for k, v in q.items() if k == "$filter"}
            total = int(_one(lambda c: c.get(f"{path}/$count", cq)))
        except (SAPError, ValueError, TypeError):
            total = None
    if total and total > step:
        skips = list(range(step, total, step))
        pages = []
        def one(c, s):
            return c.get(path, {**q, "$skip": s}, page_size).get("value") or []
        out = _pmap(one, skips)
        for i, chunk in enumerate(out, 1):
            pages.append(chunk)
            if progress:
                progress(f"  fetched {min(step * (i + 1), total)} / {total} rows from {path}...")
        ok = all(len(p) == step for p in pages[:-1]) and pages[-1]
        docs = head + [d for p in pages for d in p]
        if ok and len({d[key] for d in docs}) == len(docs):
            return docs
        if progress:
            progress("  parallel paging looked inconsistent - redoing it page by page")
        return _one(lambda c: _fetch_seq(c, path, q, key, progress=progress))
    if total is not None and total <= step:
        return head
    return _one(lambda c: _fetch_seq(c, path, q, key, progress=progress, docs=head, skip=step))


def _po_query(extra=None, select=None):
    flt = [f"({settings.SAP_PO_FILTER})"] if settings.SAP_PO_FILTER else []
    if extra:
        flt.append(extra)
    q = {"$orderby": "DocEntry"}
    if flt:
        q["$filter"] = " and ".join(flt)
    if select:
        q["$select"] = select
    return q


def _fetch_pos(progress=None, since=None):
    """Every PO matching SAP_PO_FILTER (blank = all statuses). With `since` (a date) only POs that
    changed in SAP on/after that day (header or any line - SAP bumps UpdateDate for both)."""
    extra = f"UpdateDate ge '{since.isoformat()}'" if since else None
    return _fetch_pages("PurchaseOrders", _po_query(extra), "DocEntry", progress)


def _fetch_entries(progress=None):
    """DocEntry of every PO in SAP - a very light query, used to spot POs removed in SAP."""
    rows = _fetch_pages("PurchaseOrders", _po_query(select="DocEntry"), "DocEntry", progress, page_size=1000)
    return {r["DocEntry"] for r in rows}


def _lit(v):
    return "'" + str(v).replace("'", "''") + "'"


def _batches(seq, n):
    seq = list(seq)
    for i in range(0, len(seq), max(n, 1)):
        yield seq[i:i + n]


# Reference data (UoM, warehouse and G/L names, UDF captions) hardly ever changes, so it is cached
# between syncs instead of being re-downloaded every time.
_ref_lock = threading.Lock()
_ref = {"at": 0.0, "loaded": set(), "uom": {}, "uom_entry": {}, "whs": {}, "udf": {}, "gl": {}}


def _lookups(docs, warnings, parallel=True):
    """Item master + per-warehouse stock, UoM / G/L / warehouse names, UDF labels.
    A failed lookup only adds a warning - the PO lines are still stored."""
    ctx = {"items": {}, "uom": {}, "uom_entry": {}, "gl": {}, "whs": {}, "udf": {}}
    if not settings.SAP_ENRICH:
        return ctx
    lines = [ln for d in docs for ln in d.get("DocumentLines") or []]
    codes = sorted({ln["ItemCode"] for ln in lines if ln.get("ItemCode")})
    accts = sorted({ln["AccountCode"] for ln in lines if ln.get("AccountCode")})

    with _ref_lock:
        if time.time() - _ref["at"] > settings.SAP_REFDATA_TTL:
            _ref.update(at=time.time(), loaded=set(), uom={}, uom_entry={}, whs={}, udf={}, gl={})
        loaded = set(_ref["loaded"])
        missing_gl = [a for a in accts if a not in _ref["gl"]]

    def items(c, b):
        q = {"$filter": " or ".join(f"ItemCode eq {_lit(x)}" for x in b)}
        if settings.SAP_ITEM_SELECT:
            q["$select"] = settings.SAP_ITEM_SELECT
        for m in _fetch_seq(c, "Items", q, key="ItemCode", limit=len(b)):
            ctx["items"][m["ItemCode"]] = m

    def uoms(c, _):
        rows = _fetch_seq(c, "UnitOfMeasurements", {"$select": "AbsEntry,Code,Name"})
        with _ref_lock:
            for u in rows:
                _ref["uom"][u.get("Code")] = u.get("Name")
                _ref["uom_entry"][u.get("AbsEntry")] = u.get("Name")
            _ref["loaded"].add("uom")

    def gls(c, b):
        flt = " or ".join(f"Code eq {_lit(x)}" for x in b)
        rows = _fetch_seq(c, "ChartOfAccounts", {"$select": "Code,Name", "$filter": flt}, limit=len(b))
        with _ref_lock:
            for x in b:
                _ref["gl"].setdefault(x, None)
            for a in rows:
                _ref["gl"][a["Code"]] = a.get("Name")

    def whs(c, _):
        rows = _fetch_seq(c, "Warehouses", {"$select": "WarehouseCode,WarehouseName"})
        with _ref_lock:
            for w in rows:
                _ref["whs"][w["WarehouseCode"]] = w.get("WarehouseName")
            _ref["loaded"].add("whs")

    def udf(c, _):
        rows = _fetch_seq(c, "UserFieldsMD", {"$filter": "TableName eq 'POR1'", "$select": "Name,Description"})
        with _ref_lock:
            for f in rows:
                _ref["udf"]["U_" + f["Name"]] = f.get("Description") or ""
            _ref["loaded"].add("udf")

    tasks = []                                       # (warning name, fn, job)
    if "uom" not in loaded:
        tasks.append(("UoM names", uoms, None))
    if "whs" not in loaded:
        tasks.append(("warehouse names", whs, None))
    if "udf" not in loaded:
        tasks.append(("field labels", udf, None))
    tasks += [("G/L names", gls, b) for b in _batches(missing_gl, settings.SAP_LOOKUP_BATCH)]
    tasks += [("item master / stock", items, b) for b in _batches(codes, settings.SAP_LOOKUP_BATCH)]

    def run(c, t):
        try:
            t[1](c, t[2])
            return None
        except SAPError as e:
            return f"{t[0]}: {e}"[:120]
    errs = _pmap(run, tasks) if parallel else [run(_main, t) for t in tasks]
    for e in dict.fromkeys(x for x in errs if x):
        warnings.append(e)
    with _ref_lock:
        ctx["uom"], ctx["uom_entry"], ctx["whs"], ctx["udf"] = (
            dict(_ref["uom"]), dict(_ref["uom_entry"]), dict(_ref["whs"]), dict(_ref["udf"]))
        ctx["gl"] = {k: v for k, v in _ref["gl"].items() if v}
    return ctx


def _line_data(ln, ctx):
    """Everything SAP gave for one line + looked-up extras (Item.*, Whse.*, UoM.Name ...)."""
    data = {k: v for k, v in ln.items() if v is not None and not (isinstance(v, (dict, list)) and not v)}
    code, wh = ln.get("ItemCode"), ln.get("WarehouseCode")
    m = ctx["items"].get(code)
    if m:
        for k, v in m.items():
            if v is not None and not isinstance(v, (dict, list)):
                data[f"Item.{k}"] = v
        for w in m.get("ItemWarehouseInfoCollection") or []:
            if w.get("WarehouseCode") == wh:            # stock of the row's own warehouse
                for k, v in w.items():
                    if v is not None and k != "WarehouseCode":
                        data[f"Whse.{k}"] = v
    uom = ctx["uom_entry"].get(ln.get("UoMEntry")) or ctx["uom"].get(ln.get("UoMCode")) or ln.get("MeasureUnit")
    if uom:
        data["UoM.Name"] = uom
    if ctx["gl"].get(ln.get("AccountCode")):
        data["GL.Name"] = ctx["gl"][ln["AccountCode"]]
    if ctx["whs"].get(wh):
        data["Warehouse.Name"] = ctx["whs"][wh]
    return data


_NUM = re.compile(r"(Quantity|Qty|Price|Total|Sum|Rate|Percent|Weight|Volume|InStock|Committed|Ordered|Amount|"
                  r"Discount|Cost|Length|Width|Height|Factor)$")


def _kind(key, v):
    if isinstance(v, (dict, list)):
        return "longtext"
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(T.*)?", v):
        return "date"
    if isinstance(v, (int, float)) and not isinstance(v, bool) and _NUM.search(key):
        return "num"
    return "text"


def _note_fields(seen, ln, data):
    """Remember every key SAP returned (even if null on this line) and one sample value."""
    for k, v in ln.items():
        if isinstance(v, (dict, list)) and not v:
            continue
        seen.setdefault(k, None)
    for k, v in data.items():
        if seen.get(k) is None:
            seen[k] = v


def _save_fields(seen, labels, replace=True):
    """replace=True (full sync): the field list is rebuilt from scratch.
    replace=False (incremental): only add keys not known yet - an incremental run sees few POs, so it
    must never drop fields it simply did not meet this time."""
    rows = [SAPField(scope="item", key=k[:120], udf=k.startswith("U_"),
                     label=(labels.get(k) or "")[:200] if k.startswith("U_") else "", kind=_kind(k, v))
            for k, v in seen.items()]
    if replace:
        SAPField.objects.filter(scope="item").delete()
        SAPField.objects.bulk_create(rows)
    else:
        SAPField.objects.bulk_create(rows, ignore_conflicts=True)


def _d(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _dec(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError):
        return None

def _status(doc):
    if doc.get("Cancelled") == "tYES":
        return "Cancelled"
    s = doc.get("DocumentStatus") or ""
    return {"bost_Open": "Open", "bost_Close": "Closed"}.get(s, s.replace("bost_", ""))

def _scalars(d, skip=()):
    return {k: v for k, v in d.items()
            if k not in skip and v is not None and not isinstance(v, (dict, list))}


_EMPTY_CTX = {"items": {}, "uom": {}, "uom_entry": {}, "gl": {}, "whs": {}, "udf": {}}
_PO_FIELDS = ["supplier", "supplier_code", "supplier_ref", "order_date", "delivery_due", "currency",
              "doc_status", "doc_total", "sap_data"]
_ITEM_FIELDS = ["item_code", "description", "quantity", "expected_model", "ean", "sap_data"]


def _po_values(doc, current_currency=""):
    posted = _d(doc.get("DocDate")) or timezone.localdate()
    total = doc.get("DocTotalFc") or doc.get("DocTotal")
    return {
        "supplier": (doc.get("CardName") or doc.get("CardCode") or "")[:120],
        "supplier_code": (doc.get("CardCode") or "")[:30],
        "supplier_ref": (doc.get("NumAtCard") or "")[:100],
        "order_date": posted,
        "delivery_due": _d(doc.get("DocDueDate")) or posted,
        "currency": (doc.get("DocCurrency") or current_currency or "")[:3],
        "doc_status": _status(doc),
        "doc_total": _dec(total) if total is not None else None,
        "sap_data": _scalars(doc, skip=("DocumentLines",)),
    }


def _item_values(ln, ctx, model_field, seen_fields=None):
    data = _line_data(ln, ctx)
    if seen_fields is not None:
        _note_fields(seen_fields, ln, data)
    return {
        "item_code": str(ln["ItemCode"])[:40],
        "description": (ln.get("ItemDescription") or "")[:200],
        "quantity": _dec(ln.get("Quantity")) or Decimal(0),
        "expected_model": str(ln.get(model_field) or ln["ItemCode"]).strip()[:60],
        "ean": (ln.get("BarCode") or "")[:40],
        "sap_data": data,
    }


def _apply(obj, vals):
    """Set the values on obj; True when anything actually changed."""
    changed = False
    for k, v in vals.items():
        if getattr(obj, k) != v:
            setattr(obj, k, v)
            changed = True
    return changed


def _upsert(doc, ctx=None, seen_fields=None):
    """Create/update ONE PO and its lines (used when a PO is opened). Returns (po, item_count)."""
    ctx = ctx or _EMPTY_CTX
    entry = doc["DocEntry"]
    po = PurchaseOrder.objects.filter(sap_doc_entry=entry).first()
    if po is None:
        num = str(doc.get("DocNum") or entry)
        if PurchaseOrder.objects.filter(po_number=num).exists():   # DocNum repeats across series
            num = f"{num}-{entry}"
        po = PurchaseOrder(po_number=num[:30], sap_doc_entry=entry)
    _apply(po, _po_values(doc, po.currency))
    po.synced_at = timezone.now()
    po.save()
    model_field = settings.SAP_MODEL_FIELD or "SupplierCatNum"
    existing = {i.sap_line_num: i for i in po.items.all() if i.sap_line_num is not None}
    seen = set()
    for idx, ln in enumerate(doc.get("DocumentLines") or []):
        if not ln.get("ItemCode"):
            continue                                   # text/service lines have no item
        num = ln.get("LineNum", idx)
        item = existing.get(num) or POItem(po=po, sap_line_num=num)
        _apply(item, _item_values(ln, ctx, model_field, seen_fields))
        item.save()
        seen.add(num)
    for num, item in existing.items():                 # removed in SAP -> drop unless scanned
        if num not in seen and not item.serial_number:
            item.delete()
    return po, len(seen)


def _in_chunks(ids, n=500):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _upsert_many(docs, ctx, seen_fields=None):
    """Bulk version of _upsert: a handful of queries per chunk of POs instead of several per PO/line,
    and rows that did not change are not written at all. Returns (po_count, item_count)."""
    if not docs:
        return 0, 0
    model_field = settings.SAP_MODEL_FIELD or "SupplierCatNum"
    entries = [d["DocEntry"] for d in docs]
    existing = {}
    for part in _in_chunks(entries):
        existing.update({p.sap_doc_entry: p for p in PurchaseOrder.objects.filter(sap_doc_entry__in=part)})
    taken = set(PurchaseOrder.objects.values_list("po_number", flat=True))
    new_pos, changed_pos = [], []
    for doc in docs:
        entry = doc["DocEntry"]
        po = existing.get(entry)
        if po is None:
            num = str(doc.get("DocNum") or entry)
            if num in taken:                            # DocNum repeats across series
                num = f"{num}-{entry}"
            num = num[:30]
            taken.add(num)
            po = PurchaseOrder(po_number=num, sap_doc_entry=entry)
            _apply(po, _po_values(doc, po.currency))
            new_pos.append(po)
            existing[entry] = po
        elif _apply(po, _po_values(doc, po.currency)):
            changed_pos.append(po)
    now = timezone.now()
    for po in new_pos:
        po.synced_at = now
    if new_pos:
        PurchaseOrder.objects.bulk_create(new_pos)
        if any(p.pk is None for p in new_pos):          # old SQLite does not return the new ids
            by_entry = {p.sap_doc_entry: p for p in PurchaseOrder.objects.filter(
                sap_doc_entry__in=[p.sap_doc_entry for p in new_pos])}
            for p in new_pos:
                p.pk = by_entry[p.sap_doc_entry].pk
    for po in changed_pos:
        po.synced_at = now
    if changed_pos:
        PurchaseOrder.objects.bulk_update(changed_pos, _PO_FIELDS + ["synced_at"], batch_size=100)
    touched = {p.pk for p in new_pos} | {p.pk for p in changed_pos}
    for part in _in_chunks([p.pk for p in existing.values() if p.pk not in touched]):
        PurchaseOrder.objects.filter(pk__in=part).update(synced_at=now)

    have = defaultdict(dict)
    new_ids = {x.pk for x in new_pos}
    for part in _in_chunks([p.pk for p in existing.values() if p.pk not in new_ids]):
        for i in POItem.objects.filter(po_id__in=part):
            if i.sap_line_num is not None:
                have[i.po_id][i.sap_line_num] = i
    new_items, changed_items, drop = [], [], []
    item_count = 0
    for doc in docs:
        po = existing[doc["DocEntry"]]
        cur = have.get(po.pk, {})
        seen = set()
        for idx, ln in enumerate(doc.get("DocumentLines") or []):
            if not ln.get("ItemCode"):
                continue                                # text/service lines have no item
            num = ln.get("LineNum", idx)
            vals = _item_values(ln, ctx, model_field, seen_fields)
            item = cur.get(num)
            if item is None:
                new_items.append(POItem(po=po, sap_line_num=num, **vals))
            elif _apply(item, vals):
                changed_items.append(item)
            seen.add(num)
        item_count += len(seen)
        drop += [i.pk for n, i in cur.items() if n not in seen and not i.serial_number]
    if new_items:
        POItem.objects.bulk_create(new_items, batch_size=200)
    if changed_items:
        POItem.objects.bulk_update(changed_items, _ITEM_FIELDS, batch_size=100)
    for part in _in_chunks(drop):
        POItem.objects.filter(pk__in=part).delete()
    return len(docs), item_count


def _state():
    return SyncState.objects.get_or_create(pk=1)[0]


def _plan(mode, st, now):
    """full | incremental. Incremental needs a previous full sync; a full one is also repeated every
    SAP_FULL_SYNC_HOURS so stock levels and other item-master data stay fresh."""
    if mode == "full" or not st.last_full_at or not st.cursor_date:
        return "full"
    hours = settings.SAP_FULL_SYNC_HOURS
    if mode == "auto" and hours > 0 and now - st.last_full_at > timedelta(hours=hours):
        return "full"
    return "incremental"


def sync_purchase_orders(purge_demo=False, progress=None, mode="full"):
    """mode: "full" (re-read everything), "incremental" (only POs changed in SAP since the last sync)
    or "auto" (incremental, with a full sync when one is due). Returns a summary dict."""
    if not configured():
        raise SAPError("SAP is not configured - set SAP_BASE_URL, SAP_COMPANY_DB, SAP_USER and SAP_PASSWORD.")
    started = timezone.now()
    t0 = time.monotonic()
    say = progress or (lambda m: None)
    st = _state()
    actual = _plan(mode, st, started)
    warnings = []
    try:
        docs = None
        if actual == "incremental":
            since = st.cursor_date - timedelta(days=max(settings.SAP_OVERLAP_DAYS, 0))
            say(f"Looking for POs changed in SAP since {since}...")
            try:
                docs = _fetch_pos(say, since=since)
            except SAPError as e:
                if " 400" not in f" {e}":
                    raise
                warnings.append("SAP rejected the UpdateDate filter - ran a full sync instead")
                actual = "full"
        if docs is None:
            say("Reading every purchase order from SAP...")
            docs = _fetch_pos(say)               # fetch before saving: a failure changes nothing
        SyncState.objects.filter(pk=1).update(mode=actual)
        say(f"Fetched {len(docs)} POs. Looking up item master / stock / names...")
        ctx = _lookups(docs, warnings)

        reconcile = actual == "full" or (
            settings.SAP_RECONCILE_MINUTES > 0 and
            (not st.last_reconcile_at or
             started - st.last_reconcile_at > timedelta(minutes=settings.SAP_RECONCILE_MINUTES)))
        entries = None
        if reconcile and actual == "incremental":
            say("Checking for POs removed in SAP...")
            entries = _fetch_entries()

        po_count = item_count = 0
        seen_fields = {}
        for n, chunk in enumerate(_batches(docs, 100), 1):
            with transaction.atomic():
                p, i = _upsert_many(chunk, ctx, seen_fields)
            po_count += p
            item_count += i
            say(f"Saved {min(n * 100, len(docs))} / {len(docs)} POs...")
        with transaction.atomic():
            if seen_fields:
                _save_fields(seen_fields, ctx["udf"], replace=(actual == "full"))
            if reconcile:
                live = {d["DocEntry"] for d in docs} if actual == "full" else entries
                have_sap = PurchaseOrder.objects.filter(sap_doc_entry__isnull=False)
                if not live and have_sap.exists():
                    warnings.append("SAP returned no POs at all - nothing was removed")
                else:
                    gone_ids = [pk for pk, e in have_sap.values_list("pk", "sap_doc_entry") if e not in live]
                    for part in _in_chunks(gone_ids):       # never delete a PO that has scanned items
                        PurchaseOrder.objects.filter(pk__in=part).exclude(items__serial_number__isnull=False).delete()
            if purge_demo:
                for po in PurchaseOrder.objects.filter(sap_doc_entry__isnull=True):
                    if not po.items.filter(serial_number__isnull=False).exists():
                        po.delete()
    except SAPError as e:
        SAPSyncLog.objects.create(started_at=started, finished_at=timezone.now(), ok=False,
                                  message=str(e)[:300], mode=actual)
        _prune_logs()
        raise
    fields = {"cursor_date": timezone.localdate(started)}
    if actual == "full":
        fields["last_full_at"] = started
    if reconcile:
        fields["last_reconcile_at"] = started
    SyncState.objects.filter(pk=1).update(**fields)
    secs = round(time.monotonic() - t0, 1)
    msg = f"{actual} sync, {secs}s"
    if warnings:
        msg += " | " + "; ".join(warnings)
    SAPSyncLog.objects.create(started_at=started, finished_at=timezone.now(), ok=True, po_count=po_count,
                              item_count=item_count, mode=actual, message=msg[:300])
    _prune_logs()
    return {"po_count": po_count, "item_count": item_count, "skipped": 0, "warnings": warnings,
            "mode": actual, "seconds": secs}


def _prune_logs(keep=500):
    old = list(SAPSyncLog.objects.order_by("-finished_at").values_list("pk", flat=True)[keep:])
    if old:
        SAPSyncLog.objects.filter(pk__in=old).delete()


def refresh_purchase_order(po):
    """Re-read ONE PO from SAP (used when a PO is opened)."""
    doc = _get(f"PurchaseOrders({po.sap_doc_entry})")
    ctx = _lookups([doc], [], parallel=False)
    with transaction.atomic():
        return _upsert(doc, ctx)[0]


def on_item_assigned(item):
    log.info("Assigned serial %s to %s", item.serial_number, item)
