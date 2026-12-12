from __future__ import annotations

from pathlib import Path

import pytest

from spec2code.pipeline_modules.critics import critics_framac_wp, critics_vernfr


def _write_file(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(("code", "repairable"), [
    ('#include "contracts.h"\nstatic float speed = 0;\n', True),
    ('static float speed = 0;\n#include "contracts.h"\n', False),
    ('/*\n#include "contracts.h"\n*/\nstatic float speed = 0;\n', False),
])
def test_framac_consumers_attribute_early_contract_include_to_candidate(tmp_path, monkeypatch, code, repairable):
    source = _write_file(tmp_path / "candidate.c", code)
    wrapper = _write_file(tmp_path / "verification.c", '#include "candidate.c"\n')
    contract = _write_file(tmp_path / "contracts.h", "/*@ requires speed == 0; */\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")
    diagnostics = (
        f"[kernel:annot-error] {contract}:1: Failure:\n"
        "  unbound logic variable speed.\n"
        "[kernel] User Error: warning annot-error treated as fatal error.\n"
        "[kernel] Frama-C aborted: invalid user input.\n"
    )
    for module in (critics_vernfr, critics_framac_wp):
        monkeypatch.setattr(module, "run_command", lambda *args, **kwargs: (diagnostics, "", True, 1))
    vernfr = critics_vernfr.VernfrCritic(default_script_path=str(script))
    wp = critics_framac_wp.FramaCWPCritic([], 2)
    context = {"generated_c_path": str(source)}
    for critic, path in ((vernfr, source), (wp, wrapper)):
        result = critic.run({"c_file_path": str(path), "context": context})
        assert result["outcome"] == ("failed_verification" if repairable else "tool_error")
        assert result["repairable"] is repairable
        if repairable:
            assert result["findings"][0]["location"] == {"file": str(source), "line": 1}
            assert "before declaring 'speed'" in result["summary"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_missing_input_file_fails(tmp_path):
    critic = critics_vernfr.VernfrCritic(default_script_path=str(tmp_path / "runner.sh"))
    result = critic.run({"c_file_path": str(tmp_path / "missing.c")})

    assert result["success"] is False
    assert "File does not exist" in result["summary"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_missing_script_path_fails(tmp_path):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    critic = critics_vernfr.VernfrCritic(default_script_path=None)

    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert "Missing context['script_path']" in result["summary"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_script_not_found_fails(tmp_path):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    critic = critics_vernfr.VernfrCritic(default_script_path=str(tmp_path / "missing.sh"))

    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert "Script not found" in result["summary"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_timeout_fails(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: ("", "timed out", False, None),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file), "timeout": 11})

    assert result["success"] is False
    assert result["summary"] == "Tool timeout"
    assert result["metrics"]["timeout"] == 11


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_non_zero_exit_code_fails_with_findings(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    raw = "Checking rule R1\nERROR: violation detected\n"
    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: (raw, "", True, 2),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert result["metrics"]["exit_code"] == 2
    assert len(result["findings"]) >= 1
    assert result["findings"][0]["rule"] == "R1"


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_heuristic_error_without_exit_code_fails(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: ("some output\nfailed to verify\n", "", True, None),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert result["score"] == 0.0
    assert "failed" in result["summary"].lower() or "error" in result["summary"].lower()


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_success_path(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: ("all checks passed\n", "", True, 0),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is True
    assert result["score"] == 1.0
    assert result["summary"] == "VernFr checks passed."
    assert result["findings"] == []


@pytest.mark.parametrize("kind", ["control-flow", "data-flow"])
def test_bundled_scripts_get_only_the_new_upstream_arguments(tmp_path, monkeypatch, kind):
    source = _write_file(tmp_path / "module.c")
    script = critics_vernfr.BUNDLED_VERNFR_SCRIPTS[kind]
    commands = []

    def run(command, timeout):
        commands.append(command)
        return "all checks passed", "", True, 0

    monkeypatch.setattr(critics_vernfr, "run_command", run)
    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(source), "context": {"main": "legacy_entry"}})
    assert result["success"]
    assert f"{kind}-check.sh" in commands[0]
    assert "--modname module" in commands[0]
    assert "--main" not in commands[0]


def test_upstream_warnings_remain_visible_without_failing_the_critic(tmp_path, monkeypatch):
    source = _write_file(tmp_path / "module.c")
    script = _write_file(tmp_path / "runner.sh")
    raw = "Checking rule CFR1\n[nfr] module.c:3: Warning: Invalid assertion in a call.\n"
    monkeypatch.setattr(critics_vernfr, "run_command", lambda *args: (raw, "", True, 0))
    result = critics_vernfr.VernfrCritic(default_script_path=str(script)).run({"c_file_path": str(source)})
    assert result["success"]
    assert result["findings"][0]["severity"] == "warning"
    assert result["findings"][0]["rule"] == "CFR1"
    assert result["findings"][0]["location"] == {"file": "module.c", "line": 3}


def test_upstream_script_argument_error_is_operational(tmp_path, monkeypatch):
    source = _write_file(tmp_path / "module.c")
    script = _write_file(tmp_path / "runner.sh")
    monkeypatch.setattr(critics_vernfr, "run_command", lambda *args: ("Unknown option: --bad", "", True, 1))
    result = critics_vernfr.VernfrCritic(default_script_path=str(script)).run({"c_file_path": str(source)})
    assert result["outcome"] == "tool_error"


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_builds_command_with_context_and_extra_args(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "module file.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "scripts" / "runner.sh", "#!/bin/bash\n")
    folder = _write_file(tmp_path / "input dir" / "x.txt", "x").parent

    seen = {}

    def _fake_run_command(cmd, timeout):
        seen["cmd"] = cmd
        seen["timeout"] = timeout
        return "ok\n", "", True, 0

    monkeypatch.setattr(critics_vernfr, "run_command", _fake_run_command)

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script), timeout=90)
    result = critic.run(
        {
            "c_file_path": str(c_file),
            "extra_args": ["--from-input"],
            "context": {
                "folder": str(folder),
                "modname": "mod_custom",
                "main": "entry_main",
                "extra_args": ["--from-context"],
            },
        }
    )

    assert result["success"] is True
    assert seen["timeout"] == 90
    assert "bash" in seen["cmd"]
    assert "--folder" in seen["cmd"]
    assert "--modname mod_custom" in seen["cmd"]
    assert "--main entry_main" in seen["cmd"]
    assert "--from-context" in seen["cmd"]
    assert "--from-input" in seen["cmd"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_infers_main_from_interface_text_when_missing(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "sgmm.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    seen = {}

    def _fake_run_command(cmd, timeout):
        seen["cmd"] = cmd
        return "ok\n", "", True, 0

    monkeypatch.setattr(critics_vernfr, "run_command", _fake_run_command)

    iface = """
    module sgmm {
      entry_functions: {
        void Sgmm_10ms(void),
        void Sgmm_100ms(void)
      }
    }
    """
    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file), "context": {"interface_text": iface}})

    assert result["success"] is True
    assert "--main Sgmm_10ms" in seen["cmd"]


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_helper_extract_findings_and_fallback_message():
    raw = "Checking rule RULE_X\nException: boom\n"
    findings = critics_vernfr._extract_findings("vernfr", raw, "main.c")
    assert findings[0]["rule"] == "RULE_X"
    assert findings[0]["severity"] == "error"

    fallback = critics_vernfr._extract_findings("vernfr", "", "main.c")
    assert fallback[0]["message"] == "VernFr failed."


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_helper_has_error_and_join_output_and_infer_modname():
    assert critics_vernfr._has_error("line\nerror: bad\n") is True
    assert critics_vernfr._has_error("Unexpected error (Parser_lib.Ispec_parser.MenhirBasics.Error).") is True
    assert critics_vernfr._has_error("all good\n") is False

    joined = critics_vernfr._join_output("a\n", "b\n")
    assert joined.endswith("\n")
    assert "a" in joined and "b" in joined

    assert critics_vernfr._infer_modname("/tmp/foo.c") == "foo"
    assert critics_vernfr._infer_modname("/tmp/foo.txt") == "foo"
    assert critics_vernfr._infer_main_from_interface_text("entry_functions: { void Foo_bar(void) }") == "Foo_bar"


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_nonzero_exit_code_fails_even_if_output_looks_clean(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: ("all checks passed\n", "", True, 1),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert result["score"] == 0.0
    assert result["metrics"]["exit_code"] == 1


@pytest.mark.unit
@pytest.mark.critics
def test_vernfr_run_parser_crash_output_without_exit_code_fails(tmp_path, monkeypatch):
    c_file = _write_file(tmp_path / "main.c", "int main(void){return 0;}\n")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")

    raw = "Unexpected error (Parser_lib.Ispec_parser.MenhirBasics.Error).\nPlease report as 'crash'\n"
    monkeypatch.setattr(
        critics_vernfr,
        "run_command",
        lambda cmd, timeout: (raw, "", True),
    )

    critic = critics_vernfr.VernfrCritic(default_script_path=str(script))
    result = critic.run({"c_file_path": str(c_file)})

    assert result["success"] is False
    assert result["score"] == 0.0
    assert len(result["findings"]) >= 1
    assert result["outcome"] == "tool_error"
    assert result["reason"] == "interface_parse_error"


@pytest.mark.parametrize("exit_code", [None, 125])
def test_menhir_backtrace_is_one_interface_tool_error_not_multiple_code_findings(tmp_path, monkeypatch, exit_code):
    source = _write_file(tmp_path / "main.c", "int main(void) { return 0; }")
    script = _write_file(tmp_path / "runner.sh", "#!/bin/bash\n")
    interface = _write_file(tmp_path / "main.is", "malformed interface")
    raw = "Checking rule R1\nThe full backtrace is:\nUnexpected error (Parser_lib.Ispec_parser.MenhirBasics.Error).\nPlease report as 'crash' at https://git.frama-c.com/pub/frama-c/issues\n"
    monkeypatch.setattr(critics_vernfr, "run_command", lambda *a, **kw: (raw, "", True, exit_code, {}))
    result = critics_vernfr.VernfrCritic(default_script_path=str(script)).run({"c_file_path": str(source), "context": {"interface_path": str(interface)}})
    assert result["outcome"] == "tool_error"
    assert result["repairable"] is False
    assert len(result["findings"]) == 1
    assert result["findings"][0]["location"]["file"] == str(interface)
    assert result["findings"][0]["rule"] == "interface_parse_error"
    assert result["raw_output"].strip() == raw.strip()
