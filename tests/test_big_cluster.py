import sys
from types import SimpleNamespace

from PySide6.QtCore import Qt

import pytest
from PySide6.QtCore import QSettings

from klotse.k8s.client import BIG_PAGE_SIZE, PAGE_SIZE, KubeService
from klotse.ui import big_clusters
from klotse.ui.big_clusters import BigClusters
from klotse.ui.workspace import ClusterWorkspace


@pytest.fixture
def store(tmp_path):
    return QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)


def test_thresholds():
    assert big_clusters.looks_big(50, 10) and big_clusters.looks_big(3, 1500)
    assert not big_clusters.looks_big(49, 1499)


def test_detected_marks_once_and_the_users_choice_wins(store):
    clusters = BigClusters(store)
    assert clusters.mode("a") == "" and not clusters.is_big("a")
    assert clusters.detected("a") is True and clusters.mode("a") == "auto" and clusters.is_big("a")
    assert clusters.detected("a") is False
    clusters.set_mode("a", "off")
    assert not clusters.is_big("a") and clusters.detected("a") is False  # chosen off: never switched on again by itself
    clusters.set_mode("b", "on")
    assert BigClusters(store).is_big("b") and not BigClusters(store).is_big("a")
    clusters.set_mode("b", "")
    assert BigClusters(store).mode("b") == ""


def test_page_size_follows_the_mode():
    service = KubeService()
    sizes = []

    def fetch(limit, _continue, _request_timeout):
        sizes.append(limit)
        return SimpleNamespace(items=[1], metadata=SimpleNamespace(_continue=None))

    list(service._iter_list(fetch))
    service.set_big(True)
    list(service._iter_list(fetch))
    service.set_big(False)
    list(KubeService._iter_list(fetch))
    assert sizes == [PAGE_SIZE, BIG_PAGE_SIZE, PAGE_SIZE]


def events_service(big):
    service = KubeService()
    service.set_big(big)
    seen = {}
    events = []  # only the request matters here

    def items(key, namespace=None, **options):
        seen.update(options)
        return iter(events)

    service._resource_items = items
    return service, seen


def test_overview_events_ask_for_warnings_only_in_big_mode():
    small, seen_small = events_service(False)
    small._overview_events()
    big, seen_big = events_service(True)
    big._overview_events()
    assert seen_small == {} and seen_big == {"field_selector": "type=Warning"}


def test_health_data_is_the_same_in_both_modes():
    answers = []
    for big in (False, True):
        service = KubeService()
        service.set_big(big)
        rows = lambda raw: [SimpleNamespace(raw=raw)]
        service.list_pods = lambda ns: rows({"p": 1})
        service.list_pods_for_analysis = lambda namespace=None, full=False: rows({"p": 1})  # what big mode calls
        service.list_nodes = lambda: (_ for _ in ()).throw(PermissionError("no"))
        service.list_deployments = lambda ns: rows({"d": 1})
        service.list_statefulsets = lambda ns: rows({"s": 1})
        service.list_resource = lambda key, ns: rows({key: 1})
        answers.append(service.health_data("shop"))
    assert answers[0] == answers[1] and answers[0][1] == ["nodes (PermissionError)"]


def test_capacity_data_reads_both_lists():
    for big in (False, True):
        service = KubeService()
        service.set_big(big)
        service.list_nodes = lambda: ["n"]
        service.list_pods = lambda ns: ["p"]
        service.list_pods_for_analysis = lambda namespace=None, full=False: ["p"]
        assert service.capacity_data() == (["n"], ["p"])


def make_workspace(qtbot):
    service = SimpleNamespace()
    ws = ClusterWorkspace(service, "ctx")
    qtbot.addWidget(ws)
    return ws, service


def test_workspace_reports_a_big_cluster_once_from_the_overview(qtbot):
    ws, _service = make_workspace(qtbot)
    found = []
    ws.big_detected.connect(lambda nodes, pods: found.append((nodes, pods)))
    ws._overview_loaded({"counts": {"nodes": 3, "pods": 17}, "events": [], "lists": {}})
    assert found == []
    ws._overview_loaded({"counts": {"nodes": 103, "pods": 2683}, "events": [], "lists": {}})
    assert found == [(103, 2683)]
    ws.set_big(True)
    ws._overview_loaded({"counts": {"nodes": 103, "pods": 2683}, "events": [], "lists": {}})
    assert found == [(103, 2683)]  # already big: not reported again


def test_set_big_tells_the_service(qtbot):
    ws, service = make_workspace(qtbot)
    seen = []
    service.set_big = seen.append
    changes = []
    ws.big_changed.connect(changes.append)
    ws.set_big(True)
    assert seen == [True] and changes == [True] and ws.big
    ws.set_big(False)
    assert seen == [True, False] and not ws.big


def reload_probe(ws, key="overview"):
    ws._ready = True
    loads = []
    ws.loaders[key] = (lambda *a: None, False, lambda *a: None)
    ws.load_view = loads.append
    ws.foreground_key = lambda: key
    return loads


def test_a_small_cluster_counts_the_interval_from_the_start_of_the_last_load(qtbot):
    ws, _service = make_workspace(qtbot)
    loads = reload_probe(ws)
    ws._clock = lambda: 100.0
    ws._last_load["overview"] = 85.0  # started 15 s ago, finished just now: the usual timer behaviour reloads
    ws._last_done["overview"] = 100.0
    ws.load_foreground()
    assert loads == ["overview"]


def test_a_big_cluster_counts_the_interval_from_the_end_of_the_last_load(qtbot):
    ws, _service = make_workspace(qtbot)
    ws.set_big(True)
    loads = reload_probe(ws)
    gap = ws._auto_timer.interval() / 1000
    ws._clock = lambda: 100.0
    ws._last_load["overview"] = 85.0
    ws._last_done["overview"] = 100.0 - 2  # finished 2 s ago
    ws.load_foreground()
    assert loads == []  # the load took 13 s, but the interval counts from when it finished
    ws._last_done["overview"] = 100.0 - gap
    ws.load_foreground()
    assert loads == ["overview"]


def test_a_finished_big_load_schedules_the_next_one_one_interval_later(qtbot):
    ws, _service = make_workspace(qtbot)
    ws.set_big(True)
    ws._ready = True
    ws._auto_timer.setInterval(50)  # a 50 ms "interval" so the test is quick
    started = []
    ws.loaders["services"] = (lambda *a: ["row"], False, lambda rows: None)
    ws.views["services"] = (SimpleNamespace(), "Services")
    ws.foreground_key = lambda: "services"
    ws.is_manual = lambda key: False
    ws._showing = lambda: True
    real = ws.load_view
    ws.load_view = lambda key: (started.append(key), real(key))[1]
    ws.load_view("services")
    qtbot.waitUntil(lambda: started.count("services") >= 3, timeout=5000)  # re-armed by every finished load, not by a fixed timer


def test_the_notice_is_kept_per_cluster(store):
    clusters = BigClusters(store)
    assert not clusters.notice_hidden("a")
    clusters.hide_notice("a")
    assert BigClusters(store).notice_hidden("a") and not BigClusters(store).notice_hidden("b")
    clusters.hide_notice("a", False)
    assert not BigClusters(store).notice_hidden("a")


def test_the_big_cluster_notice_is_shown_unless_hidden_for_that_cluster(qtbot, tmp_path, monkeypatch):
    from test_app import open_active
    win = window(qtbot, tmp_path)
    open_active(win)
    ws = win.clusters.currentWidget()
    monkeypatch.setattr(type(win), "isVisible", lambda self: True)
    win._maybe_big_notice(ws)
    assert win.__dict__.get("_big_notices", {}) == {}  # not a big cluster: nothing
    ws.set_big(True)
    win._maybe_big_notice(ws)
    box = win._big_notices[ws.context]
    assert "Auto-refresh waits" in box.text() and "Warning events only" in box.text() and box.checkBox().text().startswith("Don't show")
    win._maybe_big_notice(ws)  # already open: not a second one
    box.checkBox().setChecked(True)
    box.accept()
    assert ws.context not in win._big_notices and BigClusters(QSettings(str(tmp_path / "klotse.ini"), QSettings.IniFormat)).notice_hidden(ws.context)
    win._maybe_big_notice(ws)
    assert ws.context not in win._big_notices  # hidden for this cluster


def test_closing_the_notice_without_the_tick_shows_it_again_next_time(qtbot, tmp_path, monkeypatch):
    from test_app import open_active
    win = window(qtbot, tmp_path)
    open_active(win)
    ws = win.clusters.currentWidget()
    monkeypatch.setattr(type(win), "isVisible", lambda self: True)
    ws.set_big(True)
    win._maybe_big_notice(ws)
    win._big_notices[ws.context].accept()
    win._maybe_big_notice(ws)
    assert ws.context in win._big_notices


def window(qtbot, tmp_path):
    from klotse.ui.customizations import LabelSettings
    from klotse.ui.main_window import MainWindow
    from test_app import FakeService
    win = MainWindow(FakeService, label_settings=LabelSettings(QSettings(str(tmp_path / "klotse.ini"), QSettings.IniFormat)))
    qtbot.addWidget(win)
    return win


def test_main_window_marks_the_tab_and_remembers_a_found_big_cluster(qtbot, tmp_path):
    from test_app import open_active
    win = window(qtbot, tmp_path)
    open_active(win)
    ws = win.clusters.currentWidget()
    assert not ws.big and win.clusters.tabText(0) == ws.context
    ws.big_detected.emit(103, 2683)
    assert ws.big and win.clusters.tabText(0) == f"{ws.context} (big)"
    assert "big-cluster mode is on" in win.status.currentMessage()
    assert BigClusters(QSettings(str(tmp_path / "klotse.ini"), QSettings.IniFormat)).mode(ws.context) == "auto"
    ws.set_read_only(True)
    assert win.clusters.tabText(0) == f"{ws.context} 🔒 (big)"


def test_the_view_menu_choice_wins_and_a_second_start_is_already_big(qtbot, tmp_path):
    from test_app import open_active
    win = window(qtbot, tmp_path)
    open_active(win)
    ws = win.clusters.currentWidget()
    win._sync_big_action()
    assert win.big_action.isEnabled() and not win.big_action.isChecked()
    ws.refresh = lambda: None
    win.set_big_mode(True)
    assert ws.big and BigClusters(QSettings(str(tmp_path / "klotse.ini"), QSettings.IniFormat)).mode(ws.context) == "on"
    win.set_big_mode(False)  # the user says not big: automatic detection must not turn it on again
    assert not ws.big
    ws.big_detected.emit(103, 2683)
    assert not ws.big
    second = window(qtbot, tmp_path)
    open_active(second)
    assert not second.clusters.currentWidget().big


# ---- huge clusters: the Overview counts by phase -----------------------------------------------------------------
def pod_object(name, phase="Running"):
    from kubernetes import client
    return client.V1Pod(metadata=client.V1ObjectMeta(name=name, namespace="shop"), spec=client.V1PodSpec(containers=[client.V1Container(name="c")]),
                        status=client.V1PodStatus(phase=phase))


class FakePods:
    """list_pod_for_all_namespaces with limit and field_selector, like the API server: remainingItemCount only for the unfiltered
    limit=1 call."""

    def __init__(self, total, pending=3, failed=2, succeeded=4):
        self.total, self.by_phase = total, {"Pending": pending, "Failed": failed, "Succeeded": succeeded}
        self.calls = []

    def __call__(self, limit=500, _continue=None, _request_timeout=None, field_selector=None):
        self.calls.append((limit, field_selector))
        if field_selector:
            phase = field_selector.split("=")[1]
            items = [pod_object(f"{phase}-{i}", phase) for i in range(self.by_phase[phase])]
            return SimpleNamespace(items=items, metadata=SimpleNamespace(_continue=None, remaining_item_count=None))
        return SimpleNamespace(items=[pod_object("first")][:limit], metadata=SimpleNamespace(_continue="x", remaining_item_count=self.total - 1))


def huge_service(total, big=True, **phases):
    service = KubeService()
    service.set_big(big)
    service._core = SimpleNamespace(list_pod_for_all_namespaces=FakePods(total, **phases))
    return service


def test_a_huge_cluster_is_counted_by_phase_without_reading_every_pod():
    service = huge_service(18000)
    counts, lists = service._overview_pods()
    assert counts["pods"] == 18000 and counts["pending"] == 3 and counts["failed"] == 2 and counts["by_phase"]
    assert counts["running"] == 18000 - 3 - 2 - 4
    assert len(lists["pending"]) == 3 and len(lists["failed"]) == 2
    calls = service._core.list_pod_for_all_namespaces.calls
    assert (1, None) in calls and not any(limit == 500 and not sel for limit, sel in calls)  # never a full listing


def test_below_the_threshold_or_outside_big_mode_the_full_pass_is_used():
    small = huge_service(4000)
    assert small._overview_pods_by_phase() is None
    off = huge_service(18000, big=False)
    called = []
    off._core.list_pod_for_all_namespaces = lambda **kw: called.append(kw) or SimpleNamespace(items=[], metadata=SimpleNamespace(_continue=None))
    counts, _ = off._overview_pods()
    assert counts["pods"] == 0 and "by_phase" not in counts and called[0]["limit"] == 500  # the plain full listing


def test_a_server_without_a_count_falls_back():
    service = huge_service(18000)
    service._core.list_pod_for_all_namespaces = lambda **kw: SimpleNamespace(items=[], metadata=SimpleNamespace(_continue=None, remaining_item_count=None))
    assert service._overview_pods_by_phase() is None


def test_the_workspace_says_when_the_overview_counts_by_phase(qtbot):
    ws, _service = make_workspace(qtbot)
    said = []
    ws.message.connect(said.append)
    ws._overview_loaded({"counts": {"nodes": 632, "pods": 18000, "by_phase": True}, "events": [], "lists": {}})
    assert any("by phase" in text and "18,000" in text for text in said)


# ---- the paged Pods list of a huge cluster ------------------------------------------------------------------------
class PagedPods:
    """list_pod_for_all_namespaces with limit/continue: `total` pods named p0..; remainingItemCount on every unfiltered page."""

    def __init__(self, total):
        self.total, self.calls = total, []

    def __call__(self, limit=500, _continue=None, _request_timeout=None, field_selector=None):
        start = int(_continue or 0)
        self.calls.append((limit, _continue))
        stop = min(start + limit, self.total)
        items = [pod_object(f"p{i}") for i in range(start, stop)]
        return SimpleNamespace(items=items, metadata=SimpleNamespace(_continue=str(stop) if stop < self.total else None,
                                                                     remaining_item_count=self.total - stop))


def pager_service(total):
    service = KubeService()
    service.set_big(True)
    service._core = SimpleNamespace(list_pod_for_all_namespaces=PagedPods(total))
    service.pod_usage = lambda namespace=None, label_selector=None: {}
    return service


def test_the_pager_reads_one_page_at_a_time_and_knows_the_total():
    service = pager_service(5)
    pager = service.pod_pager()
    pager.limit = 2
    first = pager.next()
    assert [r.name for r in first] == ["p0", "p1"] and pager.total == 5 and not pager.done and pager.loaded == 2
    assert [r.name for r in pager.next()] == ["p2", "p3"]
    assert [r.name for r in pager.next()] == ["p4"] and pager.done and pager.loaded == 5
    assert pager.next() == []
    assert [limit for limit, _ in service._core.list_pod_for_all_namespaces.calls] == [2, 2, 2]


def test_the_pager_asks_for_metrics_once():
    service = pager_service(4)
    asked = []
    service.pod_usage = lambda namespace=None, label_selector=None: asked.append(1) or {}
    pager = service.pod_pager()
    pager.limit = 2
    pager.next()
    pager.next()
    assert asked == [1]


def huge_workspace(qtbot, total):
    ws, service = make_workspace(qtbot)
    service.pod_pager = lambda namespace=None: _pager(total, namespace)
    service.list_pods = lambda namespace=None: []
    ws.set_big(True)
    ws.huge = True
    return ws, service


def _pager(total, namespace):
    pager = pager_service(total).pod_pager(namespace)
    pager.limit = 2
    return pager


def test_a_huge_cluster_loads_a_first_page_and_load_more_adds_the_next(qtbot):
    ws, _service = huge_workspace(qtbot, 5)
    rows = ws._read_pods(None)
    ws._pods_loaded(rows)
    table = ws.pod_table
    assert table.model.rowCount() == 2 and table.more_button.isVisibleTo(table) and "first 2 of 5 pods" in table.status.text()
    ws.load_more_pods()
    qtbot.waitUntil(lambda: table.model.rowCount() == 4, timeout=5000)
    ws.load_more_pods()
    qtbot.waitUntil(lambda: table.model.rowCount() == 5, timeout=5000)
    assert not table.more_button.isVisibleTo(table) and "all 5 pods loaded" in table.status.text()


def test_the_huge_pods_list_reloads_only_on_request_and_a_small_cluster_is_unchanged(qtbot):
    ws, _service = huge_workspace(qtbot, 5)
    assert ws.is_manual("pods")
    ws.huge = False
    assert not ws.is_manual("pods")
    ws.huge = True
    ws.set_big(False)
    assert not ws.is_manual("pods")


def test_a_reload_starts_over_and_an_old_pages_answer_is_dropped(qtbot):
    ws, _service = huge_workspace(qtbot, 6)
    ws._pods_loaded(ws._read_pods(None))
    old = ws._pod_pager
    ws.load_more_pods()
    ws._pods_loaded(ws._read_pods(None))  # a refresh replaced the pager while the page was coming
    assert ws._pod_pager is not old
    qtbot.wait(300)
    assert ws.pod_table.model.rowCount() == 2


# ---- node pod counts from the server-side Table -------------------------------------------------------------------
import json


class FakeRest:
    """api.rest_client.request returning Table pages like the API server (with a continue token between pages)."""

    def __init__(self, pages, fail=False):
        self.pages, self.urls, self.headers, self.fail = list(pages), [], [], fail

    def request(self, method, url, headers=None, _request_timeout=None):
        self.urls.append(url)
        self.headers.append(headers)
        if self.fail:
            raise OSError("proxy stripped the Accept header")
        page = self.pages.pop(0)
        body = {"kind": "Table", "columnDefinitions": [{"name": "Name"}, {"name": "Node"}],
                "rows": [{"cells": [f"p{i}", node]} for i, node in enumerate(page["nodes"])], "metadata": {"continue": page.get("next")}}
        return SimpleNamespace(data=json.dumps(body).encode(), status=200)


def table_service(pages, fail=False):
    service = KubeService()
    service.set_big(True)
    rest = FakeRest(pages, fail)
    cfg = SimpleNamespace(host="https://api.example", auth_settings=lambda: {"BearerToken": {"in": "header", "key": "authorization", "value": "Bearer t"}})
    service._api_client = SimpleNamespace(configuration=cfg, default_headers={"Accept-Encoding": "gzip"}, rest_client=rest)
    return service, rest


def test_node_pod_counts_come_from_the_table_pages():
    service, rest = table_service([{"nodes": ["n1", "n1", "<none>", "n2"], "next": "tok"}, {"nodes": ["n2", None, "n1"]}])
    assert service.all_node_pod_counts() == {"n1": 3, "n2": 2}
    assert "continue=tok" in rest.urls[1] and "fieldSelector=status.phase%21%3DSucceeded" in rest.urls[0]
    assert rest.headers[0]["Accept"].startswith("application/json;as=Table") and rest.headers[0]["authorization"] == "Bearer t"


def test_when_the_table_cannot_be_read_the_plain_pass_is_used():
    service, _rest = table_service([], fail=True)
    plain = SimpleNamespace(items=[SimpleNamespace(spec=SimpleNamespace(node_name="n1"))], metadata=SimpleNamespace(_continue=None))
    service._core = SimpleNamespace(list_pod_for_all_namespaces=lambda **kw: plain)
    assert service.all_node_pod_counts() == {"n1": 1}


def test_small_clusters_never_use_the_table():
    service, rest = table_service([])
    service.set_big(False)
    plain = SimpleNamespace(items=[], metadata=SimpleNamespace(_continue=None))
    service._core = SimpleNamespace(list_pod_for_all_namespaces=lambda **kw: plain)
    assert service.all_node_pod_counts() == {} and rest.urls == []


def test_big_mode_recounts_node_pods_less_often(qtbot):
    from klotse.ui.workspace import NODE_PODS_BIG_REFRESH_MS, NODE_PODS_REFRESH_MS
    ws, _service = make_workspace(qtbot)
    ws.set_big(True)
    assert ws._node_pods_timer.interval() == NODE_PODS_BIG_REFRESH_MS
    ws.set_big(False)
    assert ws._node_pods_timer.interval() == NODE_PODS_REFRESH_MS


def test_a_failed_table_read_is_written_to_the_timing_log(tmp_path, monkeypatch):
    from klotse.k8s import timing
    monkeypatch.delenv(timing.ENV, raising=False)
    timing.timings.configure(tmp_path / "t.log", True)
    try:
        service, _rest = table_service([], fail=True)
        service._core = SimpleNamespace(list_pod_for_all_namespaces=lambda **kw: SimpleNamespace(items=[], metadata=SimpleNamespace(_continue=None)))
        service.all_node_pod_counts()
        entry = [json.loads(line) for line in open(tmp_path / "t.log", encoding="utf-8") if '"fallback"' in line][0]
        assert entry["error"] == "OSError" and "Accept header" in entry["detail"]
    finally:
        timing.timings.configure(None, False)


# ---- idle loading of the remaining pod pages --------------------------------------------------------------------
def test_the_remaining_pages_load_by_themselves_when_the_user_is_idle(qtbot):
    ws, _service = huge_workspace(qtbot, 7)
    ws.pod_idle_s = 0.05
    ws._show_view("pods")  # open the real tab; the fake pager's first page is supplied below
    ws.show()
    qtbot.waitUntil(ws.pod_table.isVisible)
    ws._pods_loaded(ws._read_pods(None))
    assert ws.pod_table.model.rowCount() == 2
    qtbot.waitUntil(lambda: ws.pod_table.model.rowCount() == 7, timeout=8000)  # pages of 2, with no click on Load more
    assert not ws.pod_table.more_button.isVisibleTo(ws.pod_table) and "all 7 pods loaded" in ws.pod_table.status.text()


def test_loading_waits_while_the_user_is_working_in_the_list(qtbot):
    ws, _service = huge_workspace(qtbot, 7)
    ws.pod_idle_s = 0.2
    ws._show_view("pods")  # open the real tab; the fake pager's first page is supplied below
    ws.show()
    qtbot.waitUntil(ws.pod_table.isVisible)
    ws._pods_loaded(ws._read_pods(None))
    for _ in range(6):  # a click or key every 80 ms keeps the list "in use"
        ws.note_pod_input()
        qtbot.wait(80)
    assert ws.pod_table.model.rowCount() == 2
    qtbot.waitUntil(lambda: ws.pod_table.model.rowCount() > 2, timeout=5000)  # then quiet: it goes on


def test_a_hidden_list_does_not_keep_loading(qtbot):
    ws, _service = huge_workspace(qtbot, 7)
    ws.pod_idle_s = 0.05
    ws._pods_loaded(ws._read_pods(None))  # the table is not shown
    qtbot.wait(400)
    assert ws.pod_table.model.rowCount() == 2


def test_clicks_keys_and_the_wheel_count_as_activity(qtbot):
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication
    ws, _service = huge_workspace(qtbot, 3)
    ws._pod_last_input = 0.0
    QApplication.sendEvent(ws.pod_table.filter, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a"))
    assert ws._pod_last_input > 0
    ws._pod_last_input = 0.0
    QApplication.sendEvent(ws.pod_table.view.viewport(), QMouseEvent(QEvent.MouseButtonPress, QPointF(1, 1), QPointF(1, 1), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    assert ws._pod_last_input > 0


def test_there_is_no_new_button_beside_the_filter_but_the_menu_still_creates(qtbot):
    ws, _service = make_workspace(qtbot)
    table = ws.views["deployments"][0]
    assert table.new_button is not None  # the kind is creatable...
    assert not any(getattr(w, "text", lambda: "")() == "New…" for w in table.findChildren(__import__("PySide6.QtWidgets", fromlist=["QPushButton"]).QPushButton))


# ---- appending a page does not reset the table ----------------------------------------------------------------------
def pod_rows(names):
    from klotse.k8s.models import PodRow
    import dataclasses
    fields = [f.name for f in dataclasses.fields(PodRow)]
    out = []
    for name in names:
        kwargs = {f: "" for f in fields}
        kwargs.update(name=name, namespace="shop", status="Running", raw={"metadata": {"name": name, "namespace": "shop", "uid": "u-" + name}})
        for numeric in ("cpu_used", "mem_used"):
            if numeric in kwargs:
                kwargs[numeric] = -1
        try:
            out.append(PodRow(**kwargs))
        except TypeError:
            out.append(SimpleNamespace(**kwargs))
    return out


def test_appending_rows_keeps_selection_and_does_not_reset_the_model(qtbot):
    ws, _service = make_workspace(qtbot)
    table = ws.pod_table
    table.set_rows(pod_rows(["a", "b", "c"]))
    table.view.selectRow(1)
    resets, inserts = [], []
    table.model.modelReset.connect(lambda: resets.append(1))
    table.model.rowsInserted.connect(lambda *_a: inserts.append(1))
    table.append_rows(pod_rows(["d", "e"]))
    assert table.model.rowCount() == 5 and resets == [] and inserts == [1]
    assert [r.name for r in table.selected_rows()] == ["b"]  # the selection stayed
    table.append_rows([])
    assert table.model.rowCount() == 5


def test_appended_rows_follow_the_sort_and_the_filter_in_use(qtbot):
    ws, _service = make_workspace(qtbot)
    table = ws.pod_table
    table.set_rows(pod_rows(["m", "c"]))
    table.view.sortByColumn(0, Qt.AscendingOrder)
    table.append_rows(pod_rows(["a", "z"]))
    shown = [table.proxy.index(i, 0).data() for i in range(table.proxy.rowCount())]
    assert shown == sorted(shown) and len(shown) == 4
    table.filter.setText("z")
    qtbot.waitUntil(lambda: table.proxy.rowCount() == 1, timeout=3000)
    table.append_rows(pod_rows(["zz", "q"]))
    assert sorted(table.proxy.index(i, 0).data() for i in range(table.proxy.rowCount())) == ["z", "zz"]


# ---- pods for the analysis windows from the plain JSON ------------------------------------------------------------
def raw_pod(name, node, cpu="100m", memory="64Mi", phase="Running", owner=None):
    meta = {"name": name, "namespace": "shop", "uid": "u-" + name, "labels": {"big": "x" * 50}, "managedFields": [{"x": "y" * 200}]}
    if owner:
        meta["ownerReferences"] = [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": owner, "uid": "rs-uid", "controller": True}]
    return {"metadata": meta, "spec": {"nodeName": node, "containers": [
        {"name": "c", "image": "busybox", "resources": {"requests": {"cpu": cpu, "memory": memory}, "limits": {"cpu": "1", "memory": "128Mi"}}}]},
        "status": {"phase": phase, "containerStatuses": [{"name": "c", "restartCount": 2}]}}


class RawList:
    """A list function that honours _preload_content=False and returns JSON bytes in pages, as the Kubernetes client does."""

    def __init__(self, pods, per_page=2):
        self.pods, self.per_page, self.calls = pods, per_page, []

    def __call__(self, *args, limit=500, _continue=None, _request_timeout=None, _preload_content=True, **kwargs):
        assert _preload_content is False
        self.calls.append(limit)
        start = int(_continue or 0)
        stop = start + self.per_page
        body = {"items": self.pods[start:stop], "metadata": {"continue": str(stop) if stop < len(self.pods) else ""}}
        return SimpleNamespace(data=json.dumps(body).encode())


def analysis_service(pods, big=True):
    service = KubeService()
    service.set_big(big)
    service._core = SimpleNamespace(list_pod_for_all_namespaces=RawList(pods), list_namespaced_pod=RawList(pods))
    service.pod_usage = lambda namespace=None: {("shop", "a"): (0.25, 100.0)}
    return service


def test_big_mode_reads_pods_as_plain_json_in_pages():
    pods = [raw_pod("a", "n1"), raw_pod("b", "n1"), raw_pod("c", "n2")]
    service = analysis_service(pods)
    rows = service.list_pods_for_analysis()
    assert [r.name for r in rows] == ["a", "b", "c"] and [r.node for r in rows] == ["n1", "n1", "n2"]
    assert service._core.list_pod_for_all_namespaces.calls == [BIG_PAGE_SIZE, BIG_PAGE_SIZE]  # two pages of two
    assert rows[0].cpu_used == 0.25 and rows[1].cpu_used == -1  # metrics once, rows it does not know stay unknown


def test_the_slim_manifest_keeps_what_capacity_and_right_sizing_read_and_drops_the_rest():
    service = analysis_service([raw_pod("a", "n1", owner="web-abc123")])
    row = service.list_pods_for_analysis()[0]
    assert row.raw["metadata"] == {"name": "a", "namespace": "shop", "uid": "u-a", "ownerReferences": [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "web-abc123", "uid": "rs-uid", "controller": True}]}
    assert "managedFields" not in str(row.raw) and "labels" not in row.raw["metadata"] and "image" not in str(row.raw)
    assert row.cpu_req == 0.1 and row.mem_req == 64 and row.cpu_lim == 1 and row.mem_lim == 128
    full = service.list_pods_for_analysis(full=True)[0]
    assert full.raw["metadata"]["managedFields"] and full.raw["status"]["containerStatuses"][0]["restartCount"] == 2


def test_capacity_and_right_sizing_give_the_same_answer_from_slim_rows():
    from klotse.k8s import capacity, rightsizing
    from klotse.k8s.models import NodeRow
    pods = [raw_pod("a", "n1", owner="web-abc123"), raw_pod("b", "n1", owner="web-abc123"), raw_pod("c", "n2", phase="Succeeded")]
    slim, full = analysis_service(pods).list_pods_for_analysis(), analysis_service(pods).list_pods_for_analysis(full=True)
    node = lambda name: SimpleNamespace(name=name, cpu=4.0, memory=8.0, cpu_used=-1.0, mem_used=-1.0)
    assert capacity.by_node([node("n1"), node("n2")], slim) == capacity.by_node([node("n1"), node("n2")], full)
    assert capacity.by_namespace(slim) == capacity.by_namespace(full)
    assert rightsizing.analyze(slim) == rightsizing.analyze(full)
    assert capacity.by_node([node("n1")], slim)[0]["pods"] == 2  # the finished pod holds nothing


def test_health_findings_are_the_same_from_plain_json_and_from_model_pods():
    from kubernetes import client
    from klotse.k8s import health
    from klotse.k8s.util import to_dict
    raw = raw_pod("a", "n1", owner="web-abc123")
    raw["status"]["containerStatuses"][0].update({"image": "busybox", "imageID": "", "ready": False,
                                                 "state": {"waiting": {"reason": "CrashLoopBackOff"}}})
    service = analysis_service([raw])
    from_json = health.pod_findings(service.list_pods_for_analysis(full=True)[0].raw)
    model = client.ApiClient().deserialize(json.dumps(raw), "V1Pod", "application/json")
    from_model = health.pod_findings(to_dict(model))
    assert [f["problem"] for f in from_json] == [f["problem"] for f in from_model] and from_json


def test_small_clusters_keep_the_ordinary_pod_list():
    service = analysis_service([], big=False)
    service.list_pods = lambda namespace=None: ["ordinary"]
    assert service.list_pods_for_analysis("shop", full=True) == ["ordinary"]


def test_diagnostics_asks_for_whole_manifests_when_the_service_can_give_them():
    from klotse.k8s import diagnostics
    service = SimpleNamespace(list_pods_for_analysis=lambda namespace, full=False: [SimpleNamespace(raw=raw_pod("a", "n1"))] if full else [],
                              list_deployments=lambda ns: [], list_statefulsets=lambda ns: [], list_resource=lambda key, ns: [],
                              list_nodes=lambda: [], read_pod_log=lambda *a: "")
    import tempfile, os, zipfile
    path = os.path.join(tempfile.mkdtemp(), "d.zip")
    result = diagnostics.collect(service, "ctx", "shop", path, {"logs": False, "tail": 10, "keep_env": False})
    assert result["counts"]["pods"] == 1 and "objects/pods.yaml" in zipfile.ZipFile(path).namelist()


# ---- namespaces read side by side -----------------------------------------------------------------------------------
import threading
import time as _time


class NamespacedCore:
    """A fake core API for the parallel read: namespaces, per-namespace pod lists (raw JSON) and the single all-namespaces list."""

    def __init__(self, by_namespace, fail_on=None, delay=0.0):
        self.by_namespace, self.fail_on, self.delay = by_namespace, fail_on, delay
        self.active = self.peak = 0
        self.lock = threading.Lock()
        self.namespaced_calls, self.all_calls = [], 0

    def list_namespace(self, limit=500, _continue=None, _request_timeout=None):
        items = [SimpleNamespace(metadata=SimpleNamespace(name=name)) for name in self.by_namespace]
        return SimpleNamespace(items=items, metadata=SimpleNamespace(_continue=None))

    def list_namespaced_pod(self, namespace, limit=500, _continue=None, _request_timeout=None, _preload_content=True):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.namespaced_calls.append(namespace)
        try:
            _time.sleep(self.delay)
            if namespace == self.fail_on:
                raise PermissionError("forbidden")
            return SimpleNamespace(data=json.dumps({"items": self.by_namespace[namespace], "metadata": {}}).encode())
        finally:
            with self.lock:
                self.active -= 1

    def list_pod_for_all_namespaces(self, limit=500, _continue=None, _request_timeout=None, _preload_content=True):
        self.all_calls += 1
        everything = [p for pods in self.by_namespace.values() for p in pods]
        return SimpleNamespace(data=json.dumps({"items": everything, "metadata": {}}).encode())


def namespaced_service(core):
    service = KubeService()
    service.set_big(True)
    service._core = core
    service.pod_usage = lambda namespace=None: {}
    return service


def six_namespaces():
    return {f"ns{i}": [dict(raw_pod(f"p{i}-{j}", f"n{j}"), metadata={**raw_pod("x", "n")["metadata"], "name": f"p{i}-{j}", "namespace": f"ns{i}"})
                       for j in range(3)] for i in range(6)}


def test_namespaces_are_read_side_by_side_and_give_the_same_pods_in_order():
    core = NamespacedCore(six_namespaces(), delay=0.05)
    service = namespaced_service(core)
    rows = service.list_pods_for_analysis()
    assert [r.name for r in rows] == [f"p{i}-{j}" for i in range(6) for j in range(3)]  # namespace order, like the single list
    assert core.peak > 1 and core.peak <= 6 and sorted(core.namespaced_calls) == [f"ns{i}" for i in range(6)] and core.all_calls == 0
    single = namespaced_service(NamespacedCore({"only": [p for pods in six_namespaces().values() for p in pods]}))
    assert sorted(r.name for r in single.list_pods_for_analysis()) == sorted(r.name for r in rows)


def test_a_namespace_that_cannot_be_read_falls_back_to_the_single_list():
    core = NamespacedCore(six_namespaces(), fail_on="ns3")
    rows = namespaced_service(core).list_pods_for_analysis()
    assert len(rows) == 18 and core.all_calls == 1  # same data from the list of everything


def test_few_namespaces_use_the_single_list():
    core = NamespacedCore({"a": [raw_pod("x", "n1")], "b": [raw_pod("y", "n1")]})
    rows = namespaced_service(core).list_pods_for_analysis()
    assert len(rows) == 2 and core.namespaced_calls == [] and core.all_calls == 1


def test_one_namespace_is_read_directly_and_slim_or_full_is_kept():
    core = NamespacedCore(six_namespaces())
    service = namespaced_service(core)
    slim = service.list_pods_for_analysis("ns2")
    assert core.namespaced_calls == ["ns2"] and len(slim) == 3 and "managedFields" not in str(slim[0].raw)
    assert "managedFields" in str(service.list_pods_for_analysis("ns2", full=True)[0].raw)


def test_the_big_cluster_notice_names_the_cluster_in_its_text_with_its_alias(qtbot, tmp_path, monkeypatch):
    from test_app import open_active
    win = window(qtbot, tmp_path)
    open_active(win)
    ws = win.clusters.currentWidget()
    monkeypatch.setattr(type(win), "isVisible", lambda self: True)
    win.aliases.set(ws.context, "Production EU")
    ws.set_big(True)
    win._maybe_big_notice(ws)
    box = win._big_notices[ws.context]
    assert box.windowTitle() == ("" if sys.platform == "darwin" else "Production EU: big cluster")  # Qt ignores a message box title on macOS
    assert box.text().startswith(f"Production EU ({ws.context}) is big, so Klotse reads it in a lighter way.")
    assert win._cluster_names(ws.context) == ("Production EU", f"Production EU ({ws.context})")
    box.accept()
