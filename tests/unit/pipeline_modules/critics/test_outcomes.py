import importlib
import subprocess
from types import SimpleNamespace

import pytest

from spec2code.pipeline_modules.critics.critics_registry import CRITIC_BUILDERS
from spec2code.pipeline_modules.critics.critics_runner import run_critics_on_artifacts
from spec2code.pipeline_modules.critics.outcomes import normalize_result
from spec2code.pipeline_modules.critics.critics_framac_wp import FramaCWPCritic
from tests.support.assertions import assert_critic_result_shape

pytestmark = pytest.mark.critics


def _critic(name, outcome):
    return SimpleNamespace(name=name, run=lambda inp: {"success": outcome == "passed", "score": 1.0 if outcome == "passed" else 0.0, "outcome": outcome})


@pytest.mark.parametrize("name", list(CRITIC_BUILDERS))
@pytest.mark.parametrize("failure", ["timeout", "missing_tool", "shell_missing_tool"])
def test_every_builtin_reports_timeouts_and_unavailable_tools(tmp_path, monkeypatch, name, failure):
    source = tmp_path / "generated.c"
    source.write_text("void step(void) {}")
    executable = tmp_path / "test.out"
    executable.write_bytes(b"fixture")
    script = tmp_path / "runner.sh"
    script.write_text("fixture")
    critic = CRITIC_BUILDERS[name]({"script_path": str(script)}, [], 1)
    module = importlib.import_module(type(critic).__module__)

    def run(*args, **kwargs):
        if failure == "missing_tool":
            raise FileNotFoundError(2, "executable unavailable", "fixture-tool")
        if failure == "shell_missing_tool":
            return "", "fixture-tool: command not found", name != "cppcheck-misra", 127, {}
        # Cppcheck's wrapper reports timed_out, other wrappers report completed.
        return "", "Timeout", name == "cppcheck-misra", None, {}

    monkeypatch.setattr(module, "_run_command_streaming" if name == "cppcheck-misra" else "run_command", run)
    if name == "polyspace-bug-finder":
        monkeypatch.setattr(module, "_command_exists", lambda path: True)
    result = critic.run({"c_file_path": str(source), "context": {"compiled_output_path": str(executable), "entry_functions": ["step"]}})
    assert_critic_result_shape(result)
    assert result["outcome"] == ("timed_out" if failure == "timeout" else "skipped")
    assert result["success"] is False
    assert result["repairable"] is False


@pytest.mark.parametrize(("exception", "outcome"), [
    (RuntimeError("critic crash"), "tool_error"),
    (PermissionError("denied"), "tool_error"),
    (FileNotFoundError("missing tool"), "skipped"),
    (subprocess.TimeoutExpired("fixture", 1), "timed_out"),
])
def test_runner_contains_plugin_failure_and_keeps_other_evidence(exception, outcome):
    def fail(inp):
        raise exception
    result = run_critics_on_artifacts(critics=[SimpleNamespace(name="broken", run=fail), _critic("working", "passed")], raw_c_path="generated.c")
    assert [r["outcome"] for r in result["critics_results"]] == [outcome, "passed"]
    assert result["critics_success"] is False
    assert result["critics_repairable"] is False
    assert result["critics_blocking"] == ["broken"]


def test_cancellation_is_not_converted_into_a_tool_error():
    def cancel(inp):
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        run_critics_on_artifacts(critics=[SimpleNamespace(name="cancel", run=cancel)], raw_c_path="generated.c")


def test_compile_failure_allows_repair_despite_dependent_valgrind_skip():
    result = run_critics_on_artifacts(critics=[_critic("compile", "failed_verification"), _critic("valgrind", "passed")], raw_c_path="generated.c")
    assert result["critics_results"][1]["outcome"] == "skipped"
    assert result["critics_results"][1]["blocked_by"] == "compile"
    assert result["critics_repairable"] is True
    assert result["critics_blocking"] == []


def test_tool_error_blocks_repair_even_when_another_critic_rejects_code():
    result = run_critics_on_artifacts(critics=[_critic("compile", "failed_verification"), _critic("wp", "tool_error")], raw_c_path="generated.c")
    assert result["critics_repairable"] is False
    assert result["critics_outcome"] == "tool_error"
    assert result["critics_blocking"] == ["wp"]


def _proof_goal_timeout(**native):
    return FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2)._analyze_output(
        "[wp] [Timeout] typed_real_step_ensures_flag_init\n[wp] Proved goals: 1 / 2\n",
        "generated.c", "frama-c", native_extra={"completed": True, "exit_code": 0, **native},
    )


def test_completed_wp_goal_timeout_remains_unproved_but_allows_repair():
    result = normalize_result(_proof_goal_timeout(), "framac-wp")
    assert result["outcome"] == "timed_out"
    assert result["success"] is False
    assert result["repairable"] is True
    assert result["reason"] == "proof_goal_timeout"
    assert result["metrics"]["proved_goals"] == 1
    assert result["metrics"]["total_goals"] == 2


@pytest.mark.parametrize("native", [
    {"completed": False}, {"exit_code": 1}, {"exit_code": None},
    {"exit_code": False}, {"timed_out_goals": False},
])
def test_incomplete_or_failed_wp_process_cannot_claim_repair_eligibility(native):
    result = normalize_result({**_proof_goal_timeout(**native), "repairable": True}, "framac-wp")
    assert result["success"] is False
    assert result["repairable"] is False


@pytest.mark.parametrize("counts", [(0, 0), (2, 2), (3, 2), (True, 2), (1, "2")])
def test_proof_timeout_requires_valid_nonempty_unproved_goal_counts(counts):
    raw = _proof_goal_timeout()
    raw["metrics"].update(proved_goals=counts[0], total_goals=counts[1])
    assert normalize_result(raw, "framac-wp")["repairable"] is False


def test_goal_timeout_and_misra_failure_can_be_repaired_together():
    wp = SimpleNamespace(name="framac-wp", run=lambda inp: _proof_goal_timeout())
    result = run_critics_on_artifacts(
        critics=[_critic("compile", "passed"), wp, _critic("cppcheck-misra", "failed_verification")],
        raw_c_path="generated.c",
    )
    assert result["critics_success"] is False
    assert result["critics_outcome"] == "timed_out"
    assert result["critics_repairable"] is True
    assert result["critics_blocking"] == []


def test_operational_failure_still_blocks_a_repairable_goal_timeout():
    wp = SimpleNamespace(name="framac-wp", run=lambda inp: _proof_goal_timeout())
    result = run_critics_on_artifacts(
        critics=[wp, _critic("cppcheck-misra", "tool_error")], raw_c_path="generated.c",
    )
    assert result["critics_repairable"] is False
    assert result["critics_blocking"] == ["cppcheck-misra"]


def test_empty_critic_selection_is_not_a_pass():
    result = run_critics_on_artifacts(critics=[], raw_c_path="generated.c")
    assert result["critics_success"] is False
    assert result["critics_outcome"] == "skipped"
    assert result["critics_repairable"] is False


@pytest.mark.parametrize("value", [None, {}, {"success": True, "score": float("nan")}, {"success": False, "outcome": "passed", "score": 1.0}, {"success": True, "outcome": "invented", "score": 1.0}])
def test_invalid_plugin_verdict_is_a_tool_error(value):
    result = normalize_result(value, "plugin")
    assert result["outcome"] == "tool_error"
    assert result["repairable"] is False


def test_legacy_plugin_results_keep_success_and_partial_scores():
    result = normalize_result({"success": False, "score": 0.5}, "plugin")
    assert result["outcome"] == "failed_verification"
    assert result["score"] == 0.5
    assert result["repairable"] is True


@pytest.mark.parametrize("timeout", [0, -1, "invalid"])
def test_invalid_critic_timeout_is_configuration_failure(timeout):
    result = run_critics_on_artifacts(critics=[_critic("compile", "passed")], raw_c_path="generated.c", critic_configs={"compile": {"timeout": timeout}})
    assert result["critics_outcome"] == "tool_error"
    assert result["critics_repairable"] is False


def test_esbmc_success_text_does_not_override_failed_process(tmp_path, monkeypatch):
    from spec2code.pipeline_modules.critics import critics_esbmc

    source = tmp_path / "generated.c"
    source.write_text("void step(void) {}")
    monkeypatch.setattr(critics_esbmc, "run_command", lambda *a, **kw: ("VERIFICATION SUCCESSFUL", "runtime crashed", True, 1, {}))
    result = critics_esbmc.ESBMCCritic().run({"c_file_path": str(source), "context": {"entry_functions": ["step"]}})
    assert result["outcome"] == "tool_error"
    assert result["success"] is False
    assert result["score"] == 0.0
    assert result["summary"] == "ESBMC process failed (exit=1)."
