"""What the main window loads in the background (see ui/db_worker.py).

At startup the products come first (one quick request) so the table can render; the
slower extras (trend history, the Change column's past prices, first prices, groups)
follow in a second signal. After a refresh, `load_extras` runs again on its own.
"""
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QObject, Signal

from core import datastore as repo
from services.trend import price_trend
from ui.change_cell import period_cutoffs
from ui.db_worker import db

TREND_DAYS = 7


def load_lists() -> dict:
    """Products, groups and cart: what the main table shows besides the extras.
    Groups / cart are left out if they fail, so the products still update."""
    lists = {"products": repo.list_products()}
    lists.update(_optional(groups=repo.group_memberships, cart=repo.cart_product_ids))
    return lists


def load_extras() -> dict:
    """trend_cache / period_prices / first_prices, for the Trend and Change columns.
    A long, read-only load: run it as a background job."""
    now = datetime.now(timezone.utc)

    def trends():
        history = repo.recent_history(now - timedelta(days=TREND_DAYS), db.checkpoint)
        return {pid: price_trend(points) for pid, points in history.items()}

    return _optional(trend_cache=trends,
                     period_prices=lambda: repo.prices_at(period_cutoffs(now)),
                     first_prices=repo.first_prices)


def load_trend(product_id):
    """One product's trend, from only its own history."""
    since = datetime.now(timezone.utc) - timedelta(days=TREND_DAYS)
    return price_trend((p.captured_at, p.price)
                       for p in repo.get_price_history(product_id, since))


def _optional(**loaders) -> dict:
    """Run each loader; one failing leaves its key out instead of stopping the rest."""
    loaded = {}
    for name, load in loaders.items():
        try:
            loaded[name] = load()
        except Exception:
            pass
        db.checkpoint()
    return loaded


class StartupLoadTask:
    class _Signals(QObject):
        products = Signal(object)  # list of products
        extras = Signal(object)    # dict from load_extras, plus groups / cart
        failed = Signal(str)       # the product list couldn't be loaded

    def __init__(self):
        self.signals = self._Signals()

    def run(self) -> None:
        try:
            products = repo.list_products()
        except Exception as exc:
            self._emit(self.signals.failed, str(exc))
            return
        self._emit(self.signals.products, products)
        extras = load_extras()
        extras.update(_optional(groups=repo.group_memberships, cart=repo.cart_product_ids))
        self._emit(self.signals.extras, extras)

    @staticmethod
    def _emit(signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass  # the window was closed (e.g. logout) before the load finished
