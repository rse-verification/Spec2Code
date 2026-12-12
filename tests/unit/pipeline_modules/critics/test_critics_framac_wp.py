from __future__ import annotations

from pathlib import Path

import pytest

from spec2code.pipeline_modules.critics import critics_framac_wp


def _make_c_file(tmp_path: Path, name: str = "main.c") -> Path:
    p = tmp_path / name
    p.write_text("int main(void){return 0;}\n", encoding="utf-8")
    return p


def test_individual_unproved_goals_include_smoke_and_locations():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["z3"], wp_timeout=10)
    output = (
        "[wp] [Failed] (Doomed) typed_main_wp_smoke_dead_code_s40 (Qed)\n"
        "[wp] main.c:88: Warning: Failed smoke-test\n"
        "[wp] [Failed] (Doomed) typed_main_wp_smoke_dead_code_s40 (Qed)\n"
        "[wp] [Unknown] typed_main_ensures_requirement_2\n"
    )
    findings = critic._extract_unproved_details(output, "verification.h")
    assert len(findings) == 2
    assert findings[0]["location"] == {"file": "main.c", "line": 88}
    assert "inconsistent proof assumptions" in findings[0]["message"]
    assert findings[1]["rule"] == "requirement_2"
    assert "not a counterexample" in findings[1]["message"]


@pytest.mark.unit
@pytest.mark.critics
def test_framac_run_builds_expected_command_and_context_flags(tmp_path, monkeypatch):
    c_file = _make_c_file(tmp_path)
    seen = {}

    def _fake_run_command(cmd, timeout, cwd=None, stream=True):
        seen["cmd"] = cmd
        seen["timeout"] = timeout
        seen["cwd"] = cwd
        seen["stream"] = stream
        return "Proved goals: 1 / 1\n", "", True, 0

    monkeypatch.setattr(critics_framac_wp, "run_command", _fake_run_command)

    critic = critics_framac_wp.FramaCWPCritic(
        solvers=["Alt-Ergo", "CVC4"],
        wp_timeout=7,
        smoke_tests=True,
        timeout=42,
        model="typed",
        rte=True,
        inline_calls="ShutdownAlgorithm_10ms",
        cache="none",
    )

    result = critic.run(
        {
            "c_file_path": str(c_file),
            "context": {
                "framac_wp_no_qed": True,
                "interface_text": "void ShutdownAlgorithm_10ms(void);",
            },
        }
    )

    assert result["success"] is True
    assert seen["timeout"] == 42
    assert seen["cwd"] == str(tmp_path)
    assert "-wp" in seen["cmd"]
    assert "-wp-status" in seen["cmd"]
    assert seen["stream"] is False
    assert "-inline-calls ShutdownAlgorithm_10ms" in seen["cmd"]
    assert "-wp-rte" in seen["cmd"]
    assert "-wp-no-qed" in seen["cmd"]
    assert "-wp-smoke-tests" in seen["cmd"]
    assert "-wp-prover Alt-Ergo,CVC4" in seen["cmd"]
    assert "-wp-timeout 7" in seen["cmd"]
    assert "-wp-model typed" in seen["cmd"]
    assert "-wp-cache none" in seen["cmd"]

    native = result["metrics"]["native"]
    assert native["inline_targets"] == ["ShutdownAlgorithm_10ms"]
    assert native["rte"] is True
    assert native["wp_timeout"] == 7
    assert native["inline_calls"] == "ShutdownAlgorithm_10ms"
    assert native["cache"] == "none"


@pytest.mark.unit
def test_framac_rejects_unknown_cache_mode():
    with pytest.raises(ValueError, match="cache mode"):
        critics_framac_wp.FramaCWPCritic(solvers=[], wp_timeout=2, cache="unknown")


@pytest.mark.unit
@pytest.mark.critics
def test_framac_inline_calls_argument_is_shell_quoted(tmp_path, monkeypatch):
    c_file = _make_c_file(tmp_path)
    seen = {}

    def _fake_run_command(cmd, timeout, cwd=None, stream=True):
        seen["cmd"] = cmd
        return "Proved goals: 1 / 1\n", "", True, 0

    monkeypatch.setattr(critics_framac_wp, "run_command", _fake_run_command)

    critic = critics_framac_wp.FramaCWPCritic(
        solvers=["Alt-Ergo"],
        wp_timeout=2,
        inline_calls="foo bar",
    )
    critic.run({"c_file_path": str(c_file)})

    assert "-inline-calls 'foo bar'" in seen["cmd"]


@pytest.mark.unit
@pytest.mark.critics
@pytest.mark.parametrize("timed_out", [False, True])
def test_wp_status_is_parsed_and_retained_but_not_printed(tmp_path, monkeypatch, capsys, timed_out):
    c_file = _make_c_file(tmp_path)
    total = 2 if timed_out else 1
    status = "Goal Post-condition 'test_property':\nLet internal_formula = 12345.\n"
    output = (
        ("[wp] [Timeout] typed_real_main_ensures_test_property\n" if timed_out else "")
        + f"[wp] Proved goals: 1 / {total}\n"
        + ("  Timeout: 1\n" if timed_out else "")
        + status
    )

    def fake_run(command, timeout, cwd=None, stream=True):
        assert "-wp-status" in command
        assert stream is False
        if stream:
            print(output)
        return output, "solver diagnostic retained\n", True, 0, {}

    monkeypatch.setattr(critics_framac_wp, "run_command", fake_run)
    result = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2).run(
        {"c_file_path": str(c_file)}
    )

    console = capsys.readouterr().out
    assert f"1 of {total} goals proved" in console
    assert "internal_formula" not in console
    assert "Goal Post-condition" not in console
    assert status in result["raw_output"]
    assert "solver diagnostic retained" in result["raw_output"]
    assert result["success"] is not timed_out
    if timed_out:
        assert result["outcome"] == "timed_out"
        assert result["repairable"] is True
        assert "test_property" in console
        assert result["findings"][0]["rule"] == "test_property"


@pytest.mark.unit
@pytest.mark.critics
def test_framac_run_timeout_returns_failure_with_native(tmp_path, monkeypatch):
    c_file = _make_c_file(tmp_path)

    monkeypatch.setattr(
        critics_framac_wp,
        "run_command",
        lambda cmd, timeout, cwd=None, stream=True: ("", "timed out", False),
    )

    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    result = critic.run({"c_file_path": str(c_file), "timeout": 9})

    assert result["success"] is False
    assert result["summary"] == "Timeout"
    assert result["score"] == 0.0
    assert result["findings"][0]["message"] == "Frama-C timed out."
    assert result["metrics"]["native"]["completed"] is False
    assert result["metrics"]["native"]["timeout"] == 9


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_syntax_error_branch():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = "[kernel] noise\nSyntax error near token\n"

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is False
    assert "Syntax error detected" in result["summary"]
    assert result["findings"][0]["message"] == "Syntax error / invalid input."


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_fatal_error_branch():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = "fatal error: cannot open file\n"

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is False
    assert "Fatal error detected" in result["summary"]
    assert result["findings"][0]["message"] == "Fatal error."


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_timeout_goal_details_branch():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = (
        "Proved goals: 1 / 2\n"
        "Timeout\n"
        "Goal xyz (file main.c, line 77)\n"
    )

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is False
    assert result["score"] == pytest.approx(0.5)
    assert "Verification timed out" in result["summary"]
    assert len(result["findings"]) == 1
    assert result["findings"][0]["location"]["line"] == 77
    assert result["metrics"]["native"]["timed_out_goals"] is True


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_timeout_zero_does_not_force_failure():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = "Proved goals: 2 / 2\nTimeout: 0\n"

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is True
    assert result["summary"] == "Verification succeeded."
    assert result["score"] == 1.0


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_full_success_branch():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = "Proved goals: 3 / 3\n"

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is True
    assert result["score"] == 1.0
    assert result["summary"] == "Verification succeeded."
    assert result["metrics"]["proved_goals"] == 3
    assert result["metrics"]["total_goals"] == 3


@pytest.mark.parametrize("diagnostic", [
    "[wp] [Failed] (Doomed) typed_step_wp_smoke_dead_code_s1 (Qed)",
    "[wp] Warning: Statement specifications not yet supported (skipped).",
])
def test_full_goal_counts_cannot_hide_reported_incomplete_verification(diagnostic):
    critic = critics_framac_wp.FramaCWPCritic(solvers=["z3"], wp_timeout=2)
    result = critic._analyze_output(f"{diagnostic}\nProved goals: 3 / 3\n", "main.c", "frama-c cmd")
    assert result["success"] is False
    assert result["findings"]


@pytest.mark.unit
@pytest.mark.critics
def test_framac_analyze_output_partial_failure_branch():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    output = "Proved goals: 1 / 3\n"

    result = critic._analyze_output(output, "main.c", "frama-c cmd")

    assert result["success"] is False
    assert result["score"] == pytest.approx(1.0 / 3.0)
    assert result["summary"] == "Verification failed."
    assert "did not report individual unproved goal identifiers" in result["findings"][0]["message"]


@pytest.mark.unit
@pytest.mark.critics
def test_framac_extract_verified_goals_handles_parse_failure():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    assert critic._extract_verified_goals("garbage") == (0, 0)


@pytest.mark.unit
@pytest.mark.critics
def test_framac_extract_timeout_details_without_goal_lines():
    critic = critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)
    summary, findings = critic._extract_timeout_details("Timeout only\n", "main.c")
    assert summary == "Verification timed out."
    assert findings[0]["rule"] == "wp_timeout"
    assert findings[0]["severity"] == "warning"


def test_modern_wp_timeouts_include_goal_ids_and_contract_locations(tmp_path):
    contract = tmp_path / "cruise_ver.h"
    contract.write_text("/*@\nensures CC_HLR_CDC_01: value > 0;\nensures CC_HLR_CSM_03: value < 10;\n*/")
    output = "[wp] [Timeout] typed_real_cruise_control_ensures_CC_HLR_CDC_01 (Qed 1s)\n[wp] [Timeout] typed_real_cruise_control_ensures_CC_HLR_CSM_03 (Alt-Ergo)\nProved goals: 85 / 92\nTimeout: 7\n"
    result = critics_framac_wp.FramaCWPCritic(["Z3", "Z3", "Alt-Ergo"], 2)._analyze_output(output, str(contract), "frama-c")
    assert result["outcome"] == "timed_out"
    assert result["reason"] == "proof_goal_timeout"
    assert [f["rule"] for f in result["findings"]] == ["CC_HLR_CDC_01", "CC_HLR_CSM_03"]
    assert [f["location"]["line"] for f in result["findings"]] == [2, 3]
    assert "CC_HLR_CDC_01" in result["summary"]
    assert critics_framac_wp.FramaCWPCritic(["Z3", "Z3", "Alt-Ergo"], 2).solvers == ["Z3", "Alt-Ergo"]


@pytest.mark.parametrize(("code", "output", "outcome"), [
    (0, "Proved goals: 2 / 2\n", "passed"),
    (1, "Proved goals: 2 / 2\n", "tool_error"),
    (2, "Proved goals: 2 / 2\n", "tool_error"),
    (None, "Proved goals: 2 / 2\n", "tool_error"),
    (127, "frama-c: command not found", "skipped"),
    (1, "Syntax error near token", "failed_verification"),
    (1, "invalid user input: unknown option", "tool_error"),
    (0, "Proved goals: 1 / 2\n", "failed_verification"),
    (0, "Proved goals: 1 / 2\nTimeout: 1\n", "timed_out"),
    (0, "Proved goals: 0 / 0\n", "skipped"),
    (0, "unexpected output", "tool_error"),
    (0, "Proved goals: 3 / 2\n", "tool_error"),
])
def test_framac_verdict_requires_process_success_and_valid_proof_evidence(tmp_path, monkeypatch, code, output, outcome):
    source = _make_c_file(tmp_path)
    monkeypatch.setattr(critics_framac_wp, "run_command", lambda *a, **kw: (output, "", True, code, {}))
    result = critics_framac_wp.FramaCWPCritic([], 2).run({"c_file_path": str(source)})
    assert result["outcome"] == outcome
    assert result["success"] is (outcome == "passed")
    assert result["repairable"] is (outcome in {"failed_verification", "timed_out"})
    assert result["metrics"]["native"]["exit_code"] == code


@pytest.mark.parametrize(("file", "code", "repairable"), [
    ("candidate.h", 1, True),
    ("trusted.h", 1, False),
    ("candidate.h", -11, False),
])
def test_wp_identifies_binding_errors_in_generated_headers_without_masking_tool_failures(
    tmp_path, monkeypatch, file, code, repairable
):
    source = _make_c_file(tmp_path)
    output = (
        f"[kernel:annot-error] {file}:16: Failure:\n"
        "  unbound logic variable missing_state.\n"
        "[kernel] Frama-C aborted: invalid user input.\n"
    )
    monkeypatch.setattr(critics_framac_wp, "run_command", lambda *a, **kw: (output, "", True, code, {}))
    result = critics_framac_wp.FramaCWPCritic([], 2).run({
        "c_file_path": str(source),
        "context": {"generated_header_path": str(source.parent / "candidate.h")},
    })
    assert result["repairable"] is repairable
    assert result["outcome"] == ("failed_verification" if repairable else "tool_error")


@pytest.mark.parametrize(("file", "diagnostic", "repairable"), [
    ("candidate.c", "Cannot resolve variable prev_state", True),
    ("candidate.c", "Cannot resolve variable NULL", True),
    ("candidate.c", "Global state was already defined at candidate.c:8", True),
    ("candidate.c", "implicit cast: cast from tS32S to tBS", True),
    ("provided.h", "Cannot resolve variable NULL", False),
    ("provided.h", "implicit cast: cast from tS32S to tBS", False),
])
def test_wp_identifies_c_declaration_errors_in_generated_code(tmp_path, monkeypatch, file, diagnostic, repairable):
    wrapper = _make_c_file(tmp_path, name="verification.c")
    output = (
        f"[kernel] {file}:55: User Error:\n  {diagnostic}\n"
        "[kernel] Frama-C aborted: invalid user input.\n"
    )
    monkeypatch.setattr(critics_framac_wp, "run_command", lambda *a, **kw: (output, "", True, 1))
    result = critics_framac_wp.FramaCWPCritic([], 2).run({
        "c_file_path": str(wrapper),
        "context": {"generated_c_path": str(tmp_path / "candidate.c")},
    })
    assert result["repairable"] is repairable
    assert result["outcome"] == ("failed_verification" if repairable else "tool_error")
    if repairable:
        assert result["findings"][0]["location"] == {"file": file, "line": 55}
        assert diagnostic in result["summary"]
