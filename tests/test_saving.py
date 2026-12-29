"""Saving scrape results from the main window, against a real (temp) SQLite database."""
import time
from types import SimpleNamespace

import pytest
from PySide6.QtTest import QTest

from core import repository as repo
from core.db import init_db
from core.scraping import ProductData
from ui.db_worker import db


def settle():
    """Wait until the worker is idle and its callbacks have been delivered."""
    done = []
    for background in (False, True, True):
        done.clear()
        db.run(lambda: 1, done.append, background=background)
        deadline = time.monotonic() + 5
        while not done:
            assert time.monotonic() < deadline
            QTest.qWait(5)


@pytest.fixture
def window(app, monkeypatch):
    init_db()
    for product in repo.list_products():
        repo.delete_product(product.id)
    from ui import main_window
    monkeypatch.setattr(main_window.MainWindow, "_check_updates", lambda *a, **k: None)
    monkeypatch.setattr(main_window.MainWindow, "_build_tray", lambda self: None)
    stamp = time.monotonic_ns()
    for i in range(4):
        repo.add_product(f"https://www.n11.com/{stamp}-{i}", f"P{i}", 100.0, "TL", "In stock")
    window = main_window.MainWindow()
    window.sent = []
    window._notifications = SimpleNamespace(notify=lambda *a: window.sent.append(a))
    while not window._loaded:
        QTest.qWait(5)
    yield window
    db.flush()
    window._really_quit = True
    window.close()


def scraped(price, name="P0"):
    return ProductData(url="u", name=name, price=price, currency="TL", stock="In stock")


def names(window):
    return [window.table.item(r, 4).text() for r in range(window.table.rowCount())]


def test_single_refresh_saves_price_history_and_row(window):
    pid = window._last_products[0].id
    window._single_active.add(pid)
    window._on_one_refreshed(pid, scraped(90.0))
    settle()
    stored = repo.get_product(pid)
    assert (stored.last_price, stored.prev_price) == (90.0, 100.0)
    assert [h.price for h in repo.get_price_history(pid)] == [100.0, 90.0]
    assert "90" in window.table.item(window._row_for_product[pid], 6).text()
    assert not window._single_active


def test_suspicious_jump_needs_a_second_scan(window):
    pid = window._last_products[0].id
    window._on_one_refreshed(pid, scraped(1000.0))
    settle()
    assert repo.get_product(pid).last_price == 100.0
    window._on_one_refreshed(pid, scraped(1010.0))
    settle()
    assert repo.get_product(pid).last_price == 1010.0


def start_batch(window):
    window._start_task = lambda *a, **k: None  # scrape results are fed in by hand
    window._run_refresh(snapshot=True, notify=True)
    return [p.id for p in window._last_products]


def test_batch_with_one_failure_finishes_and_reports(window):
    ids = start_batch(window)
    window._on_refreshed(ids[0], scraped(90.0))
    window._on_refreshed(ids[1], ProductData(url="u", error="boom"))
    window._on_refreshed(ids[2], scraped(100.0, "P2"))
    window._on_refreshed(ids[3], scraped(100.0, "P3"))
    settle()
    assert window._pending_refresh == 0
    assert repo.get_product(ids[1]).last_scrape_ok is False
    assert "1 change(s)" in window.statusBar().currentMessage()
    assert len(window.sent) == 2  # the change, and the 1-of-4 failure


def test_stop_keeps_what_was_fetched_and_ignores_the_batch(window):
    ids = start_batch(window)
    window._on_refreshed(ids[0], scraped(90.0))
    window._stop_refresh()  # before the save's callback could arrive
    settle()
    assert repo.get_product(ids[0]).last_price == 90.0
    assert window._pending_refresh == 0 and not window.sent
    assert "stopped — 1/4" in window.statusBar().currentMessage()
    assert window._product(ids[0]).last_price == 90.0


def test_move_shows_at_once_and_survives_an_older_reload(window):
    pid = window._last_products[0].id
    window.reload()  # reads the old order, delivered after the move below
    window._move(pid, 1)
    assert names(window)[:2] == ["P1", "P0"]
    settle()
    window._move(pid, 1)  # past P2; only these two rows are redrawn
    assert names(window) == ["P1", "P2", "P0", "P3"]
    assert [p.name for p in window._last_products] == names(window)
    assert window._row_for_product[pid] == 2
    window._move(pid, -1)
    settle()
    assert names(window)[:2] == ["P1", "P0"]
    assert [p.name for p in repo.list_products()][:2] == ["P1", "P0"]


def test_failed_save_is_announced_and_undone_on_screen(window, monkeypatch):
    def fail(_ids):
        raise RuntimeError("offline")

    monkeypatch.setattr(repo, "reorder_products", fail)
    window._move(window._last_products[0].id, 1)
    settle()
    assert "Couldn't save the new order" in window._db_error_box.text()
    assert names(window) == ["P0", "P1", "P2", "P3"]
    window._db_error_box.close()


def test_log_out_stops_refreshes_and_timers(window, monkeypatch):
    from ui import main_window
    monkeypatch.setattr(main_window.QMessageBox, "question",
                        lambda *a: main_window.QMessageBox.StandardButton.Yes)
    window._refresh_timer.start(100000)
    gen, pid = window._refresh_gen, window._last_products[0].id
    window._single_active.add(pid)
    window._logout()
    assert window.logout_requested and not window.isVisible()
    assert not window._refresh_timer.isActive() and not window._snapshot_timer.isActive()
    assert window._refresh_gen > gen and not window._is_refreshing()
