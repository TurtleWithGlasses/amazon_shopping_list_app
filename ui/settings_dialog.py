"""Settings: change account credentials and export data."""
from PySide6.QtCore import Qt, QSettings, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFontDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.cloud import auth
from services import telegram as tg
from services.timescales import DEFAULT_TIMESCALE, TIMESCALE_LABELS
from ui.db_worker import db, web
from ui.theme import DEFAULT_THEME, THEME_CHOICES, apply_theme, user_font_size
from ui.ui_state import restore_geometry, save_geometry


class SettingsDialog(QDialog):
    name_changed = Signal()  # can arrive after the dialog was closed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(560, 640)
        restore_geometry(self, "settings")  # last size / position
        outer = QVBoxLayout(self)

        content = QWidget()
        inner = QVBoxLayout(content)
        inner.addWidget(self._build_appearance_group())
        inner.addWidget(self._build_account_group())
        inner.addWidget(self._build_telegram_group())
        inner.addWidget(self._build_export_group())
        inner.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        outer.addWidget(close_button)

    # --- appearance --------------------------------------------------------

    def _build_appearance_group(self) -> QGroupBox:
        box = QGroupBox("Appearance")
        outer = QVBoxLayout(box)

        theme_row = QHBoxLayout()
        theme_row.addWidget(QLabel("Theme:"))
        self.theme_combo = QComboBox()
        for key, label in THEME_CHOICES:
            self.theme_combo.addItem(label, key)
        current = QSettings().value("theme", DEFAULT_THEME)
        index = self.theme_combo.findData(current)
        self.theme_combo.setCurrentIndex(index if index >= 0 else 0)
        self.theme_combo.currentIndexChanged.connect(self._change_theme)
        theme_row.addWidget(self.theme_combo)
        theme_row.addStretch(1)
        outer.addLayout(theme_row)

        font_row = QHBoxLayout()
        font_row.addWidget(QLabel("Font:"))
        self.font_label = QLabel(self._current_font_text())
        font_row.addWidget(self.font_label)
        font_row.addStretch(1)
        choose = QPushButton("Choose font…")
        choose.clicked.connect(self._choose_font)
        reset = QPushButton("Default")
        reset.clicked.connect(self._reset_font)
        font_row.addWidget(choose)
        font_row.addWidget(reset)
        outer.addLayout(font_row)
        return box

    def _change_theme(self) -> None:
        mode = self.theme_combo.currentData()
        QSettings().setValue("theme", mode)
        apply_theme(QApplication.instance(), mode)  # live, no restart needed

    # --- font --------------------------------------------------------------

    def _current_font_text(self) -> str:
        family = QSettings().value("font_family")
        if family:
            return f"{family}  ({user_font_size()} pt)"
        return "Orbitron (default)"

    def _choose_font(self) -> None:
        settings = QSettings()
        current = QFont(settings.value("font_family") or "Orbitron", user_font_size())
        result = QFontDialog.getFont(current, self, "Choose font")
        # PySide6 returns (font, ok) — handle either order defensively.
        font = next((x for x in result if isinstance(x, QFont)), None)
        ok = next((x for x in result if isinstance(x, bool)), False)
        if not ok or font is None:
            return
        settings.setValue("font_family", font.family())
        settings.setValue("font_size", font.pointSize() if font.pointSize() > 0 else 10)
        apply_theme(QApplication.instance(), settings.value("theme", DEFAULT_THEME))
        self.font_label.setText(self._current_font_text())

    def _reset_font(self) -> None:
        settings = QSettings()
        settings.remove("font_family")
        settings.remove("font_size")
        apply_theme(QApplication.instance(), settings.value("theme", DEFAULT_THEME))
        self.font_label.setText(self._current_font_text())

    # --- account -----------------------------------------------------------

    def _build_account_group(self) -> QGroupBox:
        box = QGroupBox("Account")
        form = QFormLayout(box)

        self.first_edit = QLineEdit(auth.current_first_name())
        self.last_edit = QLineEdit(auth.current_last_name())
        self.save_name_button = QPushButton("Save name")
        self.save_name_button.clicked.connect(self._save_name)
        form.addRow("First name:", self.first_edit)
        form.addRow("Last name:", self.last_edit)
        form.addRow("", self.save_name_button)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("New password (min 6 characters)")
        self.change_password_button = QPushButton("Change password")
        self.change_password_button.clicked.connect(self._change_password)
        form.addRow("Password:", self.password_edit)
        form.addRow("", self.change_password_button)

        self.email_edit = QLineEdit(auth.current_email() or "")
        self.change_email_button = QPushButton("Change email")
        self.change_email_button.clicked.connect(self._change_email)
        form.addRow("Email:", self.email_edit)
        form.addRow("", self.change_email_button)

        return box

    def _update_account(self, button: QPushButton, fn, done) -> None:
        """Run an account request on the worker; `button` waits until it's finished.
        The outcome is shown even if Settings was closed in the meantime."""
        label = button.text()
        button.setEnabled(False)
        button.setText("Saving…")

        def finish(exc=None):
            button.setText(label)
            button.setEnabled(True)
            if exc is None:
                done()
            else:
                QMessageBox.warning(self._box_parent(), "Update failed", str(exc))

        db.run(fn, lambda _: finish(), finish, owner=self)

    def _box_parent(self) -> QWidget:
        return self if self.isVisible() else self.parentWidget()

    def _save_name(self) -> None:
        first, last = self.first_edit.text().strip(), self.last_edit.text().strip()

        def done():
            self.name_changed.emit()
            QMessageBox.information(self._box_parent(), "Saved", "Your name was updated.")

        self._update_account(
            self.save_name_button, lambda: auth.update_profile(first, last), done
        )

    def _change_password(self) -> None:
        password = self.password_edit.text()
        if len(password) < 6:
            QMessageBox.warning(self, "Password", "Password must be at least 6 characters.")
            return

        def done():
            if self.password_edit.text() == password:
                self.password_edit.clear()
            QMessageBox.information(
                self._box_parent(), "Password changed", "Your password was updated."
            )

        self._update_account(
            self.change_password_button, lambda: auth.update_password(password), done
        )

    def _change_email(self) -> None:
        new_email = self.email_edit.text().strip()
        if not new_email:
            return

        def done():
            QMessageBox.information(
                self._box_parent(), "Confirm email",
                "A confirmation link was sent to the new address. "
                "The change takes effect once you confirm it.",
            )

        self._update_account(
            self.change_email_button, lambda: auth.update_email(new_email), done
        )

    # --- telegram ----------------------------------------------------------

    def _build_telegram_group(self) -> QGroupBox:
        box = QGroupBox("Telegram notifications")
        form = QFormLayout(box)

        steps = QLabel(
            "<b>How to set it up (one time):</b>"
            "<ol style='margin-left:-24px;'>"
            "<li>Open <a href='https://t.me/BotFather'>@BotFather</a>, press <b>Start</b>, "
            "send <b>/newbot</b>, and follow the prompts (a name, then a username ending "
            "in <i>bot</i>). It replies with your <b>bot token</b> — copy it.</li>"
            "<li>Open <b>your new bot</b> (tap the t.me link BotFather sends) and press "
            "<b>Start</b>. A bot can't message you until you message it first.</li>"
            "<li>Open <a href='https://t.me/userinfobot'>@userinfobot</a>, press <b>Start</b>; "
            "it replies with your <b>Id</b> — that is your <b>chat ID</b>.</li>"
            "<li>Paste the <b>bot token</b> and <b>chat ID</b> in the fields below.</li>"
            "<li>Click <b>Send test</b> — a message should arrive in your bot chat.</li>"
            "<li>Tick <b>Send notifications to Telegram</b>, then click <b>Save</b>.</li>"
            "</ol>"
        )
        steps.setTextFormat(Qt.TextFormat.RichText)
        steps.setOpenExternalLinks(True)
        steps.setWordWrap(True)
        form.addRow(steps)

        self.tg_token = QLineEdit(tg.load_token() or "")
        self.tg_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_token.setPlaceholderText("Bot token from @BotFather")
        self.tg_chat = QLineEdit(tg.chat_id())
        self.tg_chat.setPlaceholderText("Your chat ID")
        self.tg_enabled = QCheckBox("Send notifications to Telegram")
        self.tg_enabled.setChecked(tg.is_enabled())
        form.addRow("Bot token:", self.tg_token)
        form.addRow("Chat ID:", self.tg_chat)
        form.addRow("", self.tg_enabled)

        buttons = QHBoxLayout()
        save = QPushButton("Save")
        save.clicked.connect(self._save_telegram)
        self.test_button = QPushButton("Send test")
        self.test_button.clicked.connect(self._test_telegram)
        buttons.addWidget(save)
        buttons.addWidget(self.test_button)
        buttons.addStretch(1)
        form.addRow(buttons)
        return box

    def _save_telegram(self) -> None:
        tg.save_token(self.tg_token.text().strip())
        tg.set_chat_id(self.tg_chat.text().strip())
        tg.set_enabled(self.tg_enabled.isChecked())
        QMessageBox.information(self, "Telegram", "Telegram settings saved.")

    def _test_telegram(self) -> None:
        token, chat = self.tg_token.text().strip(), self.tg_chat.text().strip()
        self.test_button.setEnabled(False)
        self.test_button.setText("Sending…")

        def finish(result):
            ok, error = result
            self.test_button.setText("Send test")
            self.test_button.setEnabled(True)
            if ok:
                QMessageBox.information(self._box_parent(), "Telegram", "Test message sent ✅")
            else:
                QMessageBox.warning(self._box_parent(), "Telegram", error or "Failed to send.")

        web.run(lambda: tg.send_test(token, chat), finish,
                lambda exc: finish((False, str(exc))), owner=self)

    # --- export ------------------------------------------------------------

    def _build_export_group(self) -> QGroupBox:
        box = QGroupBox("Export data")
        outer = QVBoxLayout(box)

        row = QHBoxLayout()
        row.addWidget(QLabel("Timescale:"))
        self.timescale = QComboBox()
        self.timescale.addItems(TIMESCALE_LABELS)
        self.timescale.setCurrentText(DEFAULT_TIMESCALE)
        row.addWidget(self.timescale)
        row.addStretch(1)
        outer.addLayout(row)

        buttons = QHBoxLayout()
        csv_button = QPushButton("Export CSV…")
        csv_button.clicked.connect(lambda: self._export("csv"))
        xlsx_button = QPushButton("Export Excel…")
        xlsx_button.clicked.connect(lambda: self._export("xlsx"))
        buttons.addWidget(csv_button)
        buttons.addWidget(xlsx_button)
        outer.addLayout(buttons)
        return box

    def _export(self, fmt: str) -> None:
        if fmt == "xlsx":
            file_filter, default = "Excel files (*.xlsx)", "price_history.xlsx"
        else:
            file_filter, default = "CSV files (*.csv)", "price_history.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Save export", default, file_filter)
        if not path:
            return
        self.parent().export_to(path, self.timescale.currentText(), announce=True)

    def done(self, result) -> None:
        save_geometry(self, "settings")
        super().done(result)
