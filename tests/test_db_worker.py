"""The database worker: ordering, replacement, priorities and shutdown."""
import threading
import time

import pytest
from PySide6.QtCore import QObject, QTimer
from PySide6.QtTest import QTest
from shiboken6 import delete

from ui.db_worker import DbWorker


@pytest.fixture
def db(app):
    return DbWorker()


def wait_for(condition, ms=3000):
    deadline = time.monotonic() + ms / 1000
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        QTest.qWait(5)


def hold(db, background=False):
    """Occupy the worker until the returned event is set."""
    release, started = threading.Event(), threading.Event()
    db.run(lambda: (started.set(), release.wait(3)), background=background)
    assert started.wait(3)
    return release


def test_jobs_and_callbacks_keep_their_order(db):
    ran, delivered, threads = [], [], set()

    def job(i):
        ran.append(i)
        threads.add(threading.current_thread())
        return i

    for i in range(50):
        db.run(lambda i=i: job(i), delivered.append)
    wait_for(lambda: len(delivered) == 50)
    assert ran == delivered == list(range(50))
    assert len(threads) == 1 and threading.main_thread() not in threads


def test_newer_job_with_same_key_replaces_older(db):
    release = hold(db)
    ran, delivered = [], []
    for i in range(5):
        db.run(lambda i=i: ran.append(i) or i, delivered.append, key="reload")
    assert db.is_pending("reload")
    release.set()
    wait_for(lambda: delivered)
    assert ran == delivered == [4]
    assert not db.is_pending("reload")


def test_result_of_a_replaced_running_job_is_dropped(db):
    started, release, delivered = threading.Event(), threading.Event(), []
    db.run(lambda: (started.set(), release.wait(3), "old")[2], delivered.append, key="k")
    assert started.wait(3)
    db.run(lambda: "new", delivered.append, key="k")
    release.set()
    wait_for(lambda: delivered)
    QTest.qWait(30)
    assert delivered == ["new"]


def test_normal_jobs_go_first_at_a_background_checkpoint(db):
    order, started, go = [], threading.Event(), threading.Event()

    def long_load():
        started.set()
        go.wait(3)
        order.append("page 1")
        db.checkpoint()
        order.append("page 2")

    done = []
    db.run(long_load, lambda _r: done.append(1), background=True)
    assert started.wait(3)
    db.run(lambda: order.append("click 1"))
    db.run(lambda: order.append("click 2"))
    go.set()
    wait_for(lambda: done)
    assert order == ["page 1", "click 1", "click 2", "page 2"]


def test_a_normal_job_is_never_overtaken(db):
    order, started, go, done = [], threading.Event(), threading.Event(), []

    def reload():
        started.set()
        go.wait(3)
        db.checkpoint()
        order.append("reload")

    db.run(reload)
    assert started.wait(3)
    db.run(lambda: order.append("write"), done.append)
    go.set()
    wait_for(lambda: done)
    assert order == ["reload", "write"]


def test_failures_are_reported_and_the_worker_survives(db):
    failed, errors, done = [], [], []
    db.failed.connect(lambda what, exc: failed.append((what, str(exc))))
    db.run(lambda: 1 / 0, done.append, what="save it")
    db.run(lambda: 1 / 0, done.append, errors.append)
    db.run(lambda: "ok", done.append)
    wait_for(lambda: done)
    assert failed == [("save it", "division by zero")]
    assert len(errors) == 1 and done == ["ok"]


def test_callback_is_dropped_when_its_owner_is_gone(db):
    owner, delivered = QObject(), []
    release = hold(db)
    db.run(lambda: 1, lambda _r: delivered.append("dead"), owner=owner)
    db.run(lambda: 2, delivered.append)
    delete(owner)
    release.set()
    wait_for(lambda: delivered)
    assert delivered == [2]


def test_flush_finishes_writes_and_drops_background_loads(db):
    written, loaded, called, started = [], [], [], threading.Event()

    def load():
        started.set()
        for page in range(1000):
            time.sleep(0.005)
            db.checkpoint()
        loaded.append("all")

    db.run(load, background=True)
    db.run(lambda: loaded.append("queued"), background=True)
    assert started.wait(3)
    for i in range(3):
        db.run(lambda i=i: (time.sleep(0.01), written.append(i)), called.append)
    assert db.flush(timeout=3)
    QTest.qWait(30)
    assert written == [0, 1, 2] and not loaded and not called
    db.run(lambda: "again", called.append)  # usable after a log out
    wait_for(lambda: called)
    assert called == ["again"]


def test_flush_gives_up_after_its_timeout(db):
    release = hold(db)
    assert not db.flush(timeout=0.05)
    release.set()


def test_detach_returns_at_once_and_writes_still_finish(db):
    ran, callbacks = [], []
    release = hold(db)
    db.run(lambda: ran.append("write"), callbacks.append, key="k")
    db.run(lambda: ran.append("load"), callbacks.append, background=True)
    started = time.monotonic()
    db.detach()
    assert time.monotonic() - started < 0.5 and not db.is_pending("k")
    after = []
    db.run(lambda: ran.append("later"), after.append, key="k")
    release.set()
    wait_for(lambda: after)
    assert ran == ["write", "later"] and not callbacks


def test_detach_drops_writes_that_are_too_late(db):
    ran, after = [], []
    release = hold(db)
    db.run(lambda: ran.append("write"))
    db.detach(timeout=0.05)
    db.run(lambda: ran.append("later"), after.append)
    time.sleep(0.1)
    release.set()
    wait_for(lambda: after)
    assert ran == ["later"]


def test_drain_finishes_writes_and_keeps_handling_events(db):
    ran, callbacks, events = [], [], []
    db.run(lambda: (time.sleep(0.2), ran.append("write")), callbacks.append)
    QTimer.singleShot(50, lambda: events.append(list(ran)))
    assert db.drain(3)
    assert ran and events == [[]] and not callbacks


def test_drain_gives_up_after_its_timeout(db):
    release = hold(db)
    assert not db.drain(0.05)
    release.set()
