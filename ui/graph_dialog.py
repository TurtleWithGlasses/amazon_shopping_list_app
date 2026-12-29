"""Price history chart with a selectable timescale and hover tooltips."""
from datetime import datetime, timezone

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QVBoxLayout

from core import datastore as repo
from services.timescales import DEFAULT_TIMESCALE, TIMESCALE_LABELS, since_for
from ui.db_worker import db
from ui.graph_style import HOVER_COLOR, style_plot
from ui.ui_state import remember_combo_text, restore_geometry, save_geometry


class GraphDialog(QDialog):
    def __init__(self, product, parent=None):
        super().__init__(parent)
        self.product = product
        self.setWindowTitle(f"Price history — {product.name or product.url}")
        self.resize(760, 440)
        restore_geometry(self, "graph")  # last size / position

        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Timescale:"))
        self.timescale = QComboBox()
        self.timescale.addItems(TIMESCALE_LABELS)
        remember_combo_text(self.timescale, "graph/timescale", DEFAULT_TIMESCALE)
        controls.addWidget(self.timescale)
        controls.addStretch(1)
        layout.addLayout(controls)

        axis = pg.DateAxisItem(orientation="bottom")
        self.plot = pg.PlotWidget(axisItems={"bottom": axis})
        self._theme = style_plot(self.plot)
        self.plot.setLabel("left", "Price", units=product.currency or "",
                           color=self._theme["subtext"])
        layout.addWidget(self.plot)

        self.empty_label = QLabel()
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label)

        self.timescale.currentTextChanged.connect(self._load)
        self._load()

    def _load(self) -> None:
        product_id, since = self.product.id, since_for(self.timescale.currentText())
        self._show_note("Loading price history…")
        db.run(lambda: repo.get_price_history(product_id, since=since), self._redraw,
               lambda exc: self._show_note(f"Couldn't load the price history:\n{exc}"),
               key=("graph", id(self)), owner=self)

    @staticmethod
    def _ts(captured_at) -> float:
        return captured_at.replace(tzinfo=timezone.utc).timestamp()

    @staticmethod
    def _fmt_time(ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M")

    def _add_hover_points(self, xs, ys, tips) -> None:
        scatter = pg.ScatterPlotItem(
            x=xs, y=ys, size=9,
            brush=pg.mkBrush(self._theme["accent"]),
            pen=pg.mkPen(self._theme["base"], width=1),
            hoverable=True, hoverSize=13, hoverBrush=pg.mkBrush(HOVER_COLOR),
            data=tips, tip=lambda x, y, data: data,
        )
        self.plot.addItem(scatter)

    def _show_note(self, text: str) -> None:
        self.empty_label.setText(text)
        self.empty_label.setVisible(True)
        self.plot.setVisible(False)

    def _redraw(self, history) -> None:
        points = [(self._ts(h.captured_at), h.price)
                  for h in history if h.price is not None]
        self.plot.clear()
        if not points:
            self._show_note("No price history for this timescale yet.")
            return
        self.empty_label.setVisible(False)
        self.plot.setVisible(True)
        xs = [t for t, _ in points]
        ys = [p for _, p in points]
        # Continuous line through every reading (keeps flat runs and steps exact).
        self.plot.plot(xs, ys, pen=pg.mkPen(self._theme["accent"], width=2))
        # Dots at both ends of each segment: the first/last reading, the point
        # where the price changes (arrival), and the last point before a change
        # (departure) — so each line's two endpoints are marked, without
        # littering long flat stretches with dots.
        cur = self.product.currency or ""
        n = len(ys)
        kx, ky, tips = [], [], []
        for i in range(n):
            keep = (i == 0 or i == n - 1
                    or ys[i] != ys[i - 1] or ys[i] != ys[i + 1])
            if not keep:
                continue
            kx.append(xs[i])
            ky.append(ys[i])
            tip = f"{ys[i]:,.2f} {cur}".strip() + f"\n{self._fmt_time(xs[i])}"
            if i != 0 and ys[i] != ys[i - 1]:  # only on an actual change
                delta = ys[i] - ys[i - 1]
                arrow = "▲" if delta > 0 else "▼"
                tip += f"\n{arrow} {delta:+,.2f} {cur}".rstrip()
            tips.append(tip)
        self._add_hover_points(kx, ky, tips)

    def done(self, result) -> None:
        save_geometry(self, "graph")
        super().done(result)
