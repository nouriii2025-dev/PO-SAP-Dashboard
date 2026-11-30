from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _sqlite_pragmas(sender, connection, **kwargs):
    """WAL lets the dashboard keep reading/scanning while the background sync writes."""
    if connection.vendor == "sqlite":
        cur = connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA busy_timeout=30000;")


class OrdersConfig(AppConfig):
    name = "orders"

    def ready(self):
        connection_created.connect(_sqlite_pragmas)
        from . import autosync
        autosync.start()