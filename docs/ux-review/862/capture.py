"""All clusters page with invented data on the native display (#862; pass "cards" as a third argument for the cards layout).

Run on Windows from a checkout: PYTHONPATH=src python docs/ux-review/862/capture.py <label> <out-dir>
Works on master (before) and on the branch (after); never connects to a cluster.
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from klotse.ui import theme
from klotse.ui.cluster_overview import ClusterOverview


class Workspace(QObject):
    overview_updated = Signal(object)
    state = Signal(str)

    def __init__(self):
        super().__init__()
        self.overview = SimpleNamespace(_data=None)


def data(nodes, ready, running, pending, failed, warnings, versions, cpu, mem, usage=True):
    rows = [SimpleNamespace(version=versions[i % len(versions)], cpu=cpu / nodes, memory=mem / nodes) for i in range(nodes)]
    counts = {"nodes": nodes, "nodes_ready": ready, "running": running, "pending": pending, "failed": failed, "warnings": warnings}
    if usage:
        counts["usage"] = {"cpu": (cpu * 0.42, cpu), "memory": (mem * 0.61, mem)}
    return {"counts": counts, "nodes": rows}


app = QApplication([])
assert app.platformName() != "offscreen", "offscreen renders have no text; run on a real display"
theme.apply(app, theme.HARBOUR, QFont("Consolas", 9))
page = ClusterOverview()
clusters = {"prod-eu": Workspace(), "prod-us": Workspace(), "staging": Workspace(), "lab": Workspace()}
page.set_workspaces(clusters, {"prod-eu": "Production EU", "prod-us": "Production US"})
clusters["prod-eu"].overview_updated.emit(data(12, 12, 340, 0, 0, 0, ["v1.30.4"], 96.0, 384.0))
clusters["prod-us"].overview_updated.emit(data(9, 8, 251, 3, 2, 14, ["v1.29.8", "v1.30.4"], 72.0, 288.0))
clusters["staging"].overview_updated.emit(data(3, 3, 64, 0, 0, 1, ["v1.31.1"], 12.0, 48.0, usage=False))
clusters["lab"].state.emit("failed")
if len(sys.argv) > 3 and hasattr(page, "set_layout"):
    page.set_layout(sys.argv[3])
page.resize(1280, 560)
page.show()
page.fit_columns()
QTest.qWait(400)
page.table.selectRow(1) if page.table.isVisible() else None
QTest.qWait(200)
out = Path(sys.argv[2]) / f"{sys.argv[1]}.png"
assert page.grab().save(str(out))
print("saved", out)
