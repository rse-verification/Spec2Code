"""Exercise background execution with real threads and controlled local streams."""
import io
import os
import threading
from types import SimpleNamespace

import pytest

from spec2code.gui import run_server


@pytest.fixture
def job_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(run_server, "_RUN_JOBS", {})
    monkeypatch.setattr(run_server, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_server, "REPORTS_DIR", tmp_path / "reports")
    threads = []
    real_thread = threading.Thread

    def tracked_thread(*args, **kwargs):
        thread = real_thread(*args, **kwargs)
        threads.append(thread)
        return thread

    monkeypatch.setattr(run_server.threading, "Thread", tracked_thread)
    config = tmp_path / "job.json"
    config.write_text("[]")
    yield config, threads
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive(), "Background pipeline thread leaked"


@pytest.mark.parametrize("returncode,has_report", [(0, True), (2, False)])
def test_synchronous_pipeline_preserves_exit_status_and_filters_why3_warning(
    job_environment, monkeypatch, returncode, has_report,
):
    config, _ = job_environment
    if has_report:
        run_server.REPORTS_DIR.mkdir()
        (run_server.REPORTS_DIR / "last-run.html").write_text("report")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(
            returncode=returncode, stdout="start\nError executing Why3 command: missing\nfinish\n",
            stderr="tool diagnostic",
        )

    monkeypatch.setattr(run_server.subprocess, "run", run)
    env = {"PYTHONPATH": "existing", "EXAMPLE": "retained"}
    result = run_server._run_pipeline_with_config_path(config, runtime_env=env)
    assert result == {
        "ok": returncode == 0, "returncode": returncode, "stdout": "start\nfinish",
        "stderr": "tool diagnostic",
        "warnings": ["Why3 not found in PATH; proof-related checks may be limited."],
        "report": "reports/last-run.html" if has_report else None,
    }
    command, kwargs = calls[0]
    assert command[1:3] == ["-m", "spec2code.cli.run_pipeline"]
    assert command[-3:] == ["--config", str(config), "--no-open-report"]
    assert kwargs["env"]["PYTHONPATH"] == f"src{os.pathsep}existing"
    assert kwargs["cwd"] == str(config.parent)
    assert kwargs["capture_output"] and not kwargs["check"]
    assert env == {"PYTHONPATH": "existing", "EXAMPLE": "retained"}
    assert config.exists()  # Only background jobs own/delete their temporary config.


class SignallingPipe(io.StringIO):
    def __init__(self, value, drained):
        super().__init__(value)
        self.drained = drained

    def readline(self, *args):
        line = super().readline(*args)
        if not line:
            self.drained.set()
        return line


@pytest.mark.parametrize("returncode", [0, 7])
def test_background_job_streams_logs_then_records_exit_and_cleans_config(
    job_environment, monkeypatch, returncode,
):
    config, threads = job_environment
    run_server.REPORTS_DIR.mkdir()
    (run_server.REPORTS_DIR / "last-run.html").write_text("report")
    release = threading.Event()
    out_drained, err_drained = threading.Event(), threading.Event()
    stdout = SignallingPipe("start\nError executing Why3 command: missing\nfinish\n", out_drained)
    stderr = SignallingPipe("diagnostic\n", err_drained)
    calls = []

    def wait():
        assert release.wait(timeout=10), "Test did not release controlled process"
        return returncode

    process = SimpleNamespace(stdout=stdout, stderr=stderr, wait=wait, returncode=returncode)
    monkeypatch.setattr(run_server.subprocess, "Popen", lambda command, **kwargs: calls.append((command, kwargs)) or process)
    env = {"EXAMPLE": "retained"}
    run_id = run_server._start_pipeline_job(config_path=config, runtime_env=env)
    try:
        assert out_drained.wait(timeout=10)
        assert err_drained.wait(timeout=10)
        running = run_server._run_job_status(run_id)
        assert running["ok"] and not running["done"]
        assert running["status"] == "running"
        assert "start\n" in running["stdout"]
        assert running["stderr"] == "diagnostic\n"
        assert running["returncode"] is None
        assert config.exists()
    finally:
        release.set()
        threads[0].join(timeout=10)

    final = run_server._run_job_status(run_id)
    assert final["done"] and final["status"] == "done"
    assert final["returncode"] == returncode
    assert final["stdout"] == "start\nfinish"
    assert final["stderr"] == "diagnostic\n"
    assert final["report"] == "reports/last-run.html"
    assert final["warnings"] == ["Why3 not found in PATH; proof-related checks may be limited."]
    assert run_server._RUN_JOBS[run_id]["ok"] is (returncode == 0)
    final["warnings"].clear()
    assert run_server._run_job_status(run_id)["warnings"]  # Defensive snapshot.
    assert not config.exists()
    assert stdout.closed and stderr.closed
    command, kwargs = calls[0]
    assert command[1:4] == ["-u", "-m", "spec2code.cli.run_pipeline"]
    assert kwargs["env"]["PYTHONPATH"] == "src"
    assert env == {"EXAMPLE": "retained"}


def test_spawn_failure_is_reported_and_temporary_config_removed(job_environment, monkeypatch):
    config, threads = job_environment

    def unavailable(*args, **kwargs):
        raise OSError("fixture process unavailable")

    monkeypatch.setattr(run_server.subprocess, "Popen", unavailable)
    monkeypatch.setattr(run_server, "_effective_runtime_env", lambda extra: {"FIXTURE": "1"})
    run_id = run_server._start_pipeline_job(config_path=config)
    threads[0].join(timeout=10)
    result = run_server._run_job_status(run_id)
    assert result["done"]
    assert result["error"] == "fixture process unavailable"
    assert result["returncode"] is None
    assert not run_server._RUN_JOBS[run_id]["ok"]
    assert not config.exists()
    assert run_server._run_job_status("unknown") == {"ok": False, "error": "Unknown run id."}


def test_removed_job_does_not_get_recreated_when_process_exits(job_environment, monkeypatch):
    config, threads = job_environment
    release = threading.Event()
    waiting = threading.Event()

    def wait():
        waiting.set()
        assert release.wait(timeout=10)
        return 0

    process = SimpleNamespace(stdout=io.StringIO(""), stderr=io.StringIO(""), wait=wait, returncode=0)
    monkeypatch.setattr(run_server.subprocess, "Popen", lambda *args, **kwargs: process)
    run_id = run_server._start_pipeline_job(config_path=config, runtime_env={"FIXTURE": "1"})
    try:
        assert waiting.wait(timeout=10)
        with run_server._RUN_JOBS_LOCK:
            del run_server._RUN_JOBS[run_id]
    finally:
        release.set()
        threads[0].join(timeout=10)
    assert not config.exists()
    assert run_server._run_job_status(run_id)["ok"] is False
