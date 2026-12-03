import json
import threading
from types import SimpleNamespace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from spec2code.gui import configurations, run_server


@pytest.fixture
def config_server(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(run_server, "REPO_ROOT", repo)
    monkeypatch.setenv("SPEC2CODE_WORKSPACE_ROOT", str(tmp_path / "workspace"))
    monkeypatch.setattr(run_server, "GUI_TEMPLATES_DIR", repo / "templates")
    server = run_server.ThreadingHTTPServer(("127.0.0.1", 0), run_server._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(endpoint, payload=None):
        request = Request(f"http://127.0.0.1:{server.server_port}{endpoint}", data=json.dumps(payload).encode() if payload is not None else None, headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    yield repo, call
    server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_load_save_reload_preserves_batch_unknown_options_and_relative_paths(config_server):
    repo, call = config_server
    folder = repo / "example"
    folder.mkdir()
    source = folder / "config.json"
    cfg = {"name": "zero-temperature", "natural_spec_path": "nlspec.txt", "interface_path": "headers/control.is", "headers_dir": "headers", "include_dirs": ["headers"], "llms_used": ["openrouter/vendor/model"], "n_programs_generated": 2, "max_generation_iterations": 3, "temperature": 0,
           "critics": ["framac-wp", "custom"], "critic_options": {"framac-wp": {"solvers": ["Z3", "Alt-Ergo"], "wp_timeout": 0, "verification_header_template_path": "headers/spec_ver.h"}, "custom": {"unexposed_option": {"nested": 42}}}, "future_setting": [1, 2]}
    source.write_text(json.dumps([cfg, {**cfg, "name": "second-run"}]))
    code, loaded = call("/api/configurations/load", {"path": str(source)})
    assert code == 200
    data = loaded["configurations"]
    assert len(data) == 2
    assert data[0]["natural_spec_path"] == str(folder / "nlspec.txt")
    assert data[0]["critic_options"]["framac-wp"]["verification_header_template_path"] == str(folder / "headers/spec_ver.h")
    assert data[0]["critic_options"]["custom"] == cfg["critic_options"]["custom"]
    assert data[0]["temperature"] == 0
    assert data[0]["future_setting"] == [1, 2]
    code, saved = call("/api/configurations/save", {"name": "my-config", "configurations": data})
    assert code == 200
    assert json.loads(Path(saved["path"]).read_text()) == data
    assert call("/api/configurations/load", {"path": saved["path"]})[1]["configurations"] == data
    assert any(c["name"] == "my-config" for c in call("/api/configurations")[1]["configurations"])
    # Exact revision permits Save; stale writers cannot overwrite later edits.
    assert call("/api/configurations/save", {"name": "my-config", "revision": saved["revision"], "configurations": [{**data[0], "name": "edited"}]})[0] == 200
    assert call("/api/configurations/save", {"name": "my-config", "revision": saved["revision"], "configurations": data})[0] == 400


def test_browser_upload_requires_explicit_base_for_relative_paths(config_server):
    repo, call = config_server
    data = [{"natural_spec_path": "requirements.txt", "include_dirs": ["headers"]}]
    code, result = call("/api/configurations/load", {"configurations": data})
    assert code == 400 and result["needs_base_dir"]
    code, result = call("/api/configurations/load", {"configurations": data, "base_dir": str(repo)})
    assert code == 200
    assert result["configurations"][0]["natural_spec_path"] == str(repo / "requirements.txt")


@pytest.mark.parametrize("name", ["../escape", "/tmp/escape", "bad/name", "", "a" * 81])
def test_config_save_rejects_unsafe_names(tmp_path, name):
    with pytest.raises(ValueError):
        configurations.save([{"name": "x"}], name, root=tmp_path / "configs")


def test_load_does_not_read_json_outside_configured_roots(config_server, tmp_path):
    _, call = config_server
    file = tmp_path / "outside.json"
    file.write_text('[{"name":"private"}]')
    assert call("/api/configurations/load", {"path": str(file)})[0] == 400


@pytest.mark.parametrize("data", [[], {}, [None], [{"llms_used": "wrong"}], [{"critic_options": {"compile": "wrong"}}], [{"temperature": True}]])
def test_invalid_config_shapes_are_actionable(data):
    with pytest.raises(ValueError):
        configurations.config_array(data)


def test_incomplete_unified_form_is_rejected_before_starting_job(config_server, monkeypatch):
    _, call = config_server
    monkeypatch.setattr(run_server, "_start_pipeline_job", lambda **kwargs: pytest.fail("Incomplete inputs must not start a job"))
    code, result = call("/api/run-custom-start", {"config_json": json.dumps([{"name": "incomplete", "llms_used": ["openai/fixture"]}])})
    assert code == 400
    assert "complete these configuration fields" in result["error"]
    assert "natural_spec_path" in result["error"]


def test_upload_detects_unique_matching_config_by_name_and_contents(config_server):
    repo, call = config_server
    directory = repo / "config/cruise"
    directory.mkdir(parents=True)
    data = [{"name": "cruise", "natural_spec_path": "requirements.txt", "include_dirs": ["headers"]}]
    (directory / "cruise.json").write_text(json.dumps(data, indent=4))
    code, result = call("/api/configurations/load", {"filename": "cruise.json", "configurations": data})
    assert code == 200
    assert result["auto_base_resolved"] is True
    assert result["base_dir"] == str(directory)
    assert result["configurations"][0]["natural_spec_path"] == str(directory / "requirements.txt")


def test_duplicate_matches_require_explicit_choice_and_generated_outputs_are_ignored(config_server):
    repo, call = config_server
    data = [{"name": "same", "natural_spec_path": "requirements.txt"}]
    for subdir in ("first", "second", "output/model/sample_000"):
        directory = repo / "config" / subdir
        directory.mkdir(parents=True)
        (directory / "run.json").write_text(json.dumps(data))
    code, result = call("/api/configurations/load", {"filename": "run.json", "configurations": data})
    assert code == 400 and result["needs_base_dir"]
    assert len(result["base_candidates"]) == 2
    assert all("sample_000" not in item["directory"] for item in result["base_candidates"])
    chosen = result["base_candidates"][0]["directory"]
    assert call("/api/configurations/load", {"filename": "run.json", "configurations": data, "base_dir": chosen})[0] == 200


def test_filename_alone_is_not_a_config_match(config_server):
    repo, call = config_server
    directory = repo / "config"
    directory.mkdir()
    (directory / "run.json").write_text('[{"name":"different","natural_spec_path":"different.txt"}]')
    code, result = call("/api/configurations/load", {"filename": "run.json", "configurations": [{"name": "uploaded", "natural_spec_path": "my.txt"}]})
    assert code == 400
    assert result["base_candidates"] == []


def test_windows_path_translation_uses_wslpath_and_honors_quoted_spaces(monkeypatch):
    calls = []
    def convert(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout="/custom-mount/c/Users/My Folder\n")
    monkeypatch.setattr(configurations.subprocess, "run", convert)
    assert configurations.server_path('"C:\\Users\\My Folder"', wsl=True) == "/custom-mount/c/Users/My Folder"
    assert calls == [["wslpath", "-u", "C:\\Users\\My Folder"]]
    assert configurations.has_relative_paths([{"natural_spec_path": "C:\\Users\\file.txt"}]) is False


def test_inaccessible_base_reports_directory_problem(config_server):
    repo, call = config_server
    code, result = call("/api/configurations/load", {"configurations": [{"natural_spec_path": "req.txt"}], "base_dir": str(repo / "missing")})
    assert code == 400
    assert "not accessible" in result["error"]


def test_bounded_search_never_claims_complete(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/run.json").write_text('[{"natural_spec_path":"req.txt"}]')
    _, complete = configurations.uploaded_matches([{"natural_spec_path": "req.txt"}], "run.json", repo_root=tmp_path, env={}, scan_limit=0)
    assert not complete
