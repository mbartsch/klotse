"""Change watches: the foreground view reloads when the cluster reports a change."""
from threading import Event
from types import SimpleNamespace as NS

from klotse.k8s import client as module
from klotse.k8s.client import KubeService
from klotse.ui.workspace import ClusterWorkspace


def obj(version):
    return NS(metadata=NS(resource_version=version))


def test_watch_targets_per_view():
    core = NS(list_node=1, list_namespace=2, list_pod_for_all_namespaces=3, list_namespaced_pod=4)
    svc = KubeService()
    svc._core = core
    svc._apps = NS(list_deployment_for_all_namespaces=5, list_namespaced_deployment=6)
    svc._apis = {"net": NS(list_ingress_for_all_namespaces=7, list_namespaced_ingress=8),
                 "storage": NS(list_storage_class=9)}
    assert svc.watch_targets("nodes") == [(1, ())]
    assert svc.watch_targets("namespaces") == [(2, ())]
    assert svc.watch_targets("pods") == [(3, ())] and svc.watch_targets("pods", "team") == [(4, ("team",))]
    assert svc.watch_targets("overview") == [(1, ()), (3, ())] and svc.watch_targets("workloads", "t") == [(4, ("t",))]
    assert svc.watch_targets("deployments", "t") == [(6, ("t",))]
    assert svc.watch_targets("ingresses") == [(7, ())] and svc.watch_targets("storageclasses") == [(9, ())]
    assert svc.watch_targets("no-such-view") == []


def test_go_watch_target_uses_the_client_api_group_and_version():
    class Autoscaling:
        def list_namespaced_horizontal_pod_autoscaler(self, namespace):
            pass

    svc = KubeService()
    api = Autoscaling()
    svc._apis = {"autoscaling": api}
    svc._custom = object()
    assert svc._go_watch_target(api.list_namespaced_horizontal_pod_autoscaler, ("demo",)) == (
        "autoscaling", "v2", "horizontalpodautoscalers", "demo"
    )


def run_stream(monkeypatch, scripts, stop=None):
    """Drive watch_changes with scripted watch streams; returns (yielded types, kwargs of each stream call)."""
    stop = stop or Event()
    calls = []

    class FakeWatch:
        def stream(self, fn, *args, **kwargs):
            calls.append(kwargs)
            if not scripts:
                stop.set()
                return iter(())
            return iter(scripts.pop(0))

        def stop(self):
            pass

    monkeypatch.setattr(module.watch, "Watch", FakeWatch)
    fn = lambda *a, **kw: obj("100")  # noqa: E731 - the initial list call that provides the starting version
    return list(KubeService.watch_changes(fn, (), stop, timeout=1)), calls


def test_watch_changes_resumes_from_last_version_and_skips_bookmarks(monkeypatch):
    scripts = [[{"type": "ADDED", "object": obj("101")}, {"type": "BOOKMARK", "object": obj("102")},
                {"type": "MODIFIED", "object": obj("103")}],
               [{"type": "DELETED", "object": obj("104")}]]
    seen, calls = run_stream(monkeypatch, scripts)
    assert seen == ["ADDED", "MODIFIED", "DELETED"]
    assert [c["resource_version"] for c in calls[:2]] == ["100", "103"]  # starts at the list version, then resumes
    assert all(c["timeout_seconds"] == 1 for c in calls)


def test_watch_changes_restarts_from_fresh_list_after_error_event(monkeypatch):
    scripts = [[{"type": "ERROR", "object": {"code": 410}}], [{"type": "ADDED", "object": obj("7")}]]
    seen, calls = run_stream(monkeypatch, scripts)
    assert seen == ["ADDED"] and [c["resource_version"] for c in calls[:2]] == ["100", "100"]


def test_watch_changes_stops_when_flag_set(monkeypatch):
    stop = Event()
    stop.set()
    seen, calls = run_stream(monkeypatch, [[{"type": "ADDED", "object": obj("1")}]], stop)
    assert seen == [] and calls == []


def test_watch_changes_falls_back_to_python_after_go_error(monkeypatch):
    stop = Event()
    calls = []

    class FakeWatch:
        def stream(self, fn, *args, **kwargs):
            calls.append(kwargs)
            yield {"type": "ADDED", "object": obj("101")}
            stop.set()

        def stop(self):
            pass

    monkeypatch.setattr(module.watch, "Watch", FakeWatch)

    def failed_go_watch(*_args):
        raise RuntimeError("helper unavailable")

    fn = lambda *a, **kw: obj("100")  # noqa: E731
    assert list(KubeService.watch_changes(fn, (), stop, timeout=1, go_watch=failed_go_watch)) == ["ADDED"]
    assert calls[0]["resource_version"] == "100"


class WatchService:
    """Records which watches the workspace asks for; streams block until stopped."""

    def __init__(self):
        self.targets, self.started, self.release = [], [], []

    def watch_targets(self, key, namespace=None):
        self.targets.append((key, namespace))
        return [(key, (namespace,))]

    def watch_changes(self, fn, args, stop):
        self.started.append((fn, args))
        stop.wait(5)
        return iter(())


def ws_with_watch(qtbot):
    svc = WatchService()
    ws = ClusterWorkspace(svc, "ctx")
    qtbot.addWidget(ws)
    loads = []
    ws.load_view = loads.append
    ws.show()
    ws.open_view("pods")
    ws.open_view("nodes")
    ws._ready = True
    ws._sync_watch()
    return ws, svc, loads


def test_only_the_foreground_view_is_watched(qtbot):
    ws, svc, _ = ws_with_watch(qtbot)
    assert svc.targets == [("nodes", None)]
    ws.tabs.setCurrentWidget(ws.views["pods"][0])
    assert svc.targets[-1] == ("pods", "default") and len(ws._watchers) == 1
    ws.ns_combo.addItem("team")
    ws.set_namespace("team")
    ws.load_scoped()  # the watch follows the namespace for scoped views
    assert svc.targets[-1] == ("pods", "team")
    ws.tabs.setCurrentWidget(ws.views["nodes"][0])  # cluster-scoped views ignore the namespace
    assert svc.targets[-1] == ("nodes", None)
    ws.shutdown()
    assert ws._watchers == []


def test_watches_stop_when_hidden_or_toggled_off(qtbot):
    ws, svc, _ = ws_with_watch(qtbot)
    assert len(ws._watchers) == 1
    ws.hide()
    assert ws._watchers == [] and ws._watched is None
    ws.show()
    assert len(ws._watchers) == 1
    ws.auto_action.setChecked(False)
    assert ws._watchers == []
    ws.auto_action.setChecked(True)
    assert len(ws._watchers) == 1
    ws.shutdown()


def test_change_event_reloads_foreground_once_after_debounce(qtbot):
    ws, svc, loads = ws_with_watch(qtbot)
    loads.clear()
    ws._last_load.clear()  # the first load is long enough ago
    for _ in range(5):
        ws._watchers[0].changed.emit()  # a burst of events
    qtbot.waitUntil(lambda: loads == ["nodes"], timeout=3000)
    qtbot.wait(1000)
    assert loads == ["nodes"]  # one reload for the whole burst
    ws.shutdown()


def test_watch_reloads_wait_for_the_refresh_interval(qtbot):
    ws, svc, loads = ws_with_watch(qtbot)
    loads.clear()
    now = [1000.0]
    ws._clock = lambda: now[0]
    ws._last_load["nodes"] = now[0] - 2  # loaded 2 s ago; the interval is 10 s
    ws._watchers[0].changed.emit()
    qtbot.wait(1500)  # past the 800 ms debounce
    assert loads == [] and ws._watch_late.isActive()  # a busy cluster does not reload it faster than the interval
    assert 5000 < ws._watch_late.remainingTime() <= 8001
    now[0] += 8.5
    ws._watch_late.stop()
    ws._watch_reload()  # the timer fires
    qtbot.waitUntil(lambda: loads == ["nodes"], timeout=3000)
    ws.shutdown()


def test_service_without_watch_support_is_just_polled(qtbot):
    ws = ClusterWorkspace(NS(), "ctx")
    qtbot.addWidget(ws)
    ws.show()
    ws.open_view("pods")
    ws._ready = True
    ws._sync_watch()
    assert ws._watchers == []
