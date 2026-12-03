import json

from spec2code.gui import run_server


def test_missing_template_assets_rejected_before_job_configuration_is_created(tmp_path, monkeypatch):
    monkeypatch.setattr(run_server, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_server, "GUI_TMP_DIR", tmp_path / "gui_tmp")
    monkeypatch.setattr(run_server, "_validate_selected_models", lambda *args: None)
    template = tmp_path / "shutdown.json"
    template.write_text(json.dumps([{
        "natural_spec_path": "missing/nlspec.txt",
        "interface_path": "missing/shutdown.is",
        "verification_header_path": "missing/shutdown_ver.h",
        "headers_dir": "missing/headers",
    }]))
    result = run_server._run_pipeline_from_template({"template": str(template), "models": ["openai/fixture"]}, defer_execute=True)
    assert result["ok"] is False
    assert "Project Mode" in result["error"]
    assert "verification_header_path" in result["error"]
    assert "natural_spec_path" in result["error"]
    assert len(result["missing_inputs"]) == 4
    assert not (tmp_path / "gui_tmp").exists()


def test_template_preflight_checks_manifest_and_nested_verification_header(tmp_path):
    header = tmp_path / "types.h"
    header.write_text("typedef int value_t;")
    config = {"headers_dir": str(tmp_path), "headers_manifest": {"types.h": "", "missing.h": ""},
              "critic_options": {"framac-wp": {"verification_header_template_path": str(tmp_path / "absent_ver.h")}}}
    errors = run_server._template_input_errors([config])
    assert len(errors) == 2
    assert "prompt header" in errors[0]
    assert "verification_header_template_path" in errors[1]
