"""Login / register dialog backed by Supabase Auth."""
import threading

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.cloud import auth, auto_login, session_store
from ui.db_worker import db

# Automatic sign-in usually takes less than this; the window appears only if it doesn't.
SHOW_AFTER_MS = 1000


class LoginDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Price Tracker — Sign in")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.first_name_edit = QLineEdit()
        self.first_name_edit.setPlaceholderText("First name (for registration)")
        self.last_name_edit = QLineEdit()
        self.last_name_edit.setPlaceholderText("Last name (for registration)")
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("you@example.com")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("password")
        form.addRow("First name:", self.first_name_edit)
        form.addRow("Last name:", self.last_name_edit)
        form.addRow("Email:", self.email_edit)
        form.addRow("Password:", self.password_edit)
        layout.addLayout(form)

        self.remember_checkbox = QCheckBox("Remember me")
        self.remember_checkbox.setToolTip(
            "Stay signed in on this computer (stores a secure token, not your password)."
        )
        layout.addWidget(self.remember_checkbox)

        # Prefill the last email and tick "remember" if a session is saved.
        saved_email = session_store.load_email()
        if saved_email:
            self.email_edit.setText(saved_email)
        self.remember_checkbox.setChecked(session_store.has_saved_session())

        # Log in / Register / Forgot password on one row, evenly sized.
        buttons = QHBoxLayout()
        self.login_button = QPushButton("Log in")
        self.register_button = QPushButton("Register")
        self.forgot_button = QPushButton("Forgot password?")
        self.forgot_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.login_button.clicked.connect(self._login)
        self.register_button.clicked.connect(self._register)
        self.forgot_button.clicked.connect(self._forgot_password)
        for button in (self.login_button, self.register_button, self.forgot_button):
            buttons.addWidget(button, 1)  # equal stretch so they align on one row
        layout.addLayout(buttons)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.status)

        self.password_edit.returnPressed.connect(self._login)
        self._busy = False

    # --- automatic sign-in at launch ----------------------------------------

    def exec_saved(self, token: str) -> int:
        """Like exec(), but first sign in with the saved token. The window is shown
        only if that takes a while or fails."""
        cancel = threading.Event()
        loop = QEventLoop()
        outcome = []

        def restored(result: str) -> None:
            if cancel.is_set():
                return  # closed meanwhile: stay signed out
            outcome.append(result)
            if result == auto_login.OK:
                self.accept()
                return
            self._set_busy(False, {
                auto_login.EXPIRED: "Your saved sign-in has expired. Please log in again.",
            }.get(result, "Couldn't sign you in automatically. Check your internet "
                          "connection, then log in."))
            self.remember_checkbox.setChecked(True)
            loop.quit()

        def finished(_result: int) -> None:
            if not outcome:
                cancel.set()
            loop.quit()

        self.finished.connect(finished)
        self._set_busy(True, "Signing you in…")
        db.run(lambda: auto_login.restore(token, cancel), restored,
               lambda _exc: restored(auto_login.OFFLINE), owner=self)
        QTimer.singleShot(SHOW_AFTER_MS, loop.quit)
        loop.exec()
        if cancel.is_set() or outcome == [auto_login.OK]:
            return self.result()
        return self.exec()

    # --- log in / register ----------------------------------------------------

    def _credentials(self):
        return self.email_edit.text().strip(), self.password_edit.text()

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        for button in (self.login_button, self.register_button, self.forgot_button):
            button.setEnabled(not busy)
        self.status.setText(message)

    def _login(self) -> None:
        if self._busy:
            return  # Enter also works while the button is disabled
        email, password = self._credentials()
        if not email or not password:
            self.status.setText("Enter your email and password.")
            return
        self._set_busy(True, "Signing in…")

        def sign_in():
            auth.sign_in(email, password)
            return auth.current_refresh_token()

        db.run(sign_in, lambda token: self._signed_in(token, email),
               lambda exc: self._failed("Sign in failed", exc), owner=self)

    def _signed_in(self, token, email: str) -> None:
        if not self.isVisible():
            return  # cancelled while signing in: stay signed out
        if self.remember_checkbox.isChecked():
            session_store.save_session(token, email)
        else:
            session_store.clear_session()
        self.accept()

    def _failed(self, title: str, exc: Exception) -> None:
        if not self.isVisible():
            return
        self._set_busy(False, "")
        QMessageBox.warning(self, title, self._friendly_error(exc))

    def _register(self) -> None:
        if self._busy:
            return
        email, password = self._credentials()
        first = self.first_name_edit.text().strip()
        last = self.last_name_edit.text().strip()
        if not email or not password:
            self.status.setText("Enter an email and password to register.")
            return
        if not first or not last:
            self.status.setText("Enter your first and last name to register.")
            return
        if len(password) < 6:
            self.status.setText("Password must be at least 6 characters.")
            return
        self._set_busy(True, "Creating account…")
        db.run(lambda: auth.sign_up(email, password, first_name=first, last_name=last),
               self._registered,
               lambda exc: self._failed("Registration failed", exc), owner=self)

    def _registered(self, _response) -> None:
        if not self.isVisible():
            return
        self._set_busy(False, "")
        QMessageBox.information(
            self,
            "Confirm your email",
            "Account created. Check your inbox for a confirmation link, then log in.",
        )

    def _forgot_password(self) -> None:
        from ui.reset_password_dialog import ResetPasswordDialog
        ResetPasswordDialog(self.email_edit.text().strip(), parent=self).exec()

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc).lower()
        if "not confirmed" in text or "confirm" in text:
            return "Your email isn't confirmed yet. Click the link we emailed you, then log in."
        if "invalid" in text and "credential" in text:
            return "Incorrect email or password."
        return str(exc)
