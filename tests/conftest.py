"""Tests never touch the real data: app data, database and settings go to a temp folder."""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pricetracker-tests-")
os.environ["LOCALAPPDATA"] = _TMP
os.environ["PRICETRACKER_DB_PATH"] = str(Path(_TMP) / "app.db")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _TMP)


@pytest.fixture(scope="session")
def app():
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("PriceTrackerTests")
    app.setOrganizationName("PriceTrackerTests")
    return app
