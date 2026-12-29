"""Async product-image loading + on-disk cache.

Thumbnails are downloaded once on a worker thread, cached under
%LOCALAPPDATA%\\PriceTracker\\images, and applied to a QLabel on the GUI thread.
QPixmap isn't thread-safe, so workers only return raw bytes; the conversion to a
pixmap happens here, in the GUI thread.
"""
import hashlib

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel

from core.paths import app_data_dir

_CACHE_DIR = app_data_dir() / "images"
_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_REQUEST_HEADERS = {"User-Agent": "Mozilla/5.0"}


def _cache_path(url: str):
    return _CACHE_DIR / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".img")


class _Signals(QObject):
    done = Signal(str, object)  # url, bytes | None


class _DownloadTask(QRunnable):
    def __init__(self, url: str, path):
        super().__init__()
        self.url = url
        self.path = path
        self.signals = _Signals()

    @Slot()
    def run(self) -> None:
        content = None
        try:
            import requests
            resp = requests.get(self.url, headers=_REQUEST_HEADERS, timeout=15)
            if resp.status_code == 200 and resp.content:
                content = resp.content
                self.path.write_bytes(content)
        except Exception:
            content = None
        try:
            self.signals.done.emit(self.url, content)
        except RuntimeError:
            pass


class ImageLoader(QObject):
    """Owned by the main window (GUI thread). Only the scaled-down thumbnails stay
    in memory: a store photo can take tens of MB decoded, a thumbnail about 12 KB.
    The originals stay on disk."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool.globalInstance()
        self._thumbs = {}      # (url, size) -> scaled QPixmap
        self._pending = {}     # url -> list of (label, size)

    def load(self, url, label, size: int) -> None:
        if not url:
            return
        thumb = self._thumbs.get((url, size))
        if thumb is not None:
            self._apply(label, thumb)
            return
        path = _cache_path(url)
        if path.exists():
            pixmap = QPixmap(str(path))
            if not pixmap.isNull():
                self._apply(label, self._make_thumb(url, pixmap, size))
                return
        self._pending.setdefault(url, []).append((label, size))
        if len(self._pending[url]) == 1:  # only the first request starts a download
            task = _DownloadTask(url, path)
            task.signals.done.connect(self._on_done)
            self._pool.start(task)

    def _on_done(self, url, content) -> None:
        pixmap = QPixmap()
        if content:
            pixmap.loadFromData(content)
        for label, size in self._pending.pop(url, []):
            if not pixmap.isNull():
                self._apply(label, self._thumbs.get((url, size))
                            or self._make_thumb(url, pixmap, size))

    def _make_thumb(self, url, pixmap: QPixmap, size: int) -> QPixmap:
        thumb = pixmap.scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._thumbs[(url, size)] = thumb
        return thumb

    @staticmethod
    def _apply(label, thumb: QPixmap) -> None:
        try:
            label.setPixmap(thumb)
        except RuntimeError:
            pass  # the row (and its label) was rebuilt before the image arrived


THUMB_SIZE = 44  # product thumbnail in the group view / cart rows (px)


def thumbnail_label(loader: ImageLoader, product, size: int = THUMB_SIZE) -> QLabel:
    """A centered QLabel that fills in with the product's image (cached on disk
    and in the loader's memory; downloaded in the background if new)."""
    label = QLabel()
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    loader.load(getattr(product, "image_url", None), label, size)
    return label
