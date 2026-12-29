"""Price Tracker — desktop application entry point.

Run during development with:  venv\\Scripts\\python main.py
"""
import sys

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog

from core.cloud.config import is_configured
from core.db import init_db
from ui.icons import app_icon
from ui.db_worker import db, web
from ui.main_window import MainWindow
from ui.theme import DEFAULT_THEME, apply_theme


def _ensure_logged_in(guard=None, use_saved=True) -> bool:
    """Log in via a saved session or the login dialog. False if the user cancels."""
    from core.cloud import session_store
    from ui.login_dialog import LoginDialog

    dialog = LoginDialog()
    if guard is not None:
        guard.bind_window(dialog)  # a repeat launch should raise the sign-in window
    token = session_store.load_refresh_token() if use_saved else None
    result = dialog.exec_saved(token) if token else dialog.exec()
    return result == QDialog.DialogCode.Accepted


def _log_out() -> None:
    """Forget the saved sign-in at once; finish pending saves (still as this user) and
    then sign out in the background. A new sign-in uses the same thread, so it can't
    overtake either."""
    from core.cloud import auth, session_store

    db.detach()
    session_store.clear_session()

    def sign_out():
        session_store.clear_session()  # a pending job may just have stored it again
        auth.sign_out()

    # No connection: this computer is signed out all the same.
    db.run(sign_out, error=lambda exc: None)


def _finish_saves(guard, timeout: float = 15.0) -> bool:
    """After the last window closed: let the pending saves finish. True if the app was
    started again meanwhile, so it should reopen instead of exiting."""
    if guard is not None:
        guard.begin_closing()
    web.flush(0)  # nothing to save there: just forget the results
    db.drain(timeout)
    return guard is not None and guard.reopen_requested()


def _show_main_window(app: QApplication, guard=None):
    """Run the main window until it is closed for real. Returns (logged out, updating)."""
    window = MainWindow()
    if guard is not None:
        guard.bind_window(window)  # a repeat launch should raise this window
    window.show()
    app.exec()
    window.stop_activity()
    return window.logout_requested, window.updating


def _run_local(app: QApplication, guard=None) -> None:
    while True:
        _, updating = _show_main_window(app, guard)
        if not _finish_saves(guard) or updating:
            return


def _run_cloud(app: QApplication, guard=None) -> None:
    """Login → main window loop. Logout returns to the login screen."""
    from core import datastore
    from core.cloud import repository as cloud_repo

    signed_in = logged_out = False
    while True:
        if not signed_in and not _ensure_logged_in(guard, use_saved=not logged_out):
            # Let a registration or password reset still in flight finish, or the
            # saves that were pending at Log out.
            if _finish_saves(guard, 15 if logged_out else 5):
                continue
            return  # cancelled → exit app
        datastore.set_backend(cloud_repo)
        logged_out, updating = _show_main_window(app, guard)
        signed_in = not logged_out
        if logged_out:
            web.flush(0)
            _log_out()  # and require sign-in again
        elif not _finish_saves(guard) or updating:
            return  # normal quit


def _set_windows_app_id() -> None:
    # Without an explicit AppUserModelID, Windows shows the python.exe icon in the
    # taskbar instead of our window icon when running as a script.
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PriceTracker.App")
        except Exception:
            pass


def main() -> None:
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Price Tracker")
    app.setOrganizationName("PriceTracker")

    # Single-instance guard: if a copy is already running, ask it to surface its
    # window and exit now — before any DB/window work — so we don't run a
    # duplicate set of scrapers and timers.
    from services.single_instance import SingleInstance
    guard = SingleInstance()
    if guard.already_running():
        return

    init_db()  # local SQLite cache schema in %LOCALAPPDATA%\PriceTracker
    app.setWindowIcon(app_icon())
    apply_theme(app, QSettings().value("theme", DEFAULT_THEME))

    if is_configured():
        _run_cloud(app, guard)
    else:
        _run_local(app, guard)
    sys.exit(0)


if __name__ == "__main__":
    main()
