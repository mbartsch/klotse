from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal

from klotse.ui.cluster_overview import ClusterOverview


class FakeWorkspace(QObject):
    overview_updated = Signal(object)
    state = Signal(str)

    def __init__(self):
        super().__init__()
        self.overview = SimpleNamespace(_data=None)


def overview(nodes=3, ready=2, running=8, pending=1, failed=0, warnings=0):
    return {"counts": {"nodes": nodes, "nodes_ready": ready, "running": running, "pending": pending,
                        "failed": failed, "warnings": warnings}}


def test_all_clusters_shows_paired_metrics_and_attention(qtbot):
    page = ClusterOverview()
    qtbot.addWidget(page)
    workspace = FakeWorkspace()
    page.set_workspaces({"prod": workspace}, {"prod": "Production"})

    workspace.overview_updated.emit(overview())

    assert page.table.item(0, 0).text() == "Production"
    assert page.table.item(0, 1).text() == "Needs attention"
    assert page.table.item(0, 2).text() == "2 / 3"
    assert page.table.item(0, 3).text() == "8 / 1"
    assert "1 needs attention" in page.summary.text()
    page.fit_button.click()


def test_all_clusters_filter_and_actions_use_context(qtbot):
    page = ClusterOverview()
    qtbot.addWidget(page)
    first, second = FakeWorkspace(), FakeWorkspace()
    page.set_workspaces({"prod": first, "staging": second}, {"prod": "Production", "staging": "Staging"})
    first.overview_updated.emit(overview(ready=3, nodes=3))
    second.overview_updated.emit(overview(ready=2, nodes=2))

    opened, refreshed = [], []
    page.open_requested.connect(opened.append)
    page.refresh_requested.connect(refreshed.append)
    page.search.setText("stag")
    assert page.table.isRowHidden(0)
    assert not page.table.isRowHidden(1)
    page.table.selectRow(1)
    page.open_button.click()
    page.refresh_cluster_button.click()

    assert opened == ["staging"]
    assert refreshed == ["staging"]


def test_all_clusters_can_detach_and_reattach(qtbot):
    from klotse.ui.main_window import MainWindow
    from test_app import FakeService

    window = MainWindow(FakeService)
    qtbot.addWidget(window)
    window.show_all_clusters()
    assert window._detach_all_clusters()
    assert window.clusters.indexOf(window.cluster_overview) < 0
    detached = window._all_clusters_detached
    detached.close()
    qtbot.waitUntil(lambda: window.clusters.indexOf(window.cluster_overview) >= 0)


def test_all_clusters_shows_usage_version_and_problems_861(qtbot):
    page = ClusterOverview()
    qtbot.addWidget(page)
    metered, plain = FakeWorkspace(), FakeWorkspace()
    page.set_workspaces({"prod": metered, "lab": plain})
    nodes = [SimpleNamespace(version="v1.30.4", cpu=2.0, memory=8.0), SimpleNamespace(version="v1.9.1", cpu=2.0, memory=8.0)]
    data = overview(failed=2, warnings=5)
    data["nodes"] = nodes
    data["counts"]["usage"] = {"cpu": (1.0, 4.0), "memory": (4.0, 16.0)}
    metered.overview_updated.emit(data)
    bare = overview()
    bare["nodes"] = nodes[:1]
    plain.overview_updated.emit(bare)

    column = {name: index for index, name in enumerate(ClusterOverview.HEADERS)}
    assert page.table.item(0, column["CPU"]).text() == "1.0 / 4.0 cores (25%)"
    assert page.table.item(0, column["Memory"]).text() == "4.0 / 16.0 GiB (25%)"
    assert page.table.item(0, column["Version"]).text() == "v1.9.1 – v1.30.4"  # numeric order, not text order
    assert page.table.item(0, column["Failing pods"]).text() == "2"
    assert page.table.item(0, column["Warning events"]).text() == "5"
    assert page.table.item(1, column["CPU"]).text() == "2.0 cores"  # no metrics-server: allocatable only
    assert page.table.item(1, column["Version"]).text() == "v1.30.4"
    page.table.selectRow(0)
    assert "Kubernetes v1.9.1 – v1.30.4" in page.detail_text.text()


def test_all_clusters_cards_follow_filter_selection_and_open_862(qtbot, tmp_path):
    from PySide6.QtCore import QSettings, Qt

    store = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    page = ClusterOverview(settings=store)
    qtbot.addWidget(page)
    assert page.layout_name() == "table"
    first, second = FakeWorkspace(), FakeWorkspace()
    page.set_workspaces({"prod": first, "staging": second}, {"prod": "Production", "staging": "Staging"})
    first.overview_updated.emit(overview(failed=1))
    second.overview_updated.emit(overview(ready=2, nodes=2, pending=0))

    page.cards_button.click()
    assert page.layout_name() == "cards" and page.views.currentIndex() == 1
    assert store.value(ClusterOverview.LAYOUT_KEY) == "cards"
    assert list(page._cards) == ["prod", "staging"]
    assert page._cards["prod"].accessibleName() == "Production: Needs attention"

    opened = []
    page.open_requested.connect(opened.append)
    qtbot.mouseClick(page._cards["staging"], Qt.LeftButton)
    assert page._selected_context() == "staging"
    assert page.detail_title.text() == "Staging"
    assert page.open_button.isEnabled()
    qtbot.mouseDClick(page._cards["staging"], Qt.LeftButton)
    assert opened == ["staging"]

    page.search.setText("prod")
    assert list(page._cards) == ["prod"]

    again = ClusterOverview(settings=store)  # the layout choice is remembered
    qtbot.addWidget(again)
    assert again.layout_name() == "cards"
    again.table_button.click()
    assert store.value(ClusterOverview.LAYOUT_KEY) == "table"
