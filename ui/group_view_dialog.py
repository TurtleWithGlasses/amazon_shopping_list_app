"""Group comparison view (Phase 34): members side by side + combined price graph."""
from datetime import datetime, timezone
from functools import partial

import pyqtgraph as pg
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import datastore as repo
from services.timescales import DEFAULT_TIMESCALE, TIMESCALE_LABELS, since_for
from ui.change_cell import add_period_actions, change_header, change_item
from ui.db_worker import db
from ui.formatting import format_price
from ui.graph_style import LINE_COLORS, style_plot
from ui.image_cache import THUMB_SIZE, ImageLoader, thumbnail_label
from ui.logos import _domain_key, logo_pixmap
from ui.theme import STOP_BUTTON_QSS, link_color
from ui import ui_state

_HISTORY_CHUNK = 8  # products whose history is loaded per background step
_CHEAPEST = QColor("#2e9e44")  # green: the lowest-priced member

# columns
(_COL_SWATCH, _COL_LOGO, _COL_IMAGE, _COL_NAME, _COL_SITE, _COL_PRICE, _COL_CHANGE,
 _COL_LOW) = range(8)


def _site_name(url: str) -> str:
    return _domain_key(url).capitalize()


class GroupViewDialog(QDialog):
    def __init__(self, group_id: int, group_name: str, parent=None, on_changed=None,
                 on_refresh=None, on_edit=None, on_refresh_many=None, on_stop=None,
                 on_period=None, images=None):
        super().__init__(parent)
        self.group_id = group_id
        self.group_name = group_name
        self._on_changed = on_changed  # called after a delete so the caller refreshes
        self._on_refresh = on_refresh  # re-scrape one product (main window handler)
        self._on_edit = on_edit        # edit name / URL / target (main window handler)
        self._on_refresh_many = on_refresh_many  # refresh a list of products as one batch
        self._on_stop = on_stop        # stop the running refresh (main window)
        self._on_period = on_period    # change the Change column's period (main window)
        # Product thumbnails: share the main window's loader (already-loaded
        # images show instantly), or use our own when opened standalone.
        self._images = images if images is not None else ImageLoader(self)
        self._refresh_state = (False, "")  # (refreshing, "done/total"), pushed by main
        self.refresh_button = None
        # Products unticked in the left column are left off the graph. Stored as
        # the *hidden* ids per group, so newly added products show by default.
        self._hidden = self._load_hidden()
        self._closed = False
        self.members = []
        self._groups = []       # every group as (id, name), for "Move to group"
        # Price history, loaded in the background a few products at a time:
        self._points = {}       # product id -> [(timestamp, price)], oldest first
        self._points_since = None  # how far back _points goes (0 = all of it)
        self._history_run = 0   # bumped to abandon a load that is still going
        self._history_note = ""  # shown in place of the graph until it's loaded
        # graph window; remembered between sessions and kept across rebuilds
        self._timescale = ui_state.value("group_view/timescale", DEFAULT_TIMESCALE)
        if self._timescale not in TIMESCALE_LABELS:
            self._timescale = DEFAULT_TIMESCALE
        self.setWindowTitle(f"Group — {group_name}")
        self.resize(920, 680)
        ui_state.restore_geometry(self, "group_view")  # last size / position
        self._layout = QVBoxLayout(self)
        self._layout.addWidget(QLabel("Loading…"))
        self._populate()

    def reload_view(self) -> None:
        """Public hook: rebuild the table + graph (e.g. after a refresh lands)."""
        self._populate()

    def _populate(self) -> None:
        """Load the group's members, then rebuild the table + graph. Called on open
        and after anything changed (it sees writes submitted before it)."""
        group_id = self.group_id
        db.run(lambda: (repo.group_members(group_id), repo.group_memberships()[0]),
               self._on_members, self._on_members_failed,
               key=("group_view", id(self)), owner=self)

    def _on_members_failed(self, exc) -> None:
        self._history_run += 1
        self._clear()
        self._layout.addWidget(QLabel(f"Couldn't load this group: {exc}"))

    def _on_members(self, result) -> None:
        if self._closed:
            return
        members, self._groups = result
        # Cheapest first (products without a price sort to the bottom).
        members.sort(key=lambda m: (m.last_price is None, m.last_price or 0.0))
        self.members = members
        self._points = {}  # data may have changed (e.g. a refresh landed)
        self._load_history()  # before building, so the graph starts as "Loading…"
        self._build()

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())
        self.refresh_button = None

    def _build(self) -> None:
        """(Re)build the members table + graph from what is loaded."""
        self._clear()
        members = self.members
        # One color per member (in this sorted order) — shared by the row swatch
        # and the graph line so they're easy to match.
        self._colors = {m.id: LINE_COLORS[i % len(LINE_COLORS)]
                        for i, m in enumerate(members)}
        priced = [m for m in members if m.last_price is not None]
        self._cheapest_id = priced[0].id if priced else None

        if not members:
            self._layout.addWidget(QLabel("This group has no products yet."))
            return

        top = QHBoxLayout()
        intro = QLabel(
            f"<b>{self.group_name}</b> — {len(members)} product(s); cheapest first, "
            "highlighted in green. Click a name to open it; right-click to move or delete."
        )
        intro.setWordWrap(True)
        top.addWidget(intro, 1)
        if self._on_refresh_many is not None:
            self.refresh_button = QPushButton()
            self.refresh_button.setObjectName("primary")
            self.refresh_button.clicked.connect(self._on_refresh_button)
            top.addWidget(self.refresh_button)
            self._apply_refresh_state()
        self._layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._build_table())
        splitter.addWidget(self._build_graph_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([230, 380])
        ui_state.remember_splitter(splitter, "group_view")  # table / graph split
        self._layout.addWidget(splitter, 1)

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()
        layout.deleteLater()

    # --- refresh this group -------------------------------------------------

    def set_refresh_state(self, refreshing: bool, progress: str = "") -> None:
        """Called by the main window whenever a refresh starts / progresses / ends."""
        self._refresh_state = (refreshing, progress)
        self._apply_refresh_state()

    def _apply_refresh_state(self) -> None:
        button = self.refresh_button
        if button is None:
            return
        refreshing, progress = self._refresh_state
        if refreshing:
            button.setText(f"Stop  ({progress})" if progress else "Stop")
            button.setToolTip("Stop the refresh (results already fetched are kept)")
            button.setStyleSheet(STOP_BUTTON_QSS)
        else:
            button.setText("Refresh group")
            button.setToolTip("Re-check every product in this group now")
            button.setStyleSheet("")

    def _on_refresh_button(self) -> None:
        if self._refresh_state[0]:
            if self._on_stop is not None:
                self._on_stop()
        elif self.members:
            self._on_refresh_many([m.id for m in self.members])

    # --- members table -----------------------------------------------------

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, 8)
        self.table = table
        table.setHorizontalHeaderLabels(["", "", "", "Product", "Site", "Price", self._change_header_text(), "30-day low"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.verticalHeader().setDefaultSectionSize(THUMB_SIZE + 10)
        header = table.horizontalHeader()
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(_COL_SWATCH, 34)
        table.setColumnWidth(_COL_LOGO, 76)
        table.setColumnWidth(_COL_IMAGE, THUMB_SIZE + 16)
        table.setColumnWidth(_COL_SITE, 110)
        table.setColumnWidth(_COL_PRICE, 130)
        table.setColumnWidth(_COL_CHANGE, 90)
        table.setColumnWidth(_COL_LOW, 130)
        table.cellClicked.connect(self._open_link)
        table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._show_row_menu)

        for product in self.members:
            row = table.rowCount()
            table.insertRow(row)
            cheapest = product.id == self._cheapest_id

            # Checkbox on the line's color: ticked = drawn on the graph.
            swatch = QTableWidgetItem()
            swatch.setBackground(QColor(self._colors[product.id]))  # matches graph line
            swatch.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            swatch.setCheckState(Qt.CheckState.Unchecked if product.id in self._hidden
                                 else Qt.CheckState.Checked)
            swatch.setData(Qt.ItemDataRole.UserRole, product.id)
            swatch.setToolTip("Show this product on the graph")
            table.setItem(row, _COL_SWATCH, swatch)

            logo = QLabel()
            logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pm = logo_pixmap(product, 64, 30)
            if pm is not None:
                logo.setPixmap(pm)
            table.setCellWidget(row, _COL_LOGO, logo)
            table.setCellWidget(row, _COL_IMAGE, thumbnail_label(self._images, product))

            name_item = QTableWidgetItem(("⭐ " if cheapest else "") + (product.name or product.url))
            name_item.setData(Qt.ItemDataRole.UserRole, product.url)
            name_item.setForeground(link_color())
            font = name_item.font(); font.setUnderline(True); name_item.setFont(font)
            name_item.setToolTip(f"Open: {product.url}")
            table.setItem(row, _COL_NAME, name_item)

            table.setItem(row, _COL_SITE, QTableWidgetItem(_site_name(product.url)))

            price_item = QTableWidgetItem(format_price(product.last_price, product.currency))
            price_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if cheapest:
                price_item.setForeground(_CHEAPEST)
                f = price_item.font(); f.setBold(True); price_item.setFont(f)
            table.setItem(row, _COL_PRICE, price_item)
            table.setItem(row, _COL_CHANGE, change_item(product))

            low_item = QTableWidgetItem(self._low_text(product))
            low_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, _COL_LOW, low_item)
        ui_state.remember_header(table.horizontalHeader(), "group_view")  # column widths
        table.itemChanged.connect(self._on_item_changed)  # after filling: user ticks only
        return table

    # --- Change period (shared with the main table and cart) ------------------

    def _change_header_text(self) -> str:
        # ▾ hints that clicking opens the period menu (only when it can)
        return f"{change_header()} ▾" if self._on_period is not None else change_header()

    def _on_header_clicked(self, col: int) -> None:
        if col != _COL_CHANGE or self._on_period is None:
            return
        menu = QMenu(self)
        add_period_actions(menu, self._set_period)
        header = self.table.horizontalHeader()
        pos = QPoint(header.sectionViewportPosition(_COL_CHANGE), header.height())
        menu.exec(header.mapToGlobal(pos))

    def _set_period(self, key: str) -> None:
        """The main window applies it everywhere (saved, main table + cart follow);
        then rebuild this view with the new values and header."""
        self._on_period(key)
        self._build()

    def _open_link(self, row: int, col: int) -> None:
        if col != _COL_NAME:
            return
        item = self.table.item(row, _COL_NAME)
        url = item.data(Qt.ItemDataRole.UserRole) if item else None
        if url:
            QDesktopServices.openUrl(QUrl(url))

    # --- delete a product from the group + main list -----------------------

    def _show_row_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.members):  # rows are in self.members order
            return
        product = self.members[row]
        menu = QMenu(self)

        # Move to another group (or a new one).
        move_menu = menu.addMenu("Move to group")
        others = [g for g in self._groups if g[0] != self.group_id]
        for group_id, name in others:
            move_menu.addAction(name, partial(self._move, product, group_id))
        if others:
            move_menu.addSeparator()
        move_menu.addAction("New group…", partial(self._move_to_new, product))

        menu.addAction("Remove from group", partial(self._remove_from_group, product))
        menu.addAction("Add to cart", partial(self._add_to_cart, product))
        if self._on_refresh is not None:
            menu.addAction("Refresh", partial(self._refresh, product))
        if self._on_edit is not None:
            menu.addAction("Edit", partial(self._edit, product))
        menu.addSeparator()
        menu.addAction("Delete", lambda: self._delete(product))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _edit(self, product) -> None:
        """Open the main window's edit dialog over this view, then rebuild so a
        changed name / URL / target shows here right away."""
        self._on_edit(product.id, parent=self)
        self._populate()

    def _refresh(self, product) -> None:
        """Re-scrape one product via the main window; when it finishes, the main
        window rebuilds this view (reload_view) so the new price shows here."""
        self._on_refresh(product.id)

    def _remove_from_group(self, product) -> None:
        """Take the product out of this group only (it stays tracked, in the main
        list, in any other groups, and in the cart)."""
        group_id = self.group_id
        db.run(lambda: repo.remove_from_group(group_id, product.id),
               what="remove from the group")
        self._populate()  # rebuild without the product

    def _add_to_cart(self, product) -> None:
        """Add the product to the shopping cart immediately (no-op if already in)."""
        db.run(lambda: repo.add_to_cart(product.id), what="add to the cart")

    def _move(self, product, target_group_id) -> None:
        """Move a product out of this group and into another (the product stays
        tracked; only its group membership changes)."""
        self._move_with(product, lambda: target_group_id)

    def _move_with(self, product, get_target) -> None:
        source = self.group_id

        def move():
            # Add first: if the second step fails, the product isn't lost from both.
            repo.add_to_group(get_target(), product.id)  # no-op if already a member
            repo.remove_from_group(source, product.id)

        db.run(move, what="move the product")
        self._populate()  # this group loses the product; the main list is unchanged

    def _move_to_new(self, product) -> None:
        name, ok = QInputDialog.getText(self, "New group", "Group name:")
        if ok and name.strip():
            self._move_with(product, lambda: repo.create_group(name.strip()).id)

    def _delete(self, product) -> None:
        confirm = QMessageBox.question(
            self, "Delete product",
            f"Remove '{product.name or product.url}' from this group and your list?\n\n"
            "Its price history is kept — re-adding the same link later restores it.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        # Soft-deletes it from the list; that also takes it out of every group.
        db.run(lambda: repo.delete_product(product.id), what="delete the product")
        if self._on_changed is not None:
            self._on_changed()   # let the main window refresh its table
        self._populate()         # rebuild this view without the product

    @staticmethod
    # --- combined graph ----------------------------------------------------

    @staticmethod
    def _fmt_time(ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M")

    def _build_graph_panel(self) -> QWidget:
        """Timescale dropdown (same options as a product's graph) above the
        combined graph; changing it redraws only the graph."""
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 6, 0, 0)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Timescale:"))
        self.timescale = QComboBox()
        self.timescale.addItems(TIMESCALE_LABELS)
        self.timescale.setCurrentText(self._timescale)
        self.timescale.currentTextChanged.connect(self._on_timescale_changed)
        controls.addWidget(self.timescale)
        controls.addStretch(1)
        select_all = QPushButton("Select all")
        select_all.setToolTip("Show every product on the graph")
        select_all.clicked.connect(lambda: self._set_all_shown(True))
        controls.addWidget(select_all)
        select_none = QPushButton("Deselect all")
        select_none.setToolTip("Hide every product from the graph")
        select_none.clicked.connect(lambda: self._set_all_shown(False))
        controls.addWidget(select_none)
        box.addLayout(controls)
        self._graph_box = box
        self._graph = self._build_graph()
        box.addWidget(self._graph, 1)
        return panel

    def _on_timescale_changed(self, label: str) -> None:
        self._timescale = label
        ui_state.set_value("group_view/timescale", label)
        if not self._covers(self._history_start()):
            self._load_history()
        self._redraw_graph()

    def _redraw_graph(self) -> None:
        old = self._graph
        self._graph = self._build_graph()
        self._graph_box.replaceWidget(old, self._graph)
        old.deleteLater()

    # --- which products are on the graph (saved per group) -------------------

    def _hidden_key(self) -> str:
        return f"group_view/hidden/{self.group_id}"

    def _load_hidden(self) -> set:
        raw = ui_state.value(self._hidden_key(), "") or ""
        if isinstance(raw, (list, tuple)):  # QSettings may hand back a list
            raw = ",".join(str(x) for x in raw)
        return {int(x) for x in str(raw).split(",") if x.strip().isdigit()}

    def _save_hidden(self) -> None:
        member_ids = {m.id for m in self.members}
        self._hidden &= member_ids  # forget products no longer in the group
        ui_state.set_value(self._hidden_key(), ",".join(str(i) for i in sorted(self._hidden)))

    def _on_item_changed(self, item) -> None:
        if item.column() != _COL_SWATCH:
            return
        product_id = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._hidden.discard(product_id)
        else:
            self._hidden.add(product_id)
        self._save_hidden()
        self._redraw_graph()

    def _set_all_shown(self, shown: bool) -> None:
        self._hidden = set() if shown else {m.id for m in self.members}
        state = Qt.CheckState.Checked if shown else Qt.CheckState.Unchecked
        self.table.blockSignals(True)  # one redraw, not one per row
        for row in range(self.table.rowCount()):
            item = self.table.item(row, _COL_SWATCH)
            if item is not None:
                item.setCheckState(state)
        self.table.blockSignals(False)
        self.table.viewport().update()
        self._save_hidden()
        self._redraw_graph()

    # --- price history (30-day low + graph) -----------------------------------

    @staticmethod
    def _cutoff(since) -> float:
        """A naive-UTC cutoff as a timestamp; 0 for "all time"."""
        return 0.0 if since is None else since.replace(tzinfo=timezone.utc).timestamp()

    def _history_start(self) -> float:
        """How far back is needed: the graph's timescale, and 30 days for the low."""
        return min(self._cutoff(since_for(self._timescale)),
                   self._cutoff(since_for("1 Month")))

    def _covers(self, start: float) -> bool:
        # A minute's slack: "1 month ago" moves on while the window is open.
        return self._points_since is not None and self._points_since <= start + 60

    def _load_history(self) -> None:
        """Load every member's history once, a few products per step, so other work
        can run in between; the lows fill in on the way and the graph at the end."""
        self._history_run += 1
        self._points_since = self._history_start()
        self._load_history_step(self._history_run, 0)

    def _load_history_step(self, run, start) -> None:
        ids = [m.id for m in self.members]
        if start >= len(ids):
            self._history_note = ""
            return
        self._history_note = f"Loading price history… {start}/{len(ids)}"
        chunk = ids[start:start + _HISTORY_CHUNK]
        since = (datetime.fromtimestamp(self._points_since, timezone.utc)
                 if self._points_since else None)

        def load():
            return {pid: [(h.captured_at.replace(tzinfo=timezone.utc).timestamp(), h.price)
                          for h in repo.get_price_history(pid, since=since)
                          if h.price is not None]
                    for pid in chunk}

        db.run(load, partial(self._on_history, run, start + len(chunk)),
               partial(self._on_history_failed, run), owner=self, background=True)

    def _on_history(self, run, loaded, points) -> None:
        if run != self._history_run:
            return
        self._points.update(points)
        for row, member in enumerate(self.members):  # rows are in self.members order
            if member.id in points:
                self.table.item(row, _COL_LOW).setText(self._low_text(member))
        self._load_history_step(run, loaded)
        self._redraw_graph()

    def _on_history_failed(self, run, exc) -> None:
        if run != self._history_run:
            return
        self._points_since = None  # incomplete: changing the timescale tries again
        self._history_note = f"Couldn't load the price history: {exc}"
        self._redraw_graph()

    def _low_text(self, product) -> str:
        """The lowest price in the last 30 days ("…" until it's loaded)."""
        if product.id not in self._points:
            return "…"
        since = self._cutoff(since_for("1 Month"))
        prices = [price for ts, price in self._points[product.id] if ts >= since]
        return format_price(min(prices), product.currency) if prices else "—"

    def _build_graph(self):
        if self._history_note:
            note = QLabel(self._history_note)
            note.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return note

        axis = pg.DateAxisItem(orientation="bottom")
        plot = pg.PlotWidget(axisItems={"bottom": axis})
        t = style_plot(plot)
        plot.setLabel("left", "Price", color=t["subtext"])
        plot.addLegend(offset=(10, 10), labelTextColor=t["text"])

        shown = [m for m in self.members if m.id not in self._hidden]
        if not shown:
            empty = QLabel("No products selected — tick a product (or Select all) "
                           "to show it on the graph.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return empty

        plotted = False
        since = self._cutoff(since_for(self._timescale))
        for product in shown:
            points = [p for p in self._points.get(product.id, ()) if p[0] >= since]
            if not points:
                continue
            xs = [t for t, _ in points]
            ys = [p for _, p in points]
            color = self._colors[product.id]
            site = _site_name(product.url)  # which store this line belongs to
            plot.plot(xs, ys, pen=pg.mkPen(color, width=2),
                      name=f"{site} · {(product.name or product.url)[:28]}")
            # Hoverable points so the user can read site + product + price + time.
            cur = product.currency or ""
            name = (product.name or product.url)[:40]
            tips = [f"{site}\n{name}\n{format_price(p, cur)}\n{self._fmt_time(t)}"
                    for t, p in points]
            scatter = pg.ScatterPlotItem(
                x=xs, y=ys, size=6,
                brush=pg.mkBrush(color), pen=pg.mkPen(t["base"], width=0.5),
                hoverable=True, hoverSize=12, hoverPen=pg.mkPen(t["text"], width=1),
                data=tips, tip=lambda x, y, data: data,
            )
            plot.addItem(scatter)
            plotted = True

        if plotted:
            return plot
        empty = QLabel("No price history for this timescale yet.")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return empty

    def done(self, result) -> None:
        self._closed = True
        self._history_run += 1  # stop loading history nobody will see
        ui_state.save_geometry(self, "group_view")
        super().done(result)
