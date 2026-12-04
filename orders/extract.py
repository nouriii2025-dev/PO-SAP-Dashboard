"""Turn a scanned product URL (e.g. https://productpass.wika.com/?s=3H0045MUKIU) into a serial + model number.

Order of preference:
  serial: query string (?s= / sn= / serial= ...), then structured data / "Serial number: X" text on the page
  model : labelled fields on the page (Model number, Item number, Part no., Order code, Type ...), then - as a
          fallback - any text on the page that equals a model / item code / EAN of a pending PO item (`wanted`).

The caller matches the returned model candidates against the SAP data; nothing here touches the database.
"""
import html
import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urljoin, urlparse

import requests
from django.conf import settings

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 4

SERIAL_PARAMS = {"s", "sn", "ser", "sno", "serial", "serialno", "serialnum", "serialnumber"}
# label (normalised: lowercase letters/digits only) -> kind. Order inside MODEL_LABELS = priority.
SERIAL_LABELS = {"serialnumber", "serialno", "serialnum", "serial", "sn", "snr", "serialnr"}
MODEL_LABELS = ["modelnumber", "modelno", "modelnum", "model", "modelname", "mn", "partnumber", "partno", "pn",
                "itemnumber", "itemno", "itemcode", "ordercode", "orderno", "ordernumber", "articlenumber",
                "articleno", "productnumber", "mfrno", "manufacturerpartnumber", "type", "producttype"]
_MODEL_RANK = {k: i for i, k in enumerate(MODEL_LABELS)}


class ExtractError(Exception):
    """Message is safe to show to the person scanning."""


def _lab(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def _norm(v):
    return re.sub(r"[^A-Z0-9]", "", str(v).upper())


# ---------------------------------------------------------------- safe fetching
def _check_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ExtractError("The scanned code is not a web address.")
    allowed = [h.strip().lower() for h in getattr(settings, "SCAN_URL_ALLOWED_HOSTS", "").split(",") if h.strip()]
    host = p.hostname.lower()
    if allowed and not any(host == a or host.endswith("." + a) for a in allowed):
        raise ExtractError(f"{host} is not an allowed product-page site.")
    if not getattr(settings, "SCAN_URL_ALLOW_PRIVATE", False):      # QR codes are untrusted input: no internal hosts (SAP etc.)
        try:
            infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
        except OSError:
            raise ExtractError(f"Couldn’t look up {host}.")
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                raise ExtractError("That address points to an internal network and is blocked.")
    return p


def fetch_page(url):
    """GET with redirect-by-redirect validation, a timeout and a size cap. Returns (final_url, text)."""
    headers = {"User-Agent": "Mozilla/5.0 (PO-Dashboard scanner)", "Accept": "text/html,application/json;q=0.9,*/*;q=0.5"}
    for _ in range(MAX_REDIRECTS + 1):
        _check_url(url)
        try:
            r = requests.get(url, headers=headers, timeout=getattr(settings, "SCAN_URL_TIMEOUT", 10),
                             allow_redirects=False, stream=True)
        except requests.RequestException:
            raise ExtractError("Couldn’t open the product page (network error or timeout).")
        if r.is_redirect and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"]); r.close(); continue
        if r.status_code >= 400:
            r.close(); raise ExtractError(f"The product page returned an error (HTTP {r.status_code}).")
        raw = b""
        for chunk in r.iter_content(65536):
            raw += chunk
            if len(raw) > MAX_BYTES:
                break
        r.close()
        return url, raw.decode(r.encoding or "utf-8", errors="replace")
    raise ExtractError("The product page redirected too many times.")


# ---------------------------------------------------------------- parsing
class _Text(HTMLParser):
    """HTML -> list of text lines (block elements break lines) + JSON script blobs."""
    BLOCK = {"p", "div", "tr", "li", "br", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "ul", "ol", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.cur, self.skip, self.blobs, self._blob = [], [], 0, [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            t = (a.get("type") or "").lower()
            if "json" in t or a.get("id") == "__NEXT_DATA__":
                self._blob = []
            else:
                self.skip += 1
        elif tag == "style":
            self.skip += 1
        elif tag in self.BLOCK:
            self._flush()
        if tag == "meta" and a.get("content") and (a.get("name") or a.get("property")):
            self.lines.append(f'{a.get("name") or a.get("property")}: {a["content"]}')

    def handle_endtag(self, tag):
        if tag == "script":
            if self._blob is not None:
                self.blobs.append("".join(self._blob)); self._blob = None
            elif self.skip:
                self.skip -= 1
        elif tag == "style" and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self._flush()

    def handle_data(self, data):
        if self._blob is not None:
            self._blob.append(data)
        elif not self.skip:
            self.cur.append(data)

    def _flush(self):
        t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        if t:
            self.lines.append(t)
        self.cur = []

    def close(self):
        super().close(); self._flush()


def _walk(o, out, key=""):
    """Collect (key, scalar) pairs from any JSON structure, including {"label": "...", "value": "..."} items."""
    if isinstance(o, dict):
        low = {str(k).lower(): v for k, v in o.items()}
        lab = next((low[k] for k in ("label", "name", "title", "key", "property", "propertyname") if isinstance(low.get(k), str)), None)
        val = next((low[k] for k in ("value", "val", "text", "content", "propertyvalue") if isinstance(low.get(k), (str, int, float))), None)
        if lab and val is not None and len(o) <= 6:
            out.append((lab, str(val)))
        for k, v in o.items():
            _walk(v, out, str(k))
    elif isinstance(o, list):
        for v in o:
            _walk(v, out, key)
    elif isinstance(o, (str, int, float)) and not isinstance(o, bool) and key:
        out.append((key, str(o)))


_LINE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 ./#_\-]{0,40}?)\s*[:=]\s*(\S.*)$")


def parse_page(text, wanted=None):
    """-> {"serial": str|None, "models": [..], "details": {label: value}, "hits": [..]}"""
    p = _Text()
    try:
        p.feed(text); p.close()
    except Exception:
        pass
    pairs = []
    for b in p.blobs:                                   # structured data first
        try:
            _walk(json.loads(b), pairs)
        except ValueError:
            pass
    if not p.lines and not pairs and text.lstrip()[:1] in "{[":    # the URL itself returned JSON
        try:
            _walk(json.loads(text), pairs)
        except ValueError:
            pass
    lines = p.lines
    for i, ln in enumerate(lines):                      # "Serial number: X"  or  "Serial number" / "X" on the next line
        m = _LINE.match(ln)
        if m:
            pairs.append((m.group(1), m.group(2).strip()))
        elif i + 1 < len(lines) and len(ln) <= 40 and (_lab(ln) in SERIAL_LABELS or _lab(ln) in _MODEL_RANK):
            pairs.append((ln, lines[i + 1]))
    details, serial, models = {}, None, []
    for k, v in pairs:
        v = html.unescape(str(v)).strip()
        if not v or len(v) > 80:
            continue
        details.setdefault(str(k).strip(), v)
        lk = _lab(k)
        if lk in SERIAL_LABELS and not serial:
            serial = v
        elif lk in _MODEL_RANK:
            models.append((_MODEL_RANK[lk], v))
    models = list(dict.fromkeys(v for _, v in sorted(models, key=lambda x: x[0])))
    hits = []
    if wanted:                                          # fallback: any page text equal to a pending item's model/code/EAN
        toks = set()
        for ln in lines:
            toks.add(_norm(ln))
            toks.update(_norm(t) for t in re.split(r"[\s,;|()/]+", ln) if t)
        toks.update(_norm(v) for _, v in pairs)
        hits = [raw for n, raw in wanted.items() if n in toks]
    return {"serial": serial, "models": models, "details": details, "hits": hits}


def serial_from_url(url):
    for k, v in parse_qsl(urlparse(url).query, keep_blank_values=False):
        if _lab(k) in SERIAL_PARAMS and v.strip():
            return v.strip()
    return None


def extract(url, wanted=None):
    """Fetch `url` and return {"url", "serial", "models", "details"}.
    wanted: {normalised key: raw key} of the model / item code / EAN values the caller can match (see parse_page)."""
    url = url.strip()
    _check_url(url)
    final, text = fetch_page(url)
    info = parse_page(text, wanted)
    serial = serial_from_url(url) or serial_from_url(final) or info["serial"]
    models = list(dict.fromkeys(info["models"] + info["hits"]))
    return {"url": final, "serial": serial, "models": models, "details": info["details"]}
