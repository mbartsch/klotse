from PySide6.QtCore import QItemSelectionModel, QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QInputDialog, QMenu, QMessageBox, QSizePolicy, QTreeWidget, QTreeWidgetItem

from .cluster_groups import clean_path, inside, leaf_name, parent_path
from .group_suggest import SuggestGroupsDialog
from . import theme

ACTIVE_STATES = ("connecting", "connected")  # shown in the Connected section
def state_color(state):
    """A state's dot colour, read from the current theme when drawn (#501: the fixed hex values ignored a theme change)."""
    return {"idle": theme.MUTED, "connecting": theme.WARN, "connected": theme.OK, "failed": theme.BAD}[state]

def row_height(px):
    """A tree row is never shorter than its text plus a margin, so a larger system font does not clip it (#501)."""
    app = QApplication.instance()
    text = QFontMetrics(app.font()).height() + 8 if app is not None else 0
    return max(px, text)

STATE_SHAPES = {"idle": "hollow", "connecting": "ring", "connected": "dot", "failed": "square"}  # not colour alone (#498)

# Shown under the connected cluster, Lens order. A leaf is (key, label); a group is
# (label, [leaves], expanded_by_default).
VIEWS = [
    ("overview", "Overview"),
    ("nodes", "Nodes"),
    ("Workloads", [("workloads", "Overview"), ("pods", "Pods"), ("deployments", "Deployments"),
                   ("daemonsets", "DaemonSets"), ("statefulsets", "StatefulSets"),
                   ("replicasets", "ReplicaSets"), ("jobs", "Jobs"), ("cronjobs", "CronJobs"),
                   ("horizontalpodautoscalers", "Horizontal Pod Autoscalers")], False),
    ("Config", [("configmaps", "ConfigMaps"), ("secrets", "Secrets"), ("resourcequotas", "Resource Quotas"),
                ("limitranges", "Limit Ranges"), ("poddisruptionbudgets", "Pod Disruption Budgets"),
                ("priorityclasses", "Priority Classes"), ("validatingwebhookconfigurations", "Validating Webhooks"),
                ("mutatingwebhookconfigurations", "Mutating Webhooks"), ("leases", "Leases")], False),
    ("Network", [("services", "Services"), ("endpoints", "Endpoints"), ("endpointslices", "Endpoint Slices"),
                 ("ingresses", "Ingresses"), ("networkpolicies", "Network Policies")], False),
    ("Storage", [("persistentvolumeclaims", "Persistent Volume Claims"),
                 ("persistentvolumes", "Persistent Volumes"), ("storageclasses", "Storage Classes")], False),
    ("Access Control", [("serviceaccounts", "Service Accounts"), ("roles", "Roles"),
                        ("rolebindings", "Role Bindings"), ("clusterroles", "Cluster Roles"),
                        ("clusterrolebindings", "Cluster Role Bindings")], False),
    ("namespaces", "Namespaces"),
    ("events", "Events"),
    ("Helm", [("helm-releases", "Releases")], False),
    ("Custom Resources", [("crds", "Definitions"), ("crd-groups", "Groups")], False),
]


def dot_icon(color, shape="dot"):
    """A state mark: the colour, and a shape of its own so the state is not colour alone (#498): dot (connected), ring
    (connecting), hollow (disconnected), square (failed)."""
    pm = QPixmap(12, 12)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if shape == "ring":
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color), 2))
        p.drawEllipse(2, 2, 8, 8)
    elif shape == "hollow":
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color), 1.5))
        p.drawEllipse(2, 2, 8, 8)
    elif shape == "square":
        p.setBrush(QBrush(QColor(color)))
        p.setPen(Qt.NoPen)
        p.drawRect(1, 1, 10, 10)
    else:
        p.setBrush(QBrush(QColor(color)))
        p.setPen(Qt.NoPen)
        p.drawEllipse(1, 1, 10, 10)
    p.end()
    return QIcon(pm)


class Navigator(QTreeWidget):
    """Lens-style sidebar. Cluster rows name their connection state and retain a status icon;
    select clusters without changing connection state, then use the context menu to connect or disconnect.

    The Disconnected section can be organised in groups (nested folders, see cluster_groups.ClusterGroups): right-click
    it or a cluster to create groups, move clusters or get groups suggested from the context names. A connected cluster
    is listed flat under Connected and returns to its group when disconnected."""

    context_clicked = Signal(str)
    view_requested = Signal(str, str)  # context name, view key
    connect_requested = Signal(str)
    disconnect_requested = Signal(str)
    disconnect_all_requested = Signal()
    cancel_retry_requested = Signal(str)
    reconnect_requested = Signal(str)
    plugin_settings_requested = Signal(str, str)  # plugin id, context name: a plugin's settings for that cluster
    metrics_source_requested = Signal(str)  # context name: the Prometheus / VictoriaMetrics source for usage history
    sign_in_requested = Signal(str)  # context name: run the kubeconfig's sign-in helper in a terminal, then connect again
    config_requested = Signal(str)  # context name: show what the kubeconfig says about it, read-only
    alias_requested = Signal(str)  # rename the display alias for a cluster context
    remove_requested = Signal(object)  # (context names,): forget clusters added from the cloud (#815); the owner confirms
    groups_changed = Signal()  # the groups were edited; whoever owns the ClusterGroups saves them
    auto_refresh_requested = Signal(str)  # "pause", "enable" or "restore": auto-refresh on all open clusters (CONNECTED header menu)
    auto_refresh_clusters_requested = Signal(object, bool)  # [context names], enabled: the cluster menu's Enable/Disable entries

    ROLE_KIND = Qt.UserRole
    ROLE_KEY = Qt.UserRole + 1
    RESOURCE_GROUP = "resource_group"

    def __init__(self):
        super().__init__()
        self.setObjectName("navigator")
        self.setFrameShape(QFrame.NoFrame)
        self.setLineWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        # Focus belongs to the current row, painted below, rather than a frame
        # around the entire rail. Keep this local so application tree styles
        # cannot turn the rail into an outlined box.
        self.setStyleSheet("QTreeWidget#navigator, QTreeWidget#navigator:focus { border: 0; } "
                           "QTreeWidget#navigator::item { border: 0; }")
        self.setAccessibleName("Cluster and resource navigator")
        self.setToolTip("Ctrl-click to select multiple clusters; right-click a selected disconnected cluster to connect them together.")
        self.setAccessibleDescription("Ctrl-click multiple disconnected clusters, then right-click one of them and choose Connect selected clusters.")
        self.setMouseTracking(True)
        self._hover = QModelIndex()
        self.setHeaderHidden(True)
        self.setSelectionMode(QTreeWidget.ExtendedSelection)
        self._opening_cluster_row = False
        self.setIndentation(12)
        self.setUniformRowHeights(False)
        self._clusters = {}
        self._order = {}  # name -> position in the kubeconfig, so each section keeps a stable order
        self._states = {}
        self._failures = {}
        self._aliases = {}
        self.groups = None  # a ClusterGroups, or None for a plain list
        self.retry_pending = lambda _ctx: False
        self.plugin_entries = lambda context: []  # context -> [(entry key, menu text)] on connected clusters (set by the window)
        self.removable = None  # context -> bool: may "Remove from Klotse…" forget it (#815; set by the window)
        self._group_items = {}  # group path -> its folder item
        self._collapsed_clusters = None  # cluster name -> expanded before collapse_clusters, while collapsed
        self._connected_hdr = self._idle_hdr = None
        self._filter_text = ""
        self._read_only = set()  # contexts marked read-only: shown with a lock word, not only in the tab title (#498)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        self.itemClicked.connect(self._on_click)
        self.itemDoubleClicked.connect(self._on_double_click)
        self.itemActivated.connect(self._on_activate)  # Enter on a row (#498: keyboard use of the navigator)
        self._shown_views = {}  # context -> the view key its workspace shows, for a cluster expanded later (#825)
        self.itemExpanded.connect(self._on_expanded)

    def _style_item(self, item, kind):
        """Give each navigation level a theme-aware cue while keeping leaf rows compact."""
        item.setData(0, self.ROLE_KIND, kind)
        font = item.font(0)
        if kind == "header":
            font.setBold(True)
            font.setPointSizeF(max(font.pointSizeF(), 9.0))
            item.setForeground(0, QBrush(QColor(theme.MUTED)))
            item.setSizeHint(0, QSize(0, row_height(30)))
        elif kind in (self.RESOURCE_GROUP, "gateway", "karpenter"):
            font.setBold(True)
            font.setPointSizeF(max(font.pointSizeF(), 9.0))
            item.setForeground(0, QBrush(QColor(theme.MUTED)))
            item.setSizeHint(0, QSize(0, row_height(28)))
        elif kind == "group":
            font.setBold(True)
            item.setForeground(0, QBrush(QColor(theme.MUTED)))
            item.setSizeHint(0, QSize(0, row_height(24)))
        elif kind == "view":
            item.setSizeHint(0, QSize(0, row_height(24)))
        item.setFont(0, font)

    def mouseMoveEvent(self, event):
        hover = self.indexAt(event.position().toPoint())
        if hover != self._hover:
            self._hover = hover
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = QModelIndex()
        self.viewport().update()
        super().leaveEvent(event)

    def drawRow(self, painter, option, index):
        """Selection and hover are one rounded pill across the whole row, indent included (the style sheet can only
        colour the item part, which left the pill cut off at the arrow column)."""
        selected = self.selectionModel().isSelected(index)
        if selected or index == self._hover:
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(theme.SELECTED_ROW if selected else theme.HOVER))
            painter.drawRoundedRect(QRect(6, option.rect.y() + 1, self.viewport().width() - 12, option.rect.height() - 2), 6, 6)
            if selected:
                painter.setBrush(QColor(theme.ACCENT_HI))
                painter.drawRoundedRect(QRect(6, option.rect.y() + 5, 2, max(4, option.rect.height() - 10)), 1, 1)
            painter.restore()
        super().drawRow(painter, option, index)
        if selected and index == self.currentIndex() and self.hasFocus():
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(theme.ACCENT_HI), 1))
            painter.drawRoundedRect(QRect(6, option.rect.y() + 1, self.viewport().width() - 12, option.rect.height() - 2), 5, 5)
            painter.restore()

    def set_contexts(self, names, groups=None, aliases=None):
        self.clear()
        self._clusters, self._states, self._group_items = {}, {}, {}
        self._failures = {}
        self._aliases = dict(aliases or {})
        self.groups = groups
        self._order = {n: i for i, n in enumerate(names)}
        self._connected_hdr = self._header("Connected")
        self._idle_hdr = self._header("Disconnected")
        for n in names:
            it = QTreeWidgetItem()
            it.setData(0, self.ROLE_KIND, "cluster")
            it.setData(0, self.ROLE_KEY, n)
            it.setIcon(0, dot_icon(state_color("idle"), STATE_SHAPES["idle"]))
            self._clusters[n] = it
            self._states[n] = "idle"
        self._layout_idle()

    def state_snapshot(self):
        """{context: (state, error)} for every cluster row, so the states can be put back after set_contexts."""
        return {name: (state, self._failures.get(name) or None) for name, state in self._states.items()}

    def restore_states(self, snapshot):
        """Put back the states from state_snapshot, for the clusters that are still listed. Idle ones are left as they are."""
        for name, (state, error) in snapshot.items():
            if name in self._clusters and state != "idle":
                self.set_state(name, state, error)

    def set_filter(self, text):
        """Show clusters whose kubeconfig context or display alias contains `text`."""
        text = str(text or "").strip().casefold()
        if text == self._filter_text:
            return
        self._filter_text = text
        self._apply_filter()

    def _apply_filter(self):
        """Hide nonmatching rows in place so filtering never changes saved groups or connection state."""
        query = self._filter_text

        def visit(item):
            kind = item.data(0, self.ROLE_KIND)
            if kind == "cluster":
                name = item.data(0, self.ROLE_KEY) or ""
                alias = self._aliases.get(name) or name
                visible = not query or query in name.casefold() or query in alias.casefold()
            else:
                visible = False
                for i in range(item.childCount()):
                    visible = visit(item.child(i)) or visible
                if kind == "header":
                    visible = visible or not query
            item.setHidden(not visible)
            return visible

        for i in range(self.topLevelItemCount()):
            visit(self.topLevelItem(i))

    def set_alias(self, name, alias):
        item = self._clusters.get(name)
        if item is not None:
            self._aliases[name] = alias or name
            self._refresh_cluster_text(name)
            self._update_headers()
            self._apply_filter()

    def _refresh_cluster_text(self, name):
        item = self._clusters.get(name)
        if item is None:
            return
        state = self._states.get(name, "idle")
        label = {"idle": "Disconnected", "connecting": "Connecting",
                 "connected": "Connected", "failed": "Failed"}.get(state, state.title())
        alias = self._aliases.get(name) or name
        identity = alias if alias == name else f"{alias}  [{name}]"
        if name in self._read_only:  # a lock beside the name; the tooltip says read-only (#498)
            identity += "  🔒"
        item.setText(0, identity)
        item.setData(0, Qt.AccessibleDescriptionRole, label)

    def set_read_only(self, name, on):
        """The cluster's read-only mode changed: its row says so (its text carries the word)."""
        if on:
            self._read_only.add(name)
        else:
            self._read_only.discard(name)
        self._refresh_cluster_text(name)

    def _group_of(self, name):
        return self.groups.group_of(name) if self.groups is not None else ""

    def _idle_parent(self, name):
        return self._group_items.get(self._group_of(name), self._idle_hdr)

    def _insert_cluster(self, parent, item):
        """Put a cluster under `parent` after its group folders, in kubeconfig order."""
        rank = self._order[item.data(0, self.ROLE_KEY)]
        folders = clusters_before = 0
        for i in range(parent.childCount()):
            child = parent.child(i)
            if child.data(0, self.ROLE_KIND) == "group":
                folders += 1
            elif child.data(0, self.ROLE_KIND) == "cluster" and self._order[child.data(0, self.ROLE_KEY)] < rank:
                clusters_before += 1
        parent.insertChild(folders + clusters_before, item)

    def _layout_idle(self):
        """(Re)build the Disconnected section: group folders first, then the clusters without a group. Clusters
        that are connected are not touched."""
        expanded = {path: item.isExpanded() for path, item in self._group_items.items()}
        idle = [name for name in self._order if self._states.get(name) not in ACTIVE_STATES]
        for name in idle:
            item = self._clusters[name]
            if item.parent() is not None:
                item.parent().removeChild(item)
        while self._idle_hdr.childCount():
            self._idle_hdr.takeChild(0)  # what is left are the old group folders
        self._group_items = {}
        for path in self.groups.groups() if self.groups is not None else []:
            folder = QTreeWidgetItem([leaf_name(path)])
            self._style_item(folder, "group")
            folder.setData(0, self.ROLE_KEY, path)
            self._group_items.get(parent_path(path), self._idle_hdr).addChild(folder)
            folder.setExpanded(expanded.get(path, True))
            self._group_items[path] = folder
        for name in idle:
            self._insert_cluster(self._idle_parent(name), self._clusters[name])
        self._update_headers()
        self._apply_filter()

    def collapse_clusters(self):
        """Fold every cluster's views, namespaces and other children away, so only the cluster list shows. The
        expansion of each cluster is remembered so expand_clusters can put it back (groups are left as they are)."""
        if self._collapsed_clusters is None:
            self._collapsed_clusters = {name: item.isExpanded() for name, item in self._clusters.items()}
        for item in self._clusters.values():
            item.setExpanded(False)
        # Qt expands a row on double-click. While collapsed, a double-click on a connected cluster must bring its overview
        # forward (the same as Enter), not open the row again (#527). The arrow still expands it.
        self.setExpandsOnDoubleClick(False)

    def expand_clusters(self):
        """Undo collapse_clusters: each cluster goes back to its remembered state (open when not remembered)."""
        remembered = self._collapsed_clusters or {}
        for name, item in self._clusters.items():
            item.setExpanded(remembered.get(name, True))
        self._collapsed_clusters = None
        self.setExpandsOnDoubleClick(True)

    def _header(self, label):
        h = QTreeWidgetItem([label])
        self._style_item(h, "header")
        h.setFlags(Qt.ItemIsEnabled)  # not selectable
        self.addTopLevelItem(h)
        h.setExpanded(True)
        return h

    def refresh_theme(self):
        """A theme change: every heading, folder and state dot takes the new colours (#501: they kept the old ones until a restart)."""
        for name, item in self._clusters.items():
            state = self._states.get(name, "idle")
            item.setIcon(0, dot_icon(state_color(state), STATE_SHAPES[state]))
        stack = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if item is None:
                continue
            kind = item.data(0, self.ROLE_KIND)
            if kind in ("header", self.RESOURCE_GROUP, "gateway", "karpenter"):
                self._style_item(item, kind)
            stack.extend(item.child(i) for i in range(item.childCount()))

    def _update_headers(self):
        idle = [name for name, state in self._states.items() if state not in ACTIVE_STATES]
        self._connected_hdr.setText(0, f"CONNECTED ({self._connected_hdr.childCount()})")
        self._idle_hdr.setText(0, f"DISCONNECTED ({len(idle)})")
        for path, folder in self._group_items.items():
            folder.setText(0, f"{leaf_name(path)} ({sum(1 for name in idle if inside(self._group_of(name), path))})")
        for name, item in self._clusters.items():
            self._refresh_cluster_text(name)
            group = self._group_of(name)
            details = []
            details.append(f"Status: {self._states.get(name, 'idle').replace('idle', 'disconnected').title()}")
            if (self._aliases.get(name) or name) != name:
                details.append(f"Alias: {self._aliases[name]}")
                details.append(f"Context: {name}")
            if group:
                details.append(f"Group: {group}")
            if self._failures.get(name):
                details.extend(("Connection error:", self._failures[name]))
            item.setToolTip(0, "\n".join(details))

    def cluster_item(self, name):
        return self._clusters.get(name)

    def state(self, name):
        return self._states.get(name)

    def set_state(self, name, state, error=None):
        item = self._clusters.get(name)
        if item is None:
            return
        self._states[name] = state
        self._failures[name] = str(error).strip() if state == "failed" and error else ""
        self._refresh_cluster_text(name)
        item.setIcon(0, dot_icon(state_color(state), STATE_SHAPES[state]))
        want = self._connected_hdr if state in ACTIVE_STATES else self._idle_parent(name)
        if item.parent() is want:
            self._update_headers()
            self._apply_filter()
            return
        was_current = self.currentItem() is item
        if item.parent() is not None:
            item.parent().removeChild(item)
        self._insert_cluster(want, item)
        self._update_headers()
        if was_current:
            self.setCurrentItem(item)
        self._apply_filter()

    def show_views(self, name):
        """Expand `name` into its resource views. Any number of clusters can be expanded at once."""
        item = self._clusters.get(name)
        if item is None or item.childCount():
            return
        for entry in VIEWS:
            if len(entry) == 3:
                label, leaves, expanded = entry
                group = QTreeWidgetItem([label])
                self._style_item(group, self.RESOURCE_GROUP)
                item.addChild(group)
                for k, lab in leaves:
                    self._leaf(group, k, lab)
                group.setExpanded(expanded)
            else:
                self._leaf(item, *entry)
        item.setExpanded(True)

    def show_gateway(self, name, entries):
        """Add (or replace) the Gateway API group of a connected cluster, just above Custom Resources: GatewayClasses, Gateways,
        HTTPRoutes and the rest of the group. Only exists for clusters that serve the Gateway API."""
        item = self._clusters.get(name)
        if item is None or not item.childCount() or not entries:
            return
        for i in range(item.childCount()):
            if item.child(i).data(0, self.ROLE_KIND) == "gateway":
                item.takeChild(i)
                break
        group = QTreeWidgetItem(["Gateway API"])
        self._style_item(group, self.RESOURCE_GROUP)
        group.setData(0, self.ROLE_KIND, "gateway")
        for key, label in entries:
            self._leaf(group, key, label)
        position = next((i for i in range(item.childCount()) if item.child(i).text(0) == "Custom Resources"), item.childCount())
        item.insertChild(position, group)
        group.setExpanded(False)

    def show_karpenter(self, name, entries):
        """Add (or replace) the Karpenter group of a connected cluster, just above Custom Resources. `entries` is
        [(view key, label)]: NodePools, NodeClaims and whatever else the cluster's Karpenter serves. The group only exists
        for clusters that run Karpenter; nothing is added for an empty list."""
        item = self._clusters.get(name)
        if item is None or not item.childCount() or not entries:
            return
        for i in range(item.childCount()):
            if item.child(i).data(0, self.ROLE_KIND) == "karpenter":
                item.takeChild(i)
                break
        group = QTreeWidgetItem(["Karpenter"])
        self._style_item(group, self.RESOURCE_GROUP)
        group.setData(0, self.ROLE_KIND, "karpenter")
        for key, label in entries:
            self._leaf(group, key, label)
        position = next((i for i in range(item.childCount()) if item.child(i).text(0) == "Custom Resources"), item.childCount())
        item.insertChild(position, group)
        group.setExpanded(False)

    def show_crd_groups(self, name, entries):
        """Put the API groups of the cluster's CRDs under Custom Resources > Groups as sub items. `entries` is
        [(view key, label, tooltip)], shown in alphabetical order (case-insensitive); an older list is replaced. They start
        collapsed: a cluster can have a hundred groups."""
        item = self._clusters.get(name)
        parent = self._find_view_item(item, "crd-groups") if item is not None else None
        if parent is None:
            return
        parent.takeChildren()
        for key, label, tip in sorted(entries, key=lambda e: e[1].lower()):
            self._leaf(parent, key, label).setToolTip(0, tip)

    def _find_view_item(self, item, key):
        for i in range(item.childCount()):
            child = item.child(i)
            if child.data(0, self.ROLE_KEY) == key and child.data(0, self.ROLE_KIND) == "view":
                return child
            found = self._find_view_item(child, key)
            if found is not None:
                return found
        return None

    def _leaf(self, parent, key, label):
        it = QTreeWidgetItem([label])
        self._style_item(it, "view")
        it.setData(0, self.ROLE_KEY, key)
        parent.addChild(it)
        return it

    def hide_views(self, name):
        item = self._clusters.get(name)
        if item is not None:
            item.takeChildren()

    def select_cluster(self, name):
        if self._opening_cluster_row or len(self.selectedItems()) > 1:
            return
        item = self._clusters.get(name)
        if item is not None:
            self._select_quietly(item)

    def _select_quietly(self, item):
        """Make `item` current without QTreeView expanding its collapsed parents (a cluster group) to scroll to it (#825)."""
        auto = self.hasAutoScroll()
        self.setAutoScroll(False)
        try:
            self.setCurrentItem(item)
        finally:
            self.setAutoScroll(auto)

    def is_collapsed(self, name):
        """True when the cluster's row is collapsed in the list (its views are hidden)."""
        item = self._clusters.get(name)
        return item is not None and not item.isExpanded()

    def _on_expanded(self, item):
        """Expanding a selected, collapsed cluster highlights the view its workspace shows (#825)."""
        if item.data(0, self.ROLE_KIND) == "cluster" and self.currentItem() is item:
            name = next((n for n, i in self._clusters.items() if i is item), None)
            if name in self._shown_views:
                self.select_view(name, self._shown_views[name])

    def reveal_cluster(self, name):
        """Select a cluster and scroll its row into view."""
        item = self._clusters.get(name)
        if item is None:
            return False
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.setCurrentItem(item)
        self.scrollToItem(item, QTreeWidget.PositionAtCenter)
        return True

    def select_view(self, name, key):
        def walk(item):
            for i in range(item.childCount()):
                c = item.child(i)
                if c.data(0, self.ROLE_KEY) == key:
                    self.setCurrentItem(c)
                    return True
                if walk(c):
                    return True
            return False

        item = self._clusters.get(name)
        if item:
            self._shown_views[name] = key
            if self._opening_cluster_row or len(self.selectedItems()) > 1:
                return
            if not item.isExpanded():  # a collapsed cluster stays collapsed: only its own row is selected (#825)
                self._select_quietly(item)
                return
            walk(item)

    @staticmethod
    def _cluster_of(item):
        """The cluster item that `item` is (or lives under); None for section headers."""
        while item is not None and item.data(0, Navigator.ROLE_KIND) != "cluster":
            item = item.parent()
        return item

    auto_refresh_is_on = None  # callable(context) -> True / False / None (unknown), set by the main window

    def actions_for(self, name):
        """Context-menu entries for a cluster as (label, signal) pairs."""
        if self._states.get(name) in ACTIVE_STATES:
            actions = [("Reconnect", self.reconnect_requested), ("Disconnect", self.disconnect_requested)]
        else:
            actions = [("Connect", self.connect_requested)]
        if self.retry_pending(name):
            actions.append(("Cancel background retry", self.cancel_retry_requested))
        return actions

    def menu_for(self, item):
        """The context menu for a sidebar item, or None when there is nothing to offer."""
        kind = item.data(0, self.ROLE_KIND) if item is not None else None
        menu = QMenu(self)
        if item is not None and item in (self._connected_hdr, self._idle_hdr):  # section headers: auto-refresh, fold or open clusters
            if item is self._connected_hdr:
                menu.addAction("Turn auto-refresh off for all connected clusters", lambda: self.auto_refresh_requested.emit("pause"))
                menu.addAction("Turn auto-refresh on for all connected clusters", lambda: self.auto_refresh_requested.emit("enable"))
                menu.addAction("Restore each cluster's previous auto-refresh", lambda: self.auto_refresh_requested.emit("restore"))
                menu.addSeparator()
                disconnect_all = menu.addAction("Disconnect all clusters", self.disconnect_all_requested.emit)
                disconnect_all.setEnabled(item.childCount() > 0 or any(self.retry_pending(name) for name in self._order))
                menu.addSeparator()
            menu.addAction("Collapse clusters (show only the cluster list)", self.collapse_clusters)
            menu.addAction("Expand clusters", self.expand_clusters)
            if item is self._idle_hdr and self.groups is not None:
                menu.addSeparator()
                menu.addAction("New group…", lambda: self.create_group(""))
                menu.addAction("Suggest groups…", self.suggest_groups)
            return menu
        if kind == "group":
            path = item.data(0, self.ROLE_KEY)
            menu.addAction("Connect all", lambda: self.connect_all(path))
            menu.addAction("New subgroup…", lambda: self.create_group(path))
            menu.addAction("Rename…", lambda: self.rename_group(path))
            menu.addAction("Delete group", lambda: self.delete_group(path))
        else:
            # the cluster menu belongs to the cluster's own row only; the views under it (Overview, Nodes, …) offer nothing here
            cluster = item if kind == "cluster" else None
            if cluster is None:
                return None
            self._fill_cluster_menu(menu, cluster, cluster.data(0, self.ROLE_KEY))
        return menu

    def _fill_cluster_menu(self, menu, cluster, name):
        """A cluster's menu in four groups (#817), a separator between groups that have entries: connection; name and
        place (alias, group); the cluster's settings (plugins, metrics source, auto-refresh: connected only); its kubeconfig
        entry (show, sign in, remove)."""
        connected = self._states.get(name) in ACTIVE_STATES

        def group():
            actions = menu.actions()
            if actions and not actions[-1].isSeparator():
                menu.addSeparator()

        # 1. connection
        selected_disconnected = self._selected_disconnected_clusters()
        if len(selected_disconnected) > 1 and not connected:
            names = tuple(c.data(0, self.ROLE_KEY) for c in selected_disconnected)
            menu.addAction(f"Connect selected clusters ({len(names)})", lambda contexts=names: self._connect_selected(contexts))
        else:
            for label, signal in self.actions_for(name):
                menu.addAction(label, lambda sig=signal: sig.emit(name))
        # 2. name and place
        group()
        menu.addAction("Rename alias…", lambda c=name: self.alias_requested.emit(c))
        if self.groups is not None:
            move = menu.addMenu("Move to group")
            for path in self.groups.groups():
                move.addAction(path, lambda p=path: self.move_cluster(name, p))
            if self.groups.groups():
                move.addSeparator()
            move.addAction("New group…", lambda: self.create_group("", move=name))
            if self._group_of(name):
                move.addAction("No group", lambda: self.move_cluster(name, ""))
        # 3. the cluster's settings, for a connected cluster
        if connected:
            group()
            for plugin_id, text in self.plugin_entries(name):
                menu.addAction(text, lambda pid=plugin_id: self.plugin_settings_requested.emit(pid, name))
            menu.addAction("Metrics source…", lambda c=name: self.metrics_source_requested.emit(c))
            targets = self._auto_refresh_targets(cluster, name)
            suffix = f" ({len(targets)})" if len(targets) > 1 else ""
            # one entry per state: only the change that applies to the clicked cluster, both when it is not known (#500)
            is_on = self.auto_refresh_is_on(name) if self.auto_refresh_is_on is not None else None
            if is_on is not False:
                menu.addAction(f"Turn off auto-refresh{suffix}", lambda t=targets: self.auto_refresh_clusters_requested.emit(t, False))
            if is_on is not True:
                menu.addAction(f"Turn on auto-refresh{suffix}", lambda t=targets: self.auto_refresh_clusters_requested.emit(t, True))
        # 4. the kubeconfig entry
        group()
        menu.addAction("Show kubeconfig entry…", lambda c=name: self.config_requested.emit(c))  # works before connecting
        if not connected:
            menu.addAction("Sign in with the helper…", lambda c=name: self.sign_in_requested.emit(c))
        removable = self._removable_targets(cluster, name)
        if removable:
            suffix = f" ({len(removable)})" if len(removable) > 1 else ""
            menu.addAction(f"Remove from Klotse{suffix}…", lambda t=removable: self.remove_requested.emit(t))

    def _auto_refresh_targets(self, item, name):
        """The connected clusters an auto-refresh menu entry acts on: the selected connected clusters when the clicked one is
        among several selected, else just the clicked cluster."""
        selected = [i.data(0, self.ROLE_KEY) for i in self.selectedItems()
                    if i.data(0, self.ROLE_KIND) == "cluster" and self._states.get(i.data(0, self.ROLE_KEY)) in ACTIVE_STATES]
        if item in self.selectedItems() and len(selected) > 1:
            return selected
        return [name]

    def _removable_targets(self, item, name):
        """The clusters "Remove from Klotse…" acts on (#815): disconnected ones that `removable` accepts (those added from the
        cloud to Klotse's own file). The selected ones when the clicked cluster is among several selected; else the clicked one."""
        if self.removable is None or self._states.get(name) in ACTIVE_STATES or not self.removable(name):
            return ()
        selected = [i.data(0, self.ROLE_KEY) for i in self._selected_disconnected_clusters()]
        if item in self.selectedItems() and len(selected) > 1:
            return tuple(ctx for ctx in selected if self.removable(ctx))
        return (name,)

    def _selected_disconnected_clusters(self):
        return [item for item in self.selectedItems()
                if item.data(0, self.ROLE_KIND) == "cluster"
                and self._states.get(item.data(0, self.ROLE_KEY)) not in ACTIVE_STATES]

    def _connect_selected(self, contexts):
        for context in contexts:
            self.connect_requested.emit(context)

    def _select_context_item(self, item):
        if item is None or item.data(0, self.ROLE_KIND) != "cluster":
            return
        # Preserve multi-selection when opening its context menu; right-clicking an unselected
        # cluster makes it the sole target instead.
        if not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        self.setCurrentItem(item, 0, QItemSelectionModel.NoUpdate)

    def _show_menu(self, pos):
        item = self.itemAt(pos)
        self._select_context_item(item)
        menu = self.menu_for(item)
        if menu is not None:
            menu.exec(self.viewport().mapToGlobal(pos))

    # ---- groups --------------------------------------------------------------
    def _edited(self):
        self._layout_idle()
        self.groups_changed.emit()

    def _ask_name(self, title, text=""):
        value, accepted = QInputDialog.getText(self, title, "Group name (use / for levels, e.g. prod/eu):", text=text)
        return clean_path(value) if accepted else ""

    def create_group(self, parent="", name=None, move=None):
        """Add a group (under `parent`), optionally moving a cluster into it; returns its path or ""."""
        name = clean_path(name) if name is not None else self._ask_name("New group")
        if not name:
            return ""
        path = clean_path(f"{parent}/{name}") if parent else name
        self.groups.add_group(path)
        if move:
            self.groups.assign(move, path)
        self._edited()
        return path

    def rename_group(self, path, name=None):
        name = clean_path(name) if name is not None else self._ask_name("Rename group", leaf_name(path))
        if not name:
            return path
        target = clean_path(f"{parent_path(path)}/{name}")
        if target != path and self.groups.has_group(target) and QMessageBox.question(
                self, "Rename group", f"The group {target} already exists.\n\nMerge {path} into it? Its clusters and subgroups "
                "join the existing group.", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return path  # No: keep the name, nothing changes
        new = self.groups.rename_group(path, target)
        self._edited()
        return new

    def delete_group(self, path, confirm=True):
        if confirm and QMessageBox.question(
                self, "Delete group", f"Delete the group {path}?\n\nIts clusters are kept and move up one level.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        self.groups.delete_group(path)
        self._edited()
        return True

    def move_cluster(self, name, path):
        self.groups.assign(name, path)
        self._edited()

    def connect_all(self, path):
        """Ask to connect every disconnected cluster in a group and its subgroups; returns their names."""
        names = [n for n in self.groups.contexts_in(path, list(self._order)) if self._states.get(n) not in ACTIVE_STATES]
        for name in names:
            self.connect_requested.emit(name)
        return names

    def suggest_groups(self):
        dialog = SuggestGroupsDialog(list(self._order), self.groups, self)
        accepted = dialog.exec() == QDialog.Accepted
        chosen = dialog.assignments() if accepted else {}
        dialog.deleteLater()
        for name, path in chosen.items():
            self.groups.assign(name, path)
        if chosen:
            self._edited()
        return chosen

    def _on_click(self, item, _col):
        kind = item.data(0, self.ROLE_KIND)
        if kind == "cluster" and self._states.get(item.data(0, self.ROLE_KEY)) in ACTIVE_STATES:
            if not item.isSelected() or len(self.selectedItems()) > 1:
                return
            # Bring the tab forward without replacing the row the next Ctrl/Shift-click extends.
            self._opening_cluster_row = True
            try:
                self.context_clicked.emit(item.data(0, self.ROLE_KEY))
            finally:
                self._opening_cluster_row = False
        elif kind == "view":
            cluster = self._cluster_of(item)  # views live under groups under the cluster item
            self.view_requested.emit(cluster.data(0, self.ROLE_KEY), item.data(0, self.ROLE_KEY))

    def _on_activate(self, item, col):
        if item.data(0, self.ROLE_KIND) == "cluster":
            name = item.data(0, self.ROLE_KEY)
            if self._states.get(name) in ACTIVE_STATES:
                self.context_clicked.emit(name)
            else:
                self.connect_requested.emit(name)
        else:
            self._on_click(item, col)

    def _on_double_click(self, item, _col):
        if item.data(0, self.ROLE_KIND) != "cluster":
            return
        name = item.data(0, self.ROLE_KEY)
        if self._states.get(name) not in ACTIVE_STATES:
            self.connect_requested.emit(name)
