import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
_env = BASE_DIR / ".env"
if _env.exists():
    for _line in _env.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "orders",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages"]},
}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3",
                         "OPTIONS": {"timeout": 30}}}
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Dubai"
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SAP_BASE_URL = os.environ.get("SAP_BASE_URL", "")
SAP_API_VERSION = os.environ.get("SAP_API_VERSION", "v2")
SAP_COMPANY_DB = os.environ.get("SAP_COMPANY_DB", "")
SAP_USER = os.environ.get("SAP_USER", "")
SAP_PASSWORD = os.environ.get("SAP_PASSWORD", "")
_verify = os.environ.get("SAP_VERIFY_SSL", "1")
SAP_VERIFY_SSL = False if _verify == "0" else True if _verify == "1" else _verify
SAP_MODEL_FIELD = os.environ.get("SAP_MODEL_FIELD", "SupplierCatNum")

SAP_PO_FILTER = os.environ.get("SAP_PO_FILTER", "")   # blank = every PO: open, closed, cancelled
SAP_PAGE_SIZE = int(os.environ.get("SAP_PAGE_SIZE", "100"))
SAP_TIMEOUT = int(os.environ.get("SAP_TIMEOUT", "30"))
PO_PAGE_SIZE = int(os.environ.get("PO_PAGE_SIZE", "25"))   # dashboard rows per page (default)

SAP_ENRICH = os.environ.get("SAP_ENRICH", "1") != "0"        # 0 = skip item-master / stock / name lookups
SAP_LOOKUP_BATCH = int(os.environ.get("SAP_LOOKUP_BATCH", "20"))   # item codes per Items request


# ---- SAP sync performance / automatic background sync ----
SAP_SYNC_WORKERS = max(1, int(os.environ.get("SAP_SYNC_WORKERS", "3")))          # parallel Service Layer sessions
SAP_AUTO_SYNC = os.environ.get("SAP_AUTO_SYNC", "1") != "0"                      # 0 = no background sync
SAP_SYNC_INTERVAL = max(15, int(os.environ.get("SAP_SYNC_INTERVAL", "120")))     # seconds between automatic syncs
SAP_FULL_SYNC_HOURS = float(os.environ.get("SAP_FULL_SYNC_HOURS", "24"))          # full re-read (refreshes stock etc.)
SAP_RECONCILE_MINUTES = int(os.environ.get("SAP_RECONCILE_MINUTES", "60"))        # check for POs removed in SAP
SAP_OVERLAP_DAYS = int(os.environ.get("SAP_OVERLAP_DAYS", "2"))                  # incremental safety margin
SAP_REFDATA_TTL = int(os.environ.get("SAP_REFDATA_TTL", "21600"))                # UoM / warehouse / label cache (s)
SAP_ITEM_SELECT = os.environ.get("SAP_ITEM_SELECT", "")                          # optional $select for Items
SAP_LOCK_STALE_SECONDS = int(os.environ.get("SAP_LOCK_STALE_SECONDS", "600"))

# Scanned product-page URLs (QR codes). The server opens the page to read serial + model number.
SCAN_URL_ALLOWED_HOSTS = os.environ.get("SCAN_URL_ALLOWED_HOSTS", "")      # e.g. "productpass.wika.com" (blank = any public site)
SCAN_URL_TIMEOUT = int(os.environ.get("SCAN_URL_TIMEOUT", "10"))
SCAN_URL_ALLOW_PRIVATE = os.environ.get("SCAN_URL_ALLOW_PRIVATE", "0") == "1"   # keep 0: blocks internal addresses (SAP etc.)
