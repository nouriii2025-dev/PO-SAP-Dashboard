import logging, os, sys, threading
from datetime import timedelta
from django.conf import settings
from django.db import close_old_connections, connection
from django.db.models import Q
from django.utils import timezone
from . import sap
from .models import SyncState

log = logging.getLogger(__name__)
_start_lock = threading.Lock()
_started = False
_SKIP_COMMANDS = {"migrate", "makemigrations", "collectstatic", "shell", "test", "check", "createsuperuser",
                  "sync_sap", "seed_demo", "reset_simulated", "sap_fields", "showmigrations", "dbshell", "scan_probe"}


def _state():
    return SyncState.objects.get_or_create(pk=1)[0]


def is_running(st=None):
    st = st or SyncState.objects.filter(pk=1).first()
    if not st or not st.running or not st.heartbeat:
        return False
    return timezone.now() - st.heartbeat < timedelta(seconds=settings.SAP_LOCK_STALE_SECONDS)


def acquire(mode, trigger):
    """Atomically take the sync lock. A lock with a stale heartbeat (crashed process) is taken over."""
    _state()
    now = timezone.now()
    stale = now - timedelta(seconds=settings.SAP_LOCK_STALE_SECONDS)
    n = (SyncState.objects.filter(pk=1)
         .filter(Q(running=False) | Q(heartbeat__isnull=True) | Q(heartbeat__lt=stale))
         .update(running=True, heartbeat=now, started_at=now, mode=mode, trigger=trigger, progress="Starting…"))
    return n == 1


def release():
    SyncState.objects.filter(pk=1).update(running=False, progress="")


def _beat(msg):
    SyncState.objects.filter(pk=1).update(heartbeat=timezone.now(), progress=str(msg).strip()[:200])


def run_sync(mode="auto", trigger="auto", purge_demo=False, progress=None, locked=False):
    """One sync under the lock. Returns the summary, or None if another sync is running."""
    if not locked and not acquire(mode, trigger):
        return None
    try:
        def cb(m):
            _beat(m)
            if progress:
                progress(m)
        return sap.sync_purchase_orders(purge_demo=purge_demo, progress=cb, mode=mode)
    finally:
        release()


def trigger(full=False):
    """'Sync now' button: start a sync in the background. False if one is already running."""
    mode = "full" if full else "incremental"
    if not acquire(mode, "manual"):
        return False

    def work():
        try:
            run_sync(mode, "manual", locked=True)
        except sap.SAPError as e:
            log.warning("Manual SAP sync failed: %s", e)
        except Exception:
            log.exception("Manual SAP sync crashed")
        finally:
            connection.close()
    threading.Thread(target=work, name="sap-manual-sync", daemon=True).start()
    return True


def _loop():
    stop = threading.Event()
    stop.wait(5)                                   # let the server finish starting
    fails = 0
    while True:
        try:
            close_old_connections()
            if sap.configured():
                try:
                    r = run_sync("auto", "auto")
                    if r:
                        fails = 0
                        log.info("SAP auto sync (%s): %s POs, %s items in %ss",
                                 r["mode"], r["po_count"], r["item_count"], r["seconds"])
                except sap.SAPError as e:
                    fails += 1
                    log.warning("SAP auto sync failed (%s): %s", fails, e)
        except Exception:
            fails += 1
            log.exception("SAP auto sync crashed")
        finally:
            connection.close()
        stop.wait(settings.SAP_SYNC_INTERVAL * min(2 ** min(fails, 3), 5) if fails else settings.SAP_SYNC_INTERVAL)


def start():
    """Called once per process from OrdersConfig.ready()."""
    global _started
    if not settings.SAP_AUTO_SYNC:
        return
    argv = sys.argv
    if any(a in _SKIP_COMMANDS for a in argv[1:3]):
        return                                     # management commands other than runserver
    if len(argv) > 1 and argv[1] == "runserver" and "--noreload" not in argv and os.environ.get("RUN_MAIN") != "true":
        return                                     # the autoreloader's parent process
    with _start_lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="sap-auto-sync", daemon=True).start()
    log.info("SAP auto sync started (every %ss)", settings.SAP_SYNC_INTERVAL)