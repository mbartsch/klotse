"""scripts/run_tests.py ends a test process that stops writing progress, and returns the status of one that does not."""
import importlib.util
import pathlib
import sys

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "run_tests.py"
spec = importlib.util.spec_from_file_location("run_tests", SCRIPT)
run_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_tests)


def test_a_process_that_finishes_gives_its_status(tmp_path):
    progress = str(tmp_path / "progress.txt")
    assert run_tests.run_watched([sys.executable, "-c", "raise SystemExit(3)"], None, progress, limit=5) == 3


def test_a_process_that_stops_writing_progress_is_ended_and_reported_as_124(tmp_path):
    progress = str(tmp_path / "progress.txt")
    command = [sys.executable, "-c", "import time; time.sleep(120)"]
    assert run_tests.run_watched(command, None, progress, limit=1, poll=0.2) == 124


def test_a_process_that_keeps_writing_progress_is_left_alone(tmp_path):
    progress = str(tmp_path / "progress.txt")
    script = ("import time, pathlib\n"
              f"p = pathlib.Path({progress!r})\n"
              "for _ in range(8):\n"
              "    p.open('a').write('x' + chr(10)); time.sleep(0.3)\n")
    assert run_tests.run_watched([sys.executable, "-c", script], None, progress, limit=1, poll=0.1) == 0


def run_with(tmp_path, monkeypatch, results):
    """Run scripts/run_tests.run with run_pytest answering RESULTS in order; returns (exit status, report text)."""
    report = tmp_path / "flaky.txt"
    calls = iter(results)
    monkeypatch.setattr(run_tests, "run_pytest", lambda *args, **kwargs: next(calls))
    monkeypatch.setenv("FLAKY_REPORT", str(report))
    status = run_tests.run(["tests/test_example.py"], say=lambda _: None)
    return status, report.read_text()


def test_a_test_that_passes_on_retry_is_reported_as_flaky(tmp_path, monkeypatch):
    results = [(1, (["test_one"], ["test_one"], None)), (0, (["test_one"], [], None))]
    assert run_with(tmp_path, monkeypatch, results) == (0, "test_one\n")


def test_a_test_the_process_died_in_that_passes_alone_is_reported_as_flaky(tmp_path, monkeypatch):
    results = [(139, ([], [], "test_one")), (0, (["test_two"], [], None)), (0, (["test_one"], [], None))]
    assert run_with(tmp_path, monkeypatch, results) == (0, "test_one\n")


def test_a_test_that_fails_on_retry_is_a_real_failure_and_not_reported(tmp_path, monkeypatch):
    results = [(1, (["test_one"], ["test_one"], None)), (1, (["test_one"], ["test_one"], None))]
    assert run_with(tmp_path, monkeypatch, results) == (1, "")


def test_only_the_tests_that_passed_on_retry_are_reported(tmp_path, monkeypatch):
    results = [(1, (["test_one", "test_two"], ["test_one", "test_two"], None)),
               (1, (["test_one", "test_two"], ["test_two"], None))]
    assert run_with(tmp_path, monkeypatch, results) == (1, "test_one\n")


def test_a_run_where_everything_passes_writes_an_empty_report(tmp_path, monkeypatch):
    assert run_with(tmp_path, monkeypatch, [(0, (["test_one"], [], None))]) == (0, "")
