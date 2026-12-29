"""Signing in and account changes run in the background (Supabase is faked)."""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from core.cloud import auth, auto_login, session_store
from ui.db_worker import db, web
from ui.login_dialog import LoginDialog
from ui.reset_password_dialog import ResetPasswordDialog
from ui.settings_dialog import SettingsDialog


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        QTest.qWait(5)


class Server:
    """Stands in for `auth`: records calls and answers only once `release` is set."""

    def __init__(self):
        self.calls, self.threads = [], set()
        self.release = threading.Event()
        self.error = None

    def call(self, name):
        def fake(*args, **kwargs):
            self.calls.append((name, *args, *kwargs.values()))
            self.threads.add(threading.current_thread().name)
            assert self.release.wait(5)
            if self.error:
                raise self.error
        return fake


@pytest.fixture
def server(app, monkeypatch):
    server = Server()
    for name in ("sign_in", "sign_up", "send_password_reset", "verify_recovery_otp",
                 "update_password", "update_profile", "update_email"):
        monkeypatch.setattr(auth, name, server.call(name))
    monkeypatch.setattr(auth, "current_refresh_token", lambda: "token")
    yield server
    server.release.set()
    db.flush()


@pytest.fixture
def boxes(monkeypatch):
    shown = []
    for kind in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, kind,
                            lambda parent, title, text, k=kind: shown.append((k, title, parent)))
    return shown


@pytest.fixture
def saved(monkeypatch):
    saved = []
    monkeypatch.setattr(session_store, "load_email", lambda: "")
    monkeypatch.setattr(session_store, "has_saved_session", lambda: False)
    monkeypatch.setattr(session_store, "save_session", lambda *a: saved.append(a))
    monkeypatch.setattr(session_store, "clear_session", lambda: saved.append("cleared"))
    return saved


@pytest.fixture
def login(server, boxes, saved):
    dialog = LoginDialog()
    dialog.email_edit.setText("a@example.com")
    dialog.password_edit.setText("secret1")
    dialog.show()
    yield dialog
    dialog.close()


@pytest.mark.parametrize("remember", [True, False])
def test_login_runs_in_background_and_enter_does_not_repeat_it(login, server, saved, remember):
    login.remember_checkbox.setChecked(remember)
    for _ in range(3):
        QTest.keyClick(login.password_edit, Qt.Key.Key_Return)
    wait_for(lambda: server.calls)
    assert login.isVisible() and login.status.text() == "Signing in…"
    assert not any(b.isEnabled() for b in
                   (login.login_button, login.register_button, login.forgot_button))
    server.release.set()
    wait_for(lambda: not login.isVisible())
    assert login.result() == QDialog.DialogCode.Accepted
    assert server.calls == [("sign_in", "a@example.com", "secret1")]
    assert server.threads == {"db-worker"}
    assert saved == ([("token", "a@example.com")] if remember else ["cleared"])


def test_failed_login_can_be_retried(login, server, boxes, saved):
    server.error = RuntimeError("Invalid login credentials")
    server.release.set()
    login.login_button.click()
    wait_for(lambda: boxes)
    assert boxes == [("warning", "Sign in failed", login)]
    assert login.isVisible() and login.login_button.isEnabled() and not saved
    server.error = None
    login.login_button.click()
    wait_for(lambda: not login.isVisible())
    assert login.result() == QDialog.DialogCode.Accepted


@pytest.mark.parametrize("error", [None, RuntimeError("offline")])
def test_cancelled_login_stays_cancelled(login, server, boxes, saved, error):
    server.error = error
    login.login_button.click()
    wait_for(lambda: server.calls)
    login.reject()
    server.release.set()
    delivered = []
    db.run(lambda: 1, delivered.append)
    wait_for(lambda: delivered)
    assert login.result() == QDialog.DialogCode.Rejected
    assert not saved and not boxes


def test_register(login, server, boxes):
    login.first_name_edit.setText("Ada")
    login.last_name_edit.setText("L")
    login.register_button.click()
    wait_for(lambda: server.calls)
    server.release.set()
    wait_for(lambda: boxes)
    assert server.calls == [("sign_up", "a@example.com", "secret1", "Ada", "L")]
    assert boxes == [("information", "Confirm your email", login)]
    assert login.isVisible() and login.login_button.isEnabled()


@pytest.fixture
def parent(app):
    parent = QWidget()
    parent.show()
    yield parent
    parent.close()


def test_password_reset_with_enter(server, boxes, parent):
    dialog = ResetPasswordDialog("a@example.com", parent)
    dialog.show()
    for _ in range(2):
        QTest.keyClick(dialog.email_edit, Qt.Key.Key_Return)
    wait_for(lambda: server.calls)
    assert dialog.isVisible() and dialog.pages.currentIndex() == 0
    server.release.set()
    wait_for(lambda: dialog.pages.currentIndex() == 1)
    dialog.code_edit.setText("123 456")
    dialog.new_password_edit.setText("newpass")
    dialog.confirm_edit.setText("newpass")

    server.error = RuntimeError("Token has expired")
    QTest.keyClick(dialog.confirm_edit, Qt.Key.Key_Return)
    wait_for(lambda: "code didn't work" in dialog.status.text())
    assert dialog.reset_button.isEnabled() and dialog.resend_button.isEnabled()

    server.error = None
    QTest.keyClick(dialog.confirm_edit, Qt.Key.Key_Return)
    wait_for(lambda: not dialog.isVisible())
    verify = ("verify_recovery_otp", "a@example.com", "123456")
    assert server.calls == [("send_password_reset", "a@example.com"), verify, verify,
                            ("update_password", "newpass")]
    assert boxes[-1] == ("information", "Password changed", dialog)


@pytest.mark.parametrize("error", [None, RuntimeError("offline")])
def test_reset_result_is_shown_after_closing(server, boxes, parent, error):
    dialog = ResetPasswordDialog("a@example.com", parent)
    dialog.show()
    dialog.pages.setCurrentIndex(1)
    dialog.code_edit.setText("123456")
    dialog.new_password_edit.setText("newpass")
    dialog.confirm_edit.setText("newpass")
    server.error = error
    dialog.reset_button.click()
    wait_for(lambda: server.calls)
    dialog.reject()
    server.release.set()
    wait_for(lambda: boxes)
    assert boxes == [("warning", "Password not changed", parent) if error
                     else ("information", "Password changed", parent)]


@pytest.fixture
def settings(server, boxes, parent, monkeypatch):
    user = SimpleNamespace(email="a@example.com",
                           user_metadata={"first_name": "Ada", "last_name": "L"})
    monkeypatch.setattr(auth, "_current_user", user)
    dialog = SettingsDialog(parent)
    dialog.show()
    return dialog


def test_settings_account_changes(settings, server, boxes):
    renamed = []
    settings.name_changed.connect(lambda: renamed.append(1))
    settings.password_edit.setText("newpass")
    buttons = (settings.save_name_button, settings.change_password_button,
               settings.change_email_button)
    labels = [b.text() for b in buttons]
    for button in buttons:
        button.click()
        button.click()  # disabled by now
        assert button.text() == "Saving…"
    server.release.set()
    wait_for(lambda: len(boxes) == 3)
    assert server.calls == [("update_profile", "Ada", "L"), ("update_password", "newpass"),
                            ("update_email", "a@example.com")]
    assert server.threads == {"db-worker"}
    assert [b.text() for b in buttons] == labels and all(b.isEnabled() for b in buttons)
    assert renamed == [1] and settings.password_edit.text() == ""


def test_failed_password_change_keeps_the_text(settings, server, boxes):
    server.error = RuntimeError("weak")
    server.release.set()
    settings.password_edit.setText("newpass")
    settings.change_password_button.click()
    wait_for(lambda: boxes)
    assert boxes == [("warning", "Update failed", settings)]
    assert settings.password_edit.text() == "newpass"
    assert settings.change_password_button.isEnabled()


def test_name_change_finishing_after_settings_closed(settings, server, boxes, parent):
    renamed = []
    settings.name_changed.connect(lambda: renamed.append(1))
    settings.save_name_button.click()
    wait_for(lambda: server.calls)
    settings.accept()
    server.release.set()
    wait_for(lambda: boxes)
    assert renamed == [1] and boxes == [("information", "Saved", parent)]


@pytest.mark.parametrize("answer, close, kind", [
    ((True, ""), False, "information"),
    ((False, "Telegram error: chat not found"), False, "warning"),
    ((True, ""), True, "information"),
])
def test_telegram_test_does_not_hold_up_saves(settings, boxes, parent, monkeypatch,
                                              answer, close, kind):
    calls, release = [], threading.Event()

    def send_test(token, chat):
        calls.append((token, chat))
        assert release.wait(5)
        return answer

    monkeypatch.setattr("services.telegram.send_test", send_test)
    settings.tg_token.setText(" tok ")
    settings.tg_chat.setText("42")
    settings.test_button.click()
    settings.test_button.click()  # disabled by now
    wait_for(lambda: calls)
    assert settings.test_button.text() == "Sending…"
    saved = []
    db.run(lambda: 1, saved.append)
    wait_for(lambda: saved)  # while Telegram still hasn't answered
    assert not boxes
    if close:
        settings.accept()
    release.set()
    wait_for(lambda: boxes)
    assert calls == [("tok", "42")]
    assert boxes == [(kind, "Telegram", parent if close else settings)]
    assert settings.test_button.isEnabled() and settings.test_button.text() == "Send test"


def test_telegram_result_is_dropped_after_logout(settings, boxes, monkeypatch):
    calls, release = [], threading.Event()
    monkeypatch.setattr("services.telegram.send_test",
                        lambda *a: (calls.append(a), release.wait(5), (True, ""))[-1])
    settings.test_button.click()
    wait_for(lambda: calls)
    started = time.monotonic()
    web.flush(0)
    assert time.monotonic() - started < 1
    release.set()
    delivered = []
    web.run(lambda: 1, delivered.append)
    wait_for(lambda: delivered)
    assert not boxes


@pytest.fixture
def auto(app, saved, monkeypatch):
    """A login dialog plus a script of answers for restore_session (None = success)."""
    state = SimpleNamespace(answers=[], calls=[], delay=0.0, shown=[], threads=set())

    def restore_session(token):
        state.calls.append(token)
        state.threads.add(threading.current_thread().name)
        time.sleep(state.delay)
        answer = state.answers.pop(0) if state.answers else None
        if answer:
            raise answer

    monkeypatch.setattr(auth, "restore_session", restore_session)
    monkeypatch.setattr(auth, "current_refresh_token", lambda: "rotated")
    monkeypatch.setattr(auth, "current_email", lambda: "a@example.com")
    monkeypatch.setattr(auto_login, "RETRY_DELAY", 0.05)
    monkeypatch.setattr("ui.login_dialog.SHOW_AFTER_MS", 200)

    class Dialog(LoginDialog):
        def showEvent(self, event):
            state.shown.append(self.status.text())
            super().showEvent(event)

    state.dialog = Dialog()
    yield state
    state.dialog.close()
    db.flush()


def when(condition, action):
    """Run `action` from the event loop once `condition()` is true."""
    from PySide6.QtCore import QTimer
    timer = QTimer()

    def check():
        if condition():
            timer.stop()
            action()
    timer.timeout.connect(check)
    timer.start(5)
    return timer


ROTATED = [("rotated", "a@example.com")]


def test_quick_automatic_sign_in_shows_no_window(auto, saved):
    assert auto.dialog.exec_saved("old") == QDialog.DialogCode.Accepted
    assert auto.shown == [] and auto.calls == ["old"] and saved == ROTATED
    assert auto.threads == {"db-worker"}


def test_slow_automatic_sign_in_shows_progress(auto, saved):
    auto.delay = 0.5
    assert auto.dialog.exec_saved("old") == QDialog.DialogCode.Accepted
    assert auto.shown == ["Signing you in…"] and saved == ROTATED


def test_automatic_sign_in_retries_without_connection(auto, saved):
    auto.answers = [ConnectionError("no network")] * 3
    assert auto.dialog.exec_saved("old") == QDialog.DialogCode.Accepted
    assert len(auto.calls) == 4 and saved == ROTATED


@pytest.mark.parametrize("answers, text, calls, stored", [
    ([RuntimeError("Invalid Refresh Token: Already Used")], "expired", 1, ["cleared"]),
    ([ConnectionError("no network")] * 4, "internet connection", 4, []),
])
def test_failed_automatic_sign_in_leaves_a_working_form(auto, saved, answers, text,
                                                        calls, stored):
    auto.answers = answers
    dialog = auto.dialog
    timer = when(lambda: dialog.isVisible() and dialog.login_button.isEnabled(), dialog.reject)
    assert dialog.exec_saved("old") == QDialog.DialogCode.Rejected
    assert text in auto.shown[0]
    assert len(auto.calls) == calls and saved == stored
    assert not timer.isActive()


def test_closing_during_automatic_sign_in_keeps_the_new_token(auto, saved):
    auto.delay = 0.5
    timer = when(auto.dialog.isVisible, auto.dialog.reject)
    assert auto.dialog.exec_saved("old") == QDialog.DialogCode.Rejected
    assert db.flush(5)
    assert saved == ROTATED  # the old token is used up; losing this would log them out
    assert not timer.isActive()


def test_closing_stops_the_retries(auto, saved, monkeypatch):
    monkeypatch.setattr(auto_login, "RETRY_DELAY", 30)
    auto.answers = [ConnectionError("no network")] * 4
    timer = when(auto.dialog.isVisible, auto.dialog.reject)
    assert auto.dialog.exec_saved("old") == QDialog.DialogCode.Rejected
    assert db.flush(2)
    assert len(auto.calls) == 1 and saved == []
    assert not timer.isActive()


@pytest.mark.parametrize("error", [None, ConnectionError("no network")])
def test_log_out_saves_then_signs_out_then_signs_in(login, server, saved, monkeypatch, error):
    import main
    release, order, failures, callbacks = threading.Event(), [], [], []
    db.failed.connect(lambda *a: failures.append(a))

    def step(name, user=None):
        order.append((name, auth.current_email()))
        if name == "out":
            auth._current_user = None  # the real one does this last, also on an error
            if error:
                raise error
        if user:
            auth._current_user = SimpleNamespace(email=user)

    monkeypatch.setattr(auth, "sign_out", lambda: step("out"))
    monkeypatch.setattr(auth, "sign_in", lambda email, password: step("in", email))
    monkeypatch.setattr(auth, "_current_user", SimpleNamespace(email="old@example.com"))
    db.run(lambda: release.wait(5))
    db.run(lambda: step("save"), callbacks.append, what="save")
    started = time.monotonic()
    main._log_out()
    assert time.monotonic() - started < 0.5 and saved == ["cleared"]
    login.login_button.click()
    QTest.qWait(50)
    assert order == [] and login.isVisible()
    release.set()
    wait_for(lambda: not login.isVisible())
    assert order == [("save", "old@example.com"), ("out", "old@example.com"), ("in", None)]
    assert auth.current_email() == "a@example.com"
    assert not failures and not callbacks


def test_saved_sign_in_is_not_used_after_log_out(app, saved, monkeypatch):
    """Even if a pending job stored the token again just after Log out."""
    import main
    monkeypatch.setattr(session_store, "load_refresh_token", lambda: "old")
    monkeypatch.setattr(LoginDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    monkeypatch.setattr(LoginDialog, "exec_saved", lambda self, token: pytest.fail("used"))
    assert not main._ensure_logged_in(use_saved=False)
