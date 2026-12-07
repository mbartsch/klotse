"""The optional fleet-level overview for open clusters."""

import re
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QScrollArea, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import theme


class ClusterOverview(QWidget):
    """A compact, read-only operations table backed by the open workspaces."""

    open_requested = Signal(str)
    refresh_requested = Signal(str)
    refresh_all_requested = Signal()

    HEADERS = ("Cluster", "State", "Nodes ready / total", "Pods running / pending", "CPU", "Memory", "Version",
               "Failing pods", "Warning events", "Updated")

    LAYOUT_KEY = "all_clusters/layout"
    CARD_COLUMNS = 3  # shortcut: fixed width grid, make it follow the page width if people run many clusters on wide screens

    def __init__(self, parent=None, settings=None):
        super().__init__(parent)
        self._settings = settings
        self.setObjectName("clusterOverview")
        self.setAccessibleName("All clusters overview")
        self._workspaces = {}
        self._names = {}
        self._rows = {}
        self._states = {}
        self._updated = {}
        self._hooks = set()
        self._cards = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(16)

        heading = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title = QLabel("All clusters")
        title.setObjectName("pageTitle")
        title_font = title.font()
        title_font.setPointSizeF(18)
        title_font.setBold(True)
        title.setFont(title_font)
        title_box.addWidget(title)
        self.subtitle = QLabel("A live operating view of every connected cluster")
        self.subtitle.setStyleSheet(f"color: {theme.MUTED};")
        title_box.addWidget(self.subtitle)
        heading.addLayout(title_box)
        heading.addStretch(1)
        self.refresh_button = QPushButton("Refresh all")
        self.refresh_button.setToolTip("Refresh the overview for every connected cluster")
        self.refresh_button.clicked.connect(self.refresh_all_requested)
        heading.addWidget(self.refresh_button)
        self.fit_button = QPushButton("Fit columns")
        self.fit_button.setToolTip("Fit column widths to their contents")
        self.fit_button.clicked.connect(self.fit_columns)
        heading.addWidget(self.fit_button)
        self.table_button = QPushButton("Table")
        self.cards_button = QPushButton("Cards")
        self.table_button.setToolTip("Show the clusters as rows")
        self.cards_button.setToolTip("Show one card per cluster")
        self._layout_group = QButtonGroup(self)
        for button in (self.table_button, self.cards_button):
            button.setCheckable(True)
            self._layout_group.addButton(button)
            heading.addWidget(button)
        self.table_button.clicked.connect(lambda: self.set_layout("table"))
        self.cards_button.clicked.connect(lambda: self.set_layout("cards"))
        root.addLayout(heading)

        self.summary = QLabel()
        self.summary.setObjectName("fleetSummary")
        self.summary.setStyleSheet(f"color: {theme.MUTED}; padding: 8px 0;")
        root.addWidget(self.summary)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter connected clusters…")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Filter all clusters")
        self.search.textChanged.connect(self._filter)
        root.addWidget(self.search)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.setObjectName("clusterOverviewTable")
        self.table.setAccessibleName("Connected cluster summary")
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setMinimumSectionSize(100)
        self.table.itemSelectionChanged.connect(self._show_detail)
        self.table.cellDoubleClicked.connect(lambda row, _column: self._open_row(row))
        self.cards_page = QWidget()
        self.cards_page.setObjectName("clusterCards")
        self.cards_grid = QGridLayout(self.cards_page)
        self.cards_grid.setContentsMargins(0, 0, 0, 0)
        self.cards_grid.setSpacing(12)
        cards_scroll = QScrollArea()
        cards_scroll.setWidgetResizable(True)
        cards_scroll.setFrameShape(QFrame.NoFrame)
        cards_scroll.setWidget(self.cards_page)
        self.views = QStackedWidget()
        self.views.addWidget(self.table)
        self.views.addWidget(cards_scroll)
        root.addWidget(self.views, 1)

        self.detail = QFrame()
        self.detail.setObjectName("clusterOverviewDetail")
        self.detail.setStyleSheet(f"QFrame#clusterOverviewDetail {{ background: {theme.BASE}; border: 1px solid {theme.BORDER}; border-radius: 8px; }}")
        detail_layout = QGridLayout(self.detail)
        detail_layout.setContentsMargins(14, 10, 14, 10)
        detail_layout.setHorizontalSpacing(20)
        self.detail_title = QLabel("Select a cluster")
        self.detail_title.setStyleSheet(f"font-weight: 600; color: {theme.TEXT};")
        self.detail_text = QLabel("Choose a row to see its current totals and actions.")
        self.detail_text.setStyleSheet(f"color: {theme.MUTED};")
        self.detail_text.setWordWrap(True)
        self.open_button = QPushButton("Open cluster")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)
        self.refresh_cluster_button = QPushButton("Refresh cluster")
        self.refresh_cluster_button.setEnabled(False)
        self.refresh_cluster_button.clicked.connect(self._refresh_selected)
        detail_layout.addWidget(self.detail_title, 0, 0)
        detail_layout.addWidget(self.detail_text, 1, 0)
        detail_layout.addWidget(self.open_button, 0, 1, 2, 1)
        detail_layout.addWidget(self.refresh_cluster_button, 0, 2, 2, 1)
        detail_layout.setColumnStretch(0, 1)
        root.addWidget(self.detail)

        self._apply_table_style()
        self._set_summary()
        saved = self._settings.value(self.LAYOUT_KEY, "table") if self._settings is not None else "table"
        self.set_layout(saved if saved in ("table", "cards") else "table")

    def layout_name(self):
        return "cards" if self.views.currentIndex() == 1 else "table"

    def set_layout(self, name):
        """Show the table or the cards; the choice is kept between starts when the page has a settings store."""
        cards = name == "cards"
        self.views.setCurrentIndex(1 if cards else 0)
        (self.cards_button if cards else self.table_button).setChecked(True)
        self.fit_button.setEnabled(not cards)
        if self._settings is not None:
            self._settings.setValue(self.LAYOUT_KEY, "cards" if cards else "table")

    def _apply_table_style(self):
        self.table.setStyleSheet(
            f"QTableWidget {{ border: 1px solid {theme.BORDER}; background: {theme.BASE}; gridline-color: {theme.BORDER}; }}"
            f" QTableWidget::item {{ padding: 7px; }}"
            f" QTableWidget::item:selected {{ background: {theme.SELECTED_ROW}; color: {theme.TEXT}; }}"
            f" QHeaderView::section {{ background: {theme.BG}; color: {theme.MUTED}; border: 0; border-bottom: 1px solid {theme.BORDER}; padding: 8px; }}"
        )

    def fit_columns(self):
        """Fit the visible table columns to their current contents."""
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)

    def set_workspaces(self, workspaces, names=None):
        self._workspaces = dict(workspaces)
        self._names = dict(names or {})
        for context, workspace in self._workspaces.items():
            if workspace not in self._hooks:
                workspace.overview_updated.connect(lambda data, c=context: self.set_cluster_data(c, data))
                workspace.state.connect(lambda state, c=context: self.set_cluster_state(c, state))
                self._hooks.add(workspace)
            data = getattr(getattr(workspace, "overview", None), "_data", None)
            if data is not None:
                self.set_cluster_data(context, data)
            elif context not in self._states:
                self._states[context] = "Loading"
        for context in list(self._states):
            if context not in self._workspaces:
                self._states.pop(context, None)
                self._rows.pop(context, None)
                self._updated.pop(context, None)
        self._rebuild()

    def set_cluster_state(self, context, state):
        self._states[context] = {"connected": "Healthy", "connecting": "Loading", "failed": "Offline"}.get(state, state.title())
        self._rebuild()

    def set_cluster_data(self, context, data):
        counts = (data or {}).get("counts") or {}
        self._rows[context] = {
            "nodes_ready": int(counts.get("nodes_ready", 0) or 0),
            "nodes": int(counts.get("nodes", 0) or 0),
            "running": int(counts.get("running", 0) or 0),
            "pending": int(counts.get("pending", 0) or 0),
            "failed": int(counts.get("failed", 0) or 0),
            "warnings": int(counts.get("warnings", 0) or 0),
            "cpu": _usage(counts, "cpu", data, "cores", 1),
            "memory": _usage(counts, "memory", data, "GiB", 1),
            "version": _versions((data or {}).get("nodes") or ()),
        }
        values = self._rows[context]
        attention = values["failed"] or values["warnings"] or values["pending"] or values["nodes_ready"] < values["nodes"]
        self._states[context] = "Needs attention" if attention else "Healthy"
        self._updated[context] = datetime.now().strftime("%H:%M:%S")
        self._rebuild()

    def _rebuild(self):
        selected = self._selected_context()
        self.table.setRowCount(0)
        for context in self._workspaces:
            row = self.table.rowCount()
            self.table.insertRow(row)
            state = self._states.get(context, "Loading")
            cells = self._cells(context)
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, context)
                if column == 1:
                    item.setForeground(QColor(_state_color(state)))
                self.table.setItem(row, column, item)
        self._filter(self.search.text())
        if selected:
            for row in range(self.table.rowCount()):
                if self.table.item(row, 0).data(Qt.UserRole) == selected:
                    self.table.selectRow(row)
                    break
        self._set_summary()

    def _cells(self, context):
        """The texts of one cluster's row, in HEADERS order; the cards show the same values."""
        values = self._rows.get(context, {})
        name = self._names.get(context, context)
        state = self._states.get(context, "Loading")
        return (name, state,
                f"{values.get('nodes_ready', 0)} / {values.get('nodes', 0)}" if values else "—",
                f"{values.get('running', 0)} / {values.get('pending', 0)}" if values else "—",
                values.get("cpu") or "—", values.get("memory") or "—", values.get("version") or "—",
                str(values.get("failed", 0)) if values else "—", str(values.get("warnings", 0)) if values else "—",
                self._updated.get(context, "—"))

    def _rebuild_cards(self):
        """One card per cluster the filter shows, in table order; the table's selection is the card selection."""
        while self.cards_grid.count():
            widget = self.cards_grid.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()  # a card may be inside its own click handler
        self._cards = {}
        shown = [self.table.item(row, 0).data(Qt.UserRole) for row in range(self.table.rowCount())
                 if not self.table.isRowHidden(row)]
        for index, context in enumerate(shown):
            card = _ClusterCard(context, self._cells(context), self)
            self._cards[context] = card
            self.cards_grid.addWidget(card, index // self.CARD_COLUMNS, index % self.CARD_COLUMNS)
        self.cards_grid.setRowStretch(self.cards_grid.rowCount(), 1)
        self._mark_selected_card()

    def _mark_selected_card(self):
        selected = self._selected_context()
        for context, card in self._cards.items():
            card.set_selected(context == selected)

    def select_cluster(self, context):
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) == context:
                self.table.selectRow(row)
                return

    def _set_summary(self):
        healthy = sum(self._states.get(c) == "Healthy" for c in self._workspaces)
        attention = sum(self._states.get(c) == "Needs attention" for c in self._workspaces)
        offline = sum(self._states.get(c) == "Offline" for c in self._workspaces)
        nodes = sum(v.get("nodes", 0) for v in self._rows.values())
        pods = sum(v.get("running", 0) + v.get("pending", 0) + v.get("failed", 0) for v in self._rows.values())
        self.summary.setText(f"{len(self._workspaces)} connected  ·  {healthy} healthy  ·  {attention} needs attention  ·  {offline} offline  ·  {nodes:,} nodes  ·  {pods:,} pods")

    def _filter(self, text):
        needle = (text or "").strip().casefold()
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 0).text().casefold()
            self.table.setRowHidden(row, bool(needle and needle not in name))
        self._rebuild_cards()

    def _selected_context(self):
        items = self.table.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def _show_detail(self):
        context = self._selected_context()
        self._mark_selected_card()
        if not context:
            self.detail_title.setText("Select a cluster")
            self.detail_text.setText("Choose a row to see its current totals and actions.")
            self.open_button.setEnabled(False)
            self.refresh_cluster_button.setEnabled(False)
            return
        values = self._rows.get(context, {})
        name = self._names.get(context, context)
        self.detail_title.setText(name)
        self.detail_text.setText(f"{values.get('nodes_ready', 0)} of {values.get('nodes', 0)} nodes ready  ·  "
                                 f"{values.get('running', 0)} running / {values.get('pending', 0)} pending pods  ·  "
                                 f"{values.get('failed', 0)} failed pods  ·  {values.get('warnings', 0)} warning events  ·  "
                                 f"CPU {values.get('cpu') or '—'}  ·  memory {values.get('memory') or '—'}  ·  "
                                 f"Kubernetes {values.get('version') or '—'}")
        self.open_button.setEnabled(context in self._workspaces)
        self.refresh_cluster_button.setEnabled(context in self._workspaces)

    def _open_row(self, row):
        context = self.table.item(row, 0).data(Qt.UserRole)
        if context:
            self.open_requested.emit(context)

    def _open_selected(self):
        context = self._selected_context()
        if context:
            self.open_requested.emit(context)

    def _refresh_selected(self):
        context = self._selected_context()
        if context:
            self.refresh_requested.emit(context)


def _usage(counts, key, data, unit, digits):
    """'used / allocatable unit (n%)' when metrics-server answered, else the nodes' allocatable total, else ''."""
    pair = (counts.get("usage") or {}).get(key)
    if pair and pair[1]:
        used, total = pair
        return f"{used:.{digits}f} / {total:.{digits}f} {unit} ({used / total:.0%})"
    nodes = (data or {}).get("nodes") or ()
    total = sum(getattr(n, key, 0) or 0 for n in nodes)
    return f"{total:.{digits}f} {unit}" if total else ""


def _versions(nodes):
    """The nodes' kubelet versions: one version, or the lowest–highest range when they differ."""
    found = sorted({n.version for n in nodes if getattr(n, "version", "")},
                   key=lambda v: [int(x) for x in re.findall(r"\d+", v)])
    if not found:
        return ""
    return found[0] if len(found) == 1 else f"{found[0]} – {found[-1]}"


def _state_color(state):
    return theme.OK if state == "Healthy" else theme.WARN if state in ("Loading", "Needs attention") else theme.BAD


class _ClusterCard(QFrame):
    """One cluster's tile: name, coloured state, then the table's other columns as label: value lines."""

    def __init__(self, context, cells, page):
        super().__init__(page.cards_page)
        self.context = context
        self._page = page
        self.setObjectName("clusterCard")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f"{cells[0]}: {cells[1]}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        title = QLabel(cells[0])
        title.setStyleSheet(f"font-weight: 600; color: {theme.TEXT}; border: 0;")
        layout.addWidget(title)
        state = QLabel(cells[1])
        state.setStyleSheet(f"color: {_state_color(cells[1])}; border: 0;")
        layout.addWidget(state)
        facts = QGridLayout()
        facts.setHorizontalSpacing(12)
        for row, (header, text) in enumerate(zip(page.HEADERS[2:], cells[2:])):
            label = QLabel(header)
            label.setStyleSheet(f"color: {theme.MUTED}; border: 0;")
            value = QLabel(text)
            value.setStyleSheet(f"color: {theme.TEXT}; border: 0;")
            facts.addWidget(label, row, 0)
            facts.addWidget(value, row, 1)
        facts.setColumnStretch(1, 1)
        layout.addLayout(facts)
        self.set_selected(False)

    def set_selected(self, selected):
        background = theme.SELECTED_ROW if selected else theme.BASE
        self.setStyleSheet(f"QFrame#clusterCard {{ background: {background}; border: 1px solid {theme.BORDER}; border-radius: 8px; }}"
                           f" QFrame#clusterCard:focus {{ border-color: {theme.TEXT}; }}")

    def mousePressEvent(self, event):
        self._page.select_cluster(self.context)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._page.open_requested.emit(self.context)

    def focusInEvent(self, event):
        self._page.select_cluster(self.context)
        super().focusInEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._page.open_requested.emit(self.context)
        else:
            super().keyPressEvent(event)
