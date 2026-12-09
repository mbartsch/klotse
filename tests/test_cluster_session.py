from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMessageBox

from klotse.ui.cluster_session import ClusterSession
from klotse.ui.customizations import LabelSettings
from klotse.ui.main_window import MainWindow
from test_app import FakeService, MultiService, open_active


def store(tmp_path):
    return QSettings(str(tmp_path / "klotse.ini"), QSettings.IniFormat)


def window(qtbot, tmp_path, service=FakeService):
    win = MainWindow(service, label_settings=LabelSettings(store(tmp_path)))
    qtbot.addWidget(win)
    return win


def asked(monkeypatch, answer):
    questions = []

    def question(parent, title, text, *args):
        questions.append((title, text))
        return answer

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    return questions


# ---- the saved list ----------------------------------------------------------
def test_the_session_round_trips_in_order_with_awkward_context_names(tmp_path):
    session = ClusterSession(store(tmp_path))
    assert session.saved() == ([], None)
    names = ["arn:aws:eks:us-east-1:123456789012:cluster/prod", "gke_proj_europe-west1_staging", "a, b; c=d"]
    names += [f"ctx-{i}" for i in range(12)]  # more than ten: numbered keys must keep their numeric order
    session.remember(names, names[1])
    reread = ClusterSession(store(tmp_path))
    assert reread.saved() == (names, names[1])


def test_a_shorter_list_leaves_nothing_stale_and_forget_clears_it(tmp_path):
    session = ClusterSession(store(tmp_path))
    session.remember(["a", "b", "c"], "c")
    session.remember(["a"], None)
    assert ClusterSession(store(tmp_path)).saved() == (["a"], None)
    session.forget()
    assert ClusterSession(store(tmp_path)).saved() == ([], None)


def test_forgetting_when_nothing_is_saved_writes_no_file(tmp_path):
    ClusterSession(store(tmp_path)).forget()
    assert not (tmp_path / "klotse.ini").exists()  # a test or a first start must not create settings


# ---- starting ----------------------------------------------------------------
def test_nothing_connects_by_itself_at_start(qtbot, tmp_path):
    win = window(qtbot, tmp_path)
    assert win.workspaces == {} and win.clusters.count() == 0
    assert win.contexts == ["ctx"]  # still listed in the navigator, just not opened
    assert "Double-click a cluster" in win.status.currentMessage()


def test_remembered_clusters_come_back_and_unknown_ones_are_skipped(qtbot, tmp_path):
    ClusterSession(store(tmp_path)).remember(["a", "gone", "b"], "b")
    MultiService.instances.clear()
    win = window(qtbot, tmp_path, MultiService)
    assert win.workspaces == {}  # the constructor alone still connects nothing
    told = []
    assert win.restore_clusters(progress=told.append) == ["a", "b"]
    assert told == ["Reconnecting a (1/2)…", "Reconnecting b (2/2)…"]  # the startup splash follows along
    assert [win.clusters.tabText(i) for i in range(win.clusters.count())] == ["a", "b"]
    assert win.clusters.currentWidget() is win.workspaces["b"]  # the one that was in front


def test_without_a_saved_session_restore_does_nothing(qtbot, tmp_path):
    win = window(qtbot, tmp_path)
    assert win.restore_clusters() == [] and win.workspaces == {}


# ---- exiting -----------------------------------------------------------------
def test_yes_remembers_the_open_clusters_and_the_one_in_front(qtbot, tmp_path, monkeypatch):
    MultiService.instances.clear()
    win = window(qtbot, tmp_path, MultiService)
    win.show()
    win.open_cluster("a")
    win.open_cluster("b")
    questions = asked(monkeypatch, QMessageBox.Yes)
    assert win.close() is True
    assert len(questions) == 1 and "a, b" in questions[0][1]
    assert ClusterSession(store(tmp_path)).saved() == (["a", "b"], "b")


def test_no_starts_the_next_time_with_a_clean_list(qtbot, tmp_path, monkeypatch):
    ClusterSession(store(tmp_path)).remember(["ctx"], "ctx")
    win = window(qtbot, tmp_path)
    win.show()
    open_active(win)
    asked(monkeypatch, QMessageBox.No)
    assert win.close() is True
    assert ClusterSession(store(tmp_path)).saved() == ([], None)


def test_cancel_keeps_the_app_open_and_the_saved_session_as_it_was(qtbot, tmp_path, monkeypatch):
    ClusterSession(store(tmp_path)).remember(["ctx"], "ctx")
    win = window(qtbot, tmp_path)
    win.show()
    open_active(win)
    asked(monkeypatch, QMessageBox.Cancel)
    assert win.close() is False and win.isVisible() and win._shutting_down is False
    assert ClusterSession(store(tmp_path)).saved() == (["ctx"], "ctx")


def test_exiting_with_no_cluster_open_asks_nothing_and_clears_the_session(qtbot, tmp_path, monkeypatch):
    ClusterSession(store(tmp_path)).remember(["ctx"], "ctx")
    win = window(qtbot, tmp_path)
    win.show()
    questions = asked(monkeypatch, QMessageBox.Yes)
    assert win.close() is True and questions == []
    assert ClusterSession(store(tmp_path)).saved() == ([], None)


def test_a_window_that_was_never_shown_has_nobody_to_ask(qtbot, tmp_path, monkeypatch):
    win = window(qtbot, tmp_path)
    open_active(win)
    questions = asked(monkeypatch, QMessageBox.Yes)
    assert win.confirm_exit() is True and questions == []


def test_a_settings_file_that_cannot_be_written_never_traps_the_user(qtbot, tmp_path, monkeypatch):
    win = window(qtbot, tmp_path)
    win.show()
    open_active(win)
    asked(monkeypatch, QMessageBox.Yes)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a: warned.append(a[2])))

    def broken(*_):
        raise OSError("read-only settings")

    monkeypatch.setattr(win.session, "remember", broken)
    assert win.close() is True and warned == ["read-only settings"]


# ---- the namespace chosen in each cluster -------------------------------------
def test_namespaces_are_stored_beside_their_clusters(tmp_path):
    session = ClusterSession(store(tmp_path))
    session.remember(["a", "b", "c"], "b", {"a": "shop", "c": "All namespaces", "zzz": "ignored"})
    again = ClusterSession(store(tmp_path))
    assert again.saved() == (["a", "b", "c"], "b")
    assert again.namespaces() == {"a": "shop", "c": "All namespaces"}
    session.remember(["a"], "a")  # nothing recorded: the old namespaces are gone
    assert ClusterSession(store(tmp_path)).namespaces() == {}


class ShopService(MultiService):
    def list_namespaces(self):
        from klotse.k8s.models import NamespaceRow
        return [NamespaceRow(n, "Active", "1d", "", {"kind": "Namespace"}) for n in ("default", "shop")]


def test_exit_records_the_chosen_namespace_and_restart_selects_it(qtbot, tmp_path, monkeypatch):
    MultiService.instances.clear()
    win = window(qtbot, tmp_path, ShopService)
    win.show()
    win.open_cluster("a")
    ws = win.workspaces["a"]
    qtbot.waitUntil(lambda: ws._opened_default and not ws._loading)
    assert ws.set_namespace("shop")
    asked(monkeypatch, QMessageBox.Yes)
    assert win.close() is True
    assert ClusterSession(store(tmp_path)).namespaces() == {"a": "shop"}

    MultiService.instances.clear()
    again = window(qtbot, tmp_path, ShopService)
    assert again.restore_clusters() == ["a"]
    ws2 = again.workspaces["a"]
    qtbot.waitUntil(lambda: ws2.namespace() == "shop", timeout=5000)
    assert ws2.restore_namespace is None  # used once


def test_a_namespace_that_no_longer_exists_falls_back_and_all_namespaces_is_kept(qtbot, tmp_path):
    ClusterSession(store(tmp_path)).remember(["a", "b"], "a", {"a": "deleted-ns", "b": "All namespaces"})
    MultiService.instances.clear()
    win = window(qtbot, tmp_path, ShopService)
    win.restore_clusters()
    a, b = win.workspaces["a"], win.workspaces["b"]
    qtbot.waitUntil(lambda: a._opened_default and b._opened_default and not a._loading and not b._loading, timeout=5000)
    assert a.namespace() == "default" and b.namespace() == "All namespaces"


def test_restored_views_wait_for_connection(qtbot, tmp_path):
    from threading import Event

    from klotse.ui.refresh_policy import ClusterAutoRefresh

    connecting = Event()
    release = Event()
    queried = Event()
    early = Event()
    nodes = Event()

    class SlowConnection(FakeService):
        def connect(self, context, variables=None):
            connecting.set()
            release.wait(timeout=5)
            self.connected = True

        def overview_cluster(self):
            if not getattr(self, "connected", False):
                early.set()
            queried.set()
            return super().overview_cluster()

        def list_nodes(self):
            nodes.set()
            return super().list_nodes()

    ClusterSession(store(tmp_path)).remember(["ctx"], "ctx", views={"ctx": ["overview", "nodes"]})
    ClusterAutoRefresh(store(tmp_path)).set_paused(True)
    win = window(qtbot, tmp_path, SlowConnection)
    try:
        win.restore_clusters()
        ws = win.workspaces["ctx"]
        qtbot.waitUntil(connecting.is_set)
        assert not ws._loading
        assert not early.is_set()
    finally:
        release.set()
        qtbot.waitUntil(lambda: ws._ready and not ws._loading)
    assert queried.is_set() and not early.is_set()
    assert not nodes.is_set()
    ws.tabs.setCurrentWidget(ws.node_table)
    qtbot.waitUntil(lambda: nodes.is_set() and not ws._loading)
    assert ws.node_table.model.rowCount() == 1
    assert not ws.auto_action.isChecked()
