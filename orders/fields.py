"""Which SAP fields the dashboard shows - the ONE place to add/remove a column.

Each column: key (used by the API/UI), label, sap (SAP field names, first non-empty wins),
type (text|date|money|num|longtext), attr (model column, if any), default (visible by default),
sortable (server-side sort; model columns only).
Anything SAP returns that is not listed here is still stored and appears under
"All SAP header fields" in the PO detail (this is where UDFs such as U_xxx show up).
"""
from datetime import date, datetime
from decimal import Decimal
import json
import re

def C(key, label, sap=(), type="text", attr=None, default=False, sortable=False, labels=(), req=False):
    """labels: the caption SAP shows for a user-defined field (matched against SAP's field labels at sync).
    req: one of the requested PO-line columns."""
    return {"key": key, "label": label, "sap": tuple(sap), "type": type, "attr": attr,
            "default": default or req, "sortable": sortable, "labels": tuple(labels),
            "group": "req" if req else "std"}


HEADER = [
    C("po_number", "PO number", ["DocNum"], attr="po_number", default=True, sortable=True),
    C("supplier", "Supplier", ["CardName"], attr="supplier", default=True, sortable=True),
    C("supplier_code", "Supplier code", ["CardCode"], attr="supplier_code", sortable=True),
    C("supplier_ref", "Supplier ref. no.", ["NumAtCard"], attr="supplier_ref", default=True, sortable=True),
    C("order_date", "Posting date", ["DocDate"], "date", "order_date", True, True),
    C("delivery_due", "Delivery date", ["DocDueDate"], "date", "delivery_due", True, True),
    C("tax_date", "Document date", ["TaxDate"], "date"),
    C("doc_status", "SAP status", ["DocumentStatus"], attr="doc_status", default=True, sortable=True),
    C("doc_total", "Total", ["DocTotalFc", "DocTotal"], "money", "doc_total", True, True),
    C("vat_sum", "Tax amount", ["VatSumFc", "VatSum"], "money"),
    C("discount_percent", "Discount %", ["DiscountPercent"], "num"),
    C("currency", "Currency", ["DocCurrency"], attr="currency"),
    C("doc_rate", "Exchange rate", ["DocRate"], "num"),
    C("payment_terms", "Payment terms (code)", ["PaymentGroupCode"]),
    C("payment_method", "Payment method", ["PaymentMethod"]),
    C("buyer", "Buyer (employee code)", ["SalesPersonCode"]),
    C("owner", "Document owner (code)", ["DocumentsOwner"]),
    C("contact_person", "Contact person (code)", ["ContactPersonCode"]),
    C("series", "Series", ["Series"]),
    C("doc_type", "Document type", ["DocType"]),
    C("transport", "Shipping type (code)", ["TransportationCode"]),
    C("project", "Project", ["Project"]),
    C("reference1", "Reference 1", ["Reference1"]),
    C("reference2", "Reference 2", ["Reference2"]),
    C("confirmed", "Confirmed", ["Confirmed"]),
    C("cancelled", "Cancelled", ["Cancelled"]),
    C("created", "Created in SAP", ["CreationDate"], "date"),
    C("updated", "Last updated in SAP", ["UpdateDate"], "date"),
    C("doc_entry", "SAP DocEntry", ["DocEntry"], "num", "sap_doc_entry"),
    C("bill_to", "Bill to", ["Address"], "longtext"),
    C("ship_to", "Ship to", ["Address2"], "longtext"),
    C("comments", "Remarks", ["Comments"], "longtext"),
    C("journal_memo", "Journal remark", ["JournalMemo"], "longtext"),
]

ITEM = [
    C("line_num", "Row", ["LineNum"], "num", "sap_line_num"),
    C("item_code", "Item no.", ["ItemCode"], attr="item_code", req=True),
    C("description", "Item description", ["ItemDescription"], attr="description", req=True),
    C("model_name", "Model name", ["U_ModelName", "U_Model_Name", "U_Model"], labels=["Model Name"], req=True),
    C("model_in_layout", "Model in layout", ["U_ModelInLayout", "U_Model_in_Layout"], labels=["Model in Layout"], req=True),
    C("make_in_layout", "Make in layout", ["U_MakeInLayout", "U_Make_in_Layout"], labels=["Make in Layout"], req=True),
    C("param1", "Parameter 1 value", ["U_Parameter1Value", "U_Param1Value", "U_Parameter1"], labels=["Parameter 1 Value"], req=True),
    C("param2", "Parameter 2 value", ["U_Parameter2Value", "U_Param2Value", "U_Parameter2"], labels=["Parameter 2 Value"], req=True),
    C("mfr_no", "Mfr no.", ["MfrCatNo", "MfrNo", "SupplierCatNum"], labels=["Mfr No.", "Mfr Catalog No."], req=True),
    C("quantity", "Quantity", ["Quantity"], "num", "quantity", req=True),
    C("uom", "UoM name", ["UoM.Name", "UoMCode", "MeasureUnit"], req=True),
    C("unit_price", "Unit price", ["Price"], "money", req=True),
    C("line_discount", "Discount %", ["DiscountPercent"], "num", req=True),
    C("tax_code", "Tax code", ["VatGroup", "TaxCode"], req=True),
    C("warehouse", "Whse", ["WarehouseCode"], req=True),
    C("ship_date", "Del. date", ["ShipDate", "RequiredDate"], "date", req=True),
    C("gl_account", "G/L account", ["AccountCode"], req=True),
    C("in_stock", "In stock", ["Whse.InStock"], "num", req=True),
    C("committed", "Committed", ["Whse.Committed"], "num", req=True),
    C("line_total_lc", "Total (LC)", ["LineTotal"], "num", req=True),
    C("ordered", "Ordered", ["Whse.Ordered"], "num", req=True),
    C("item_details", "Item details", ["ItemDetails", "U_ItemDetails"], "longtext", labels=["Item Details"], req=True),
    C("hsn", "HSN", ["HSNEntry", "SACEntry", "U_HSN", "U_HSNCode"], labels=["HSN", "HSN Code"], req=True),
    C("delivery_process", "Delivery process", ["U_DeliveryProcess"], labels=["Delivery Process"], req=True),
    C("expected_model", "Expected model", [], attr="expected_model", default=True),
    C("supplier_cat_num", "Supplier catalog no.", ["SupplierCatNum"]),
    C("open_qty", "Open qty", ["RemainingOpenQuantity"], "num"),
    C("line_total", "Row total", ["RowTotalFC", "LineTotal"], "money"),
    C("line_currency", "Currency", ["Currency"]),
    C("gl_name", "G/L account name", ["GL.Name"]),
    C("whs_name", "Warehouse name", ["Warehouse.Name"]),
    C("line_status", "SAP row status", ["LineStatus"]),
    C("barcode", "Barcode (EAN)", ["BarCode"], attr="ean"),
    C("free_text", "Free text", ["FreeText"], "longtext"),
    C("project_code", "Project", ["ProjectCode"]),
    C("base_entry", "Base document", ["BaseEntry"], "num"),
]

ENUMS = {"bost_Open": "Open", "bost_Close": "Closed", "bost_Paid": "Paid", "bost_Delivered": "Delivered",
         "tYES": "Yes", "tNO": "No", "dDocument_Items": "Items", "dDocument_Service": "Service"}


def clean(v):
    if v is None:
        return ""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, str):
        return ENUMS.get(v, v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return v


def _pick(data, keys, numeric):
    for n, k in enumerate(keys):
        v = data.get(k)
        if v in (None, ""):
            continue
        if numeric and v == 0 and n < len(keys) - 1:
            continue                      # e.g. DocTotalFc is 0 on local-currency POs -> use DocTotal
        return v
    return None


def values(obj, spec):
    """{column key: display value} for a PurchaseOrder / POItem."""
    data = obj.sap_data or {}
    out = {}
    for c in spec:
        v = getattr(obj, c["attr"], None) if c["attr"] else None
        if v in (None, ""):
            v = _pick(data, c["sap"], c["type"] in ("money", "num"))
        out[c["key"]] = clean(v)
    return out


def extras(data, spec):
    """Scalar SAP fields that no column shows (incl. user-defined U_ fields)."""
    used = {k for c in spec for k in c["sap"]}
    return [{"key": k, "value": clean(v)} for k, v in sorted((data or {}).items())
            if k not in used and v not in (None, "") and not isinstance(v, (dict, list))]


def pretty(key):
    """U_ModelName -> Model Name; Item.ItemsGroupCode -> Item master - Items Group Code."""
    pre = ""
    if key.startswith("Item."):
        pre, key = "Item master - ", key[5:]
    elif key.startswith("Whse."):
        pre, key = "Warehouse - ", key[5:]
    key = re.sub(r"^U_", "", key)
    return pre + re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", key).strip()


def item_spec():
    """Static ITEM columns (requested first) + one column per other field SAP returned."""
    from .models import SAPField
    rows = list(SAPField.objects.filter(scope="item"))
    seen = {r.key for r in rows}
    udf = {}
    for r in rows:
        if r.udf and r.label:
            udf.setdefault(r.label.casefold(), []).append(r.key)
    spec, used = [], set()
    for c in ITEM:
        cands = tuple(k for l in c["labels"] for k in udf.get(l.casefold(), [])) + c["sap"]
        src = next((k for k in cands if k in seen), None)
        spec.append(dict(c, sap=cands, src=src, avail=bool(c["attr"]) or not seen or src is not None))
        used.update(cands)
    spec.sort(key=lambda c: c["group"] != "req")                 # requested columns first
    for r in sorted(rows, key=lambda r: (r.label or pretty(r.key)).casefold()):
        if r.key in used:
            continue
        c = C("x:" + r.key, r.label or pretty(r.key), [r.key], r.kind)
        c["group"] = "master" if r.key.startswith("Item.") else "other"
        spec.append(dict(c, src=r.key, avail=True))
    return spec


def schema(item_cols=None):
    pub = lambda spec, extra=(): [{k: c.get(k) for k in ("key", "label", "type", "default", "sortable") + tuple(extra)}
                                  for c in spec]
    return {"list": pub(HEADER), "items": pub(item_cols or item_spec(), ("group", "avail"))}
