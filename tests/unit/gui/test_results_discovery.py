import json
import os
import threading
from urllib.request import urlopen

import pytest

from spec2code.gui import report, run_server
from spec2code.workspace import WorkspacePaths


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    layout = WorkspacePaths.from_env(repo_root=tmp_path / "repo", env={
        "SPEC2CODE_WORKSPACE_ROOT": str(tmp_path / "workspace"),
        "SPEC2CODE_OUTPUT_ROOT": str(tmp_path / "shared-output"),
        "SPEC2CODE_INPUT_ROOT": str(tmp_path / "input"),
        "SPEC2CODE_CASE_STUDIES_ROOT": str(tmp_path / "cases"),
    })
    monkeypatch.setattr(run_server, "OUTPUT_ROOT", layout.output)
    monkeypatch.setattr(run_server, "REPORTS_DIR", layout.reports)
    monkeypatch.setattr(run_server, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(run_server, "_current_workspace", lambda runtime_env=None: layout)
    return layout


def sample(root, data=None, mtime=None):
    path = root / "model/sample_000/output.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data if data is not None else {"code": "int step(void) { return 0; }"}))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.mark.parametrize("location", ["input", "projects", "case_studies"])
def test_latest_result_discovers_project_local_output(workspace, location):
    sample(workspace.output / "older", {"code": "older"}, mtime=100)
    data = {"code": "newer", "critics_outcome": "timed_out", "critics_results": [
        {"tool": "framac-wp", "outcome": "timed_out", "success": False}
    ]}
    path = sample(getattr(workspace, location) / "controller/output", data, mtime=200)

    result = run_server._latest_pipeline_result()

    assert result["path"] == run_server._display_path(path)
    assert result["data"] == data
    assert result["mtime"] == 200


def test_discovery_skips_corrupt_aggregate_and_archived_outputs(workspace):
    valid = sample(workspace.input / "controller/output", {"code": "valid"}, mtime=100)
    corrupt = sample(workspace.input / "corrupt/output", mtime=200)
    corrupt.write_text('{"code":')
    sample(workspace.input / "aggregate/output", {"llms_used": ["model"]}, mtime=300)
    sample(workspace.input / "archive/old/output", {"code": "archived"}, mtime=400)

    assert run_server._latest_pipeline_result()["path"] == run_server._display_path(valid)


def test_discovery_does_not_follow_symlinks(workspace, tmp_path):
    outside = sample(tmp_path / "outside", {"code": "outside"})
    workspace.input.mkdir(parents=True)
    try:
        (workspace.input / "linked").symlink_to(outside.parents[2], target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")

    assert run_server._latest_pipeline_result() is None


def test_report_snapshot_retains_result_outside_discovery_roots(workspace, tmp_path, monkeypatch):
    source = sample(tmp_path / "custom-output", {"code": "custom", "critics_results": []})
    monkeypatch.setattr(report.WorkspacePaths, "from_env", lambda **kwargs: workspace)

    report.render_last_run_report(latest_output_json=source)
    snapshot = json.loads((workspace.reports / "latest-run.json").read_text())
    assert snapshot["path"] == str(source)
    source.unlink()

    result = run_server._latest_pipeline_result()
    assert result["data"] == {"code": "custom", "critics_results": []}
    assert result["path"] == str(source)


def test_bad_snapshot_does_not_hide_valid_sample(workspace):
    path = sample(workspace.output / "run", {"code": "valid"})
    workspace.reports.mkdir(parents=True)
    (workspace.reports / "latest-run.json").write_text('{"data":')

    assert run_server._latest_pipeline_result()["path"] == run_server._display_path(path)


def test_results_include_only_the_recorded_samples_and_repair_history(workspace, monkeypatch):
    root = workspace.output / "run"
    models = ["first", "second"]
    pipeline = {"llms_used": models}
    for model in models:
        pipeline[model] = {}
        for index in range(10):
            data = {"code": f"{model} sample {index + 1}", "sample_index": index,
                    "generation_attempts": [{"generation_iteration": 0}, {"generation_iteration": 1}]}
            pipeline[model][str(index)] = data
            path = root / model / f"sample_{index:03d}" / "output.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(data), encoding="utf-8")
            repair = path.parent / "attempt_000"
            repair.mkdir()
            (repair / "output.json").write_text(json.dumps({"code": f"{model} before repair"}), encoding="utf-8")
    (root / "output_pipeline.json").write_text(json.dumps(pipeline), encoding="utf-8")
    sample(root / "old-config", mtime=100)

    discovered = run_server._latest_pipeline_result()
    assert len(discovered["samples"]) == 20
    assert [entry["model"] for entry in discovered["samples"]] == ["first"] * 10 + ["second"] * 10
    assert discovered["samples"][9]["result"]["code"] == "first sample 10"
    assert discovered["samples"][9]["history"]["0"]["code"] == "first before repair"

    monkeypatch.setattr(report.WorkspacePaths, "from_env", lambda **kwargs: workspace)
    report.render_last_run_report(latest_output_json=path, samples=discovered["samples"])
    html = (workspace.reports / "last-run.html").read_text(encoding="utf-8")
    assert "first sample 10" in html and "first before repair" in html
    assert run_server._latest_pipeline_result()["samples"] == discovered["samples"]

    # Do not attach the previous aggregate to the first completed sample of a new run.
    path.write_text(json.dumps({"code": "new execution"}), encoding="utf-8")
    timestamp = path.stat().st_mtime + 2
    os.utime(path, (timestamp, timestamp))
    result = run_server._latest_pipeline_result()
    assert result["data"]["code"] == "new execution"
    assert "samples" not in result


def test_latest_result_endpoint_serves_project_local_sample(workspace):
    path = sample(workspace.input / "controller/output", {"code": "project-local"})
    server = run_server.ThreadingHTTPServer(("127.0.0.1", 0), run_server._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/api/latest-result") as response:
            payload = json.load(response)
        assert payload["ok"] is True
        assert payload["path"] == run_server._display_path(path)
        assert payload["data"]["code"] == "project-local"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
