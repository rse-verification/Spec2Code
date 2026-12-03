"""Rejected verification requests must not invoke critics or mutate inputs."""
import pytest

from spec2code.gui import run_server


@pytest.fixture
def verification_input(tmp_path, monkeypatch):
    monkeypatch.setattr(run_server, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_server, "GUI_TMP_DIR", tmp_path / "staging")
    monkeypatch.setattr(run_server, "REPORTS_DIR", tmp_path / "reports")
    # Treat only this test's repository as a permitted root.
    monkeypatch.setattr(run_server, "_is_safe_runtime_path", lambda path, runtime_env=None: path.is_relative_to(tmp_path))
    source = tmp_path / "controller.c"
    source.write_text("int step(void) { return 0; }\n")

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid verification request invoked a critic")

    monkeypatch.setattr(run_server, "build_critics_from_names", unexpected)
    yield source
    assert source.read_text() == "int step(void) { return 0; }\n"


@pytest.mark.parametrize("field,value,message", [
    ("generated_header_path", "../outside.h", "inside repository"),
    ("generated_header_path", "missing.h", "generated_header_path not found"),
    ("test_harness_path", "../outside.c", "inside repository"),
    ("test_harness_path", "missing.c", "test_harness_path not found"),
    ("include_dirs", ["../outside"], "inside repository"),
    ("generated_files", ["../outside.c"], "inside repository"),
    ("headers_dir", "../outside", "inside repository"),
    ("headers_dir", "missing", "headers_dir not found"),
    ("timeout", "invalid", "positive integer"),
    ("timeout", -1, "positive integer"),
    ("critic_options", {"framac-wp": {"formal_c_path": "../outside.h"}}, "inside repository"),
    ("critic_options", {"framac-wp": {"formal_c_path": "missing.h"}}, "formal_c_path not found"),
])
def test_invalid_paths_and_timeout_are_rejected(verification_input, field, value, message):
    result = run_server._run_verify_files({"c_file_path": str(verification_input), field: value})
    assert not result["ok"]
    assert message in result["error"]


@pytest.mark.parametrize("options,message", [
    ({"control_flow": False, "data_flow": False}, "both control_flow and data_flow"),
    ({"interface_path": "../outside.is"}, "inside repository"),
    ({"interface_path": "missing.is"}, "not found"),
    ({"interface_path": "controller.is", "control_script_path": "missing.sh"}, "not found"),
    ({"interface_path": "controller.is", "control_flow": False, "data_script_path": "missing.sh"}, "not found"),
])
def test_vernfr_configuration_errors_prevent_analysis(verification_input, options, message):
    verification_input.with_suffix(".is").write_text("void step(void);")
    result = run_server._run_verify_files({
        "c_file_path": str(verification_input), "critics": ["vernfr"],
        "critic_options": {"vernfr": options},
    })
    assert not result["ok"]
    assert message in result["error"]


def test_header_copy_failure_cleans_staging_and_keeps_source(verification_input, monkeypatch):
    headers = verification_input.parent / "headers"
    headers.mkdir()
    (headers / "types.h").write_text("typedef int T;")

    def denied(**kwargs):
        raise PermissionError("fixture copy denied")

    monkeypatch.setattr(run_server, "_copy_headers_flat", denied)
    result = run_server._run_verify_files({
        "c_file_path": str(verification_input), "headers_dir": str(headers),
        "cleanup_after_verify": True,
    })
    assert not result["ok"]
    assert "Failed to copy headers: fixture copy denied" in result["error"]
    assert list(run_server.GUI_TMP_DIR.iterdir()) == []
    assert not (verification_input.parent / "types.h").exists()
