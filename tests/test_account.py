"""Signing in and account changes run in the background (Supabase is faked)."""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from core.cloud import auth, session_store
from ui.db_worker import db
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
