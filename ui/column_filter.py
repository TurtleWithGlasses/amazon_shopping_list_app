"""Excel-style column filters for a table: a header with funnel buttons and the
checklist popup they open. What each option means is up to the table's owner."""
from PySide6.QtCore import QEvent, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QPainter, QPalette, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QScrollArea,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

_BUTTON = 18  # clickable funnel box (px)
_MARGIN = 5   # gap to the section's left edge; keeps clear of the resize grip


class FilterHeader(QHeaderView):
    """Horizontal header whose `filter_columns` carry a funnel button. The funnel
    sits on the left because the sort arrow is drawn on the right. Clicking it
    emits `filterClicked` and never sorts; the rest of the header is unchanged."""

    filterClicked = Signal(int)

    def __init__(self, filter_columns, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._columns = frozenset(filter_columns)
        self._active = frozenset()
        self._hover = -1
        self._pressed = -1
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def set_active_columns(self, columns) -> None:
        """Highlight the funnels of the columns that are currently filtered."""
        self._active = frozenset(columns)
        self.viewport().update()

    def button_rect(self, col: int) -> QRect:
        return QRect(self.sectionViewportPosition(col) + _MARGIN,
                     (self.height() - _BUTTON) // 2, _BUTTON, _BUTTON)

    def _button_at(self, pos) -> int:
        col = self.logicalIndexAt(pos)
        return col if col in self._columns and self.button_rect(col).contains(pos) else -1

    def paintSection(self, painter, rect, logical_index) -> None:
        painter.save()
        super().paintSection(painter, rect, logical_index)
        painter.restore()
        if logical_index not in self._columns:
            return
        box = self.button_rect(logical_index)
        palette = self.palette()
        if logical_index in self._active:
            color = palette.color(QPalette.ColorRole.Highlight)
        elif logical_index == self._hover:
            color = palette.color(QPalette.ColorRole.Text)
        else:
            color = palette.color(QPalette.ColorRole.PlaceholderText)
        x, y = box.center().x() + 0.5, box.center().y() + 0.5
        funnel = QPolygonF([QPointF(x + dx, y + dy) for dx, dy in (
            (-5, -5), (5, -5), (1.2, 0), (1.2, 5), (-1.2, 3.5), (-1.2, 0))])
        painter.save()
        painter.setClipRect(rect)  # a very narrow column must not spill over
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(color)
        # Solid when filtering, outline otherwise: not told apart by color alone.
        painter.setBrush(color if logical_index in self._active else Qt.BrushStyle.NoBrush)
        painter.drawPolygon(funnel)
        painter.restore()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._button_at(event.position().toPoint())
            if self._pressed >= 0:
                return  # keep it from becoming a sort click
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._button_at(event.position().toPoint()) >= 0:
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._pressed >= 0 and event.button() == Qt.MouseButton.LeftButton:
            pressed, self._pressed = self._pressed, -1
            if self._button_at(event.position().toPoint()) == pressed:
                self.filterClicked.emit(pressed)
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._pressed >= 0:
            return
        self._set_hover(self._button_at(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._set_hover(-1)
        super().leaveEvent(event)

    def _set_hover(self, col: int) -> None:
        if col != self._hover:
            self._hover = col
            self.viewport().update()

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            col = self._button_at(event.pos())
            if col >= 0:
                tip = "Filtered — click to change" if col in self._active else "Filter"
                QToolTip.showText(event.globalPos(), tip, self)
                return True
        return super().viewportEvent(event)


class FilterPopup(QDialog):
    """Checklist of options with (Select all), Clear and Apply. Emits `applied`
    with the set of ticked keys, or None when everything is ticked (no filter).
    Clicking outside or pressing Esc changes nothing."""

    applied = Signal(object)

    def __init__(self, options, selected=None, parent=None):
        """`options` is [(key, label)]; `selected` the allowed keys (None = all)."""
        super().__init__(parent, Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)

        self.all_box = QCheckBox("(Select all)")
        self.all_box.clicked.connect(self._toggle_all)
        layout.addWidget(self.all_box)

        content = QWidget()
        rows = QVBoxLayout(content)
        rows.setContentsMargins(0, 0, 12, 0)
        self.boxes = {}
        for key, label in options:
            # '&' would otherwise be swallowed as a keyboard-mnemonic marker
            box = QCheckBox(label.replace("&", "&&"))
            box.setChecked(selected is None or key in selected)
            box.toggled.connect(self._sync)
            rows.addWidget(box)
            self.boxes[key] = box
        rows.addStretch(1)
        area = QScrollArea()
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(content)
        hint = content.sizeHint()
        area.setFixedHeight(min(hint.height() + 4, 340))
        area.setMinimumWidth(min(hint.width() + 16, 420))
        layout.addWidget(area)

        buttons = QHBoxLayout()
        clear = QPushButton("Clear filter")
        clear.setAutoDefault(False)
        clear.setEnabled(selected is not None)
        clear.clicked.connect(lambda: self._finish(None))
        self.apply_button = QPushButton("Apply")
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self._apply)
        buttons.addWidget(clear)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        self._sync()

    def show_below(self, global_pos) -> None:
        """Open with the top-left corner at `global_pos`, kept on screen."""
        self.adjustSize()
        area = self.parentWidget().screen().availableGeometry()
        x = max(area.left(), min(global_pos.x(), area.right() - self.width()))
        y = max(area.top(), min(global_pos.y(), area.bottom() - self.height()))
        self.move(x, y)
        self.show()

    def event(self, event) -> bool:
        # Claim Esc before the main window's "Esc = stop refresh" shortcut does.
        if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
            event.accept()
            return True
        return super().event(event)

    def _checked(self) -> set:
        return {key for key, box in self.boxes.items() if box.isChecked()}

    def _toggle_all(self) -> None:
        check = len(self._checked()) < len(self.boxes)
        for box in self.boxes.values():
            box.setChecked(check)
        self._sync()

    def _sync(self, *_args) -> None:
        count = len(self._checked())
        self.all_box.setChecked(count == len(self.boxes))
        self.apply_button.setEnabled(count > 0)  # nothing ticked would hide every row

    def _apply(self) -> None:
        checked = self._checked()
        self._finish(None if len(checked) == len(self.boxes) else checked)

    def _finish(self, selection) -> None:
        self.close()
        self.applied.emit(selection)
