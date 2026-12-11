"""Disable / Enable for Deployments and DaemonSets, and autoscaler min/max with restore."""
import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMessageBox

from klotse.k8s import disable
from klotse.k8s.client import KubeService, ReadOnlyError
from klotse.ui.disable_settings import DisableSelector
from klotse.ui.workspace import ClusterWorkspace


def workload(selector=None, replicas=3, annotations=None):
    return {"metadata": {"annotations": annotations or {}},
            "spec": {"replicas": replicas, "template": {"spec": {"nodeSelector": selector or {}}}}}


def applied(obj, patch):
    """The merge the server does, enough for these patches."""
    for k, v in patch.items():
        if v is None:
            obj.pop(k, None)
        elif isinstance(v, dict):
            applied(obj.setdefault(k, {}), v)
        else:
            obj[k] = v
    return obj


@pytest.mark.parametrize("kind", ["Deployment", "DaemonSet"])
@pytest.mark.parametrize("selector", [{}, {"disk": "ssd"}, {"KlotseDisable": "old"}])
def test_disable_then_enable_puts_everything_back(kind, selector):
    obj = workload(dict(selector))
    applied(obj, disable.disable_patch(kind, obj, "KlotseDisable", "true"))
    assert obj["spec"]["template"]["spec"]["nodeSelector"]["KlotseDisable"] == "true"
    assert obj["spec"]["replicas"] == (0 if kind == "Deployment" else 3)
    with pytest.raises(ValueError):
        disable.disable_patch(kind, obj, "KlotseDisable", "true")  # would lose the saved values
    applied(obj, disable.enable_patch(kind, obj, "KlotseDisable", "true"))
    assert obj == workload(selector)


@pytest.mark.parametrize("saved", ["nonsense", "[]", "{}", json.dumps({"key": "a b", "value": None, "replicas": 1}),
                                   json.dumps({"key": "k", "value": None, "replicas": -1})])
def test_a_tampered_annotation_is_refused(saved):
    with pytest.raises(ValueError):
        disable.enable_patch("Deployment", workload(annotations={disable.DISABLED_ANNOTATION: saved}), "KlotseDisable", "true")


@pytest.mark.parametrize("kind, replicas, after", [("DaemonSet", 3, 3), ("Deployment", 0, 1), ("Deployment", 2, 2)])
def test_a_selector_added_by_hand_can_be_enabled(kind, replicas, after):
    obj = workload({"KlotseDisable": "true", "disk": "ssd"}, replicas)
    assert disable.is_disabled(obj, "KlotseDisable", "true")
    applied(obj, disable.enable_patch(kind, obj, "KlotseDisable", "true"))
    assert obj == workload({"disk": "ssd"}, after)


def test_the_menu_offers_enable_for_a_matching_selector(qtbot):
    table = make_ws(qtbot).deploy_table
    for selector, title in (({"KlotseDisable": "true"}, "Enable…"), ({"KlotseDisable": "false"}, "Disable…")):
        [action] = [a for a in table.row_actions(row(workload(selector))) if a.key == "disable"]
        assert action.title == title


def test_bounds_keep_the_original_values_until_restored():
    hpa = {"metadata": {}, "spec": {"minReplicas": 2, "maxReplicas": 5}}
    applied(hpa, disable.bounds_patch(hpa, 4, 10))
    applied(hpa, disable.bounds_patch(hpa, 6, 12))
    assert disable.previous_bounds(hpa) == (2, 5)
    applied(hpa, disable.restore_bounds_patch(hpa))
    assert hpa["spec"] == {"minReplicas": 2, "maxReplicas": 5} and disable.previous_bounds(hpa) is None
    with pytest.raises(ValueError):
        disable.bounds_patch(hpa, 5, 4)


def test_the_service_reads_then_patches_and_respects_read_only():
    calls = []
    svc = object.__new__(KubeService)
    svc._apps = SimpleNamespace(read_namespaced_daemon_set=lambda *a: workload(),
                                patch_namespaced_daemon_set=lambda *a: calls.append(a))
    svc.disable_workload("DaemonSet", "agent", "ops", "off", "yes")
    [(name, ns, body)] = calls
    assert (name, ns, body["spec"]) == ("agent", "ops", {"template": {"spec": {"nodeSelector": {"off": "yes"}}}})
    svc.read_only = True
    with pytest.raises(ReadOnlyError):
        svc.disable_workload("DaemonSet", "agent", "ops", "off", "yes")


def test_the_selector_setting_is_validated_and_saved(tmp_path):
    store = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    assert (DisableSelector(store).key, DisableSelector(store).value) == ("KlotseDisable", "true")
    with pytest.raises(ValueError):
        DisableSelector(store).set("bad key", "true")
    DisableSelector(store).set("example.com/off", "yes")
    assert (DisableSelector(store).key, DisableSelector(store).value) == ("example.com/off", "yes")


def make_ws(qtbot, **service):
    ws = ClusterWorkspace(SimpleNamespace(**service), "ctx")
    qtbot.addWidget(ws)
    ws.refresh = lambda: None
    return ws


def row(raw):
    return SimpleNamespace(name="api", namespace="shop", raw=raw)


@pytest.mark.parametrize("button, expected", [(QMessageBox.No, 0), (QMessageBox.Yes, 1)])
def test_disable_asks_first(qtbot, monkeypatch, button, expected):
    calls = []
    ws = make_ws(qtbot, disable_workload=lambda *a: calls.append(a))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: button)
    ws.workload_action("disable", "DaemonSet", row(workload()))
    qtbot.waitUntil(lambda: not ws._workers, timeout=5000)
    assert len(calls) == expected


def test_the_menu_entries_follow_the_object_and_never_delete(qtbot, monkeypatch):
    ws = make_ws(qtbot)
    seen, deleted = [], []
    monkeypatch.setattr(ws, "delete_resource", lambda *a: deleted.append(a))
    table = ws.deploy_table
    table.workload_requested.disconnect()
    table.workload_requested.connect(lambda *a: seen.append(a[:2]))
    for raw, title in ((workload(), "Disable…"), (workload(annotations={disable.DISABLED_ANNOTATION: "{}"}), "Enable…")):
        [action] = [a for a in table.row_actions(row(raw)) if a.key == "disable"]
        assert action.title == title
        action.callback()
    assert seen == [("disable", "Deployment"), ("enable", "Deployment")] and not deleted
