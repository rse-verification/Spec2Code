from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from spec2code.core import pipeline_executor
from spec2code.core.generation_policy import resolve_policy
from spec2code.pipeline_modules.config_loader import PreparedConfig
from spec2code.pipeline_modules.critics import critics_framac_wp


class _FakeLLM:
    def prompt(self, filled_prompt, stream=False, temperature=0.7):
        return {"raw": "ok", "prompt": filled_prompt, "temperature": temperature}


class _FakeRuntime:
    def __init__(self, model_names):
        self.llms_available = {name: _FakeLLM() for name in model_names}


@pytest.mark.unit
def test_pipeline_executor_uses_package_prepared_config():
    assert pipeline_executor.PreparedConfig is PreparedConfig


def test_policy_violation_is_saved_and_repaired_before_running_critics(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    policy = resolve_policy({"preset": "modular-verified"})
    cfg.raw_config = {"generation_policy": policy}
    cfg.max_generation_iterations = 2
    runtime = _FakeRuntime(cfg.llms_used)
    accepted = "/*@ assigns \\nothing; ensures \\result == 1; */ static int f(void) {return 1;}"
    responses = iter([
        "/*@ admit ensures 0; */ static int f(void) {return 1;}",
        accepted,
    ])
    monkeypatch.setattr(pipeline_executor, "extract_llm_response_info", lambda response: {
        "code": next(responses), "generated_header": "int entry(void);",
    })
    processed = []

    def process(**kwargs):
        processed.append(kwargs["generated_code"])
        return {"critics_success": True, "verify_success": True, "critics_results": []}

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", process)
    assert pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)
    assert processed == [accepted]
    sample_dir = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    rejected = json.loads((sample_dir / "attempt_000/output.json").read_text())
    repaired = json.loads((sample_dir / "output.json").read_text())
    assert rejected["error_type"] == "generation_policy"
    assert rejected["configuration"]["generation_policy"] == policy
    assert rejected["error"] in repaired["filled_prompt"]


def _make_cfg(tmp_path: Path, *, n_programs: int = 1, with_module_state: bool = False):
    headers_dir = tmp_path / "headers"
    headers_dir.mkdir(parents=True, exist_ok=True)
    (headers_dir / "types.h").write_text("typedef int tI32;\n", encoding="utf-8")

    interface_path = tmp_path / "shutdown_algorithm.is"
    interface_path.write_text("void ShutdownAlgorithm_10ms(void);\n", encoding="utf-8")

    csi = SimpleNamespace(
        input_natural_language_specification="nlspec",
        input_interface="void ShutdownAlgorithm_10ms(void);\n",
        input_headers=[],
        input_types_header_filename="types.h",
        headers_dir=str(headers_dir),
        module_state_header_filename="module_state_and_constants.h" if with_module_state else None,
        module_state_header_content="#define X 1\n" if with_module_state else None,
    )

    return SimpleNamespace(
        name="cfg-name",
        case_study="shutdown_algorithm",
        selected_prompt_template="zero-shot",
        llms_used=["test-llm-shutdown"],
        n_programs_generated=n_programs,
        output_folder=str(tmp_path / "output"),
        temperature=0.4,
        headers_dir=str(headers_dir),
        include_dirs=[str(headers_dir)],
        critics=["compile"],
        critics_instances=[SimpleNamespace(name="compile", run=lambda inp: inp)],
        timeout_s=77,
        debug=False,
        copy_headers_to_output=True,
        case_study_inputs=csi,
        filled_prompt="PROMPT",
        interface_path=str(interface_path),
        critic_context={"framac_wp_no_qed": True},
        critic_options={"framac-wp": {"verification_header_template_path": str(headers_dir / "ver.h")}},
    )


@pytest.mark.unit
def test_execute_pipeline_prepared_validates_filled_prompt(tmp_path):
    cfg = _make_cfg(tmp_path)
    cfg.filled_prompt = ""
    runtime = _FakeRuntime(cfg.llms_used)

    with pytest.raises(RuntimeError, match="filled_prompt"):
        pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)


@pytest.mark.unit
def test_execute_pipeline_prepared_validates_critics_presence(tmp_path):
    cfg = _make_cfg(tmp_path)
    cfg.critics_instances = None
    cfg.critics = None
    runtime = _FakeRuntime(cfg.llms_used)

    with pytest.raises(RuntimeError, match="critics instances"):
        pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)


@pytest.mark.unit
def test_execute_pipeline_prepared_validates_interface_not_empty(tmp_path):
    cfg = _make_cfg(tmp_path)
    cfg.case_study_inputs.input_interface = "\n"
    runtime = _FakeRuntime(cfg.llms_used)

    with pytest.raises(ValueError, match="input_interface is empty"):
        pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)


@pytest.mark.unit
def test_execute_pipeline_prepared_happy_path_writes_outputs_and_copies_files(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    runtime = _FakeRuntime(cfg.llms_used)

    monkeypatch.setattr(
        pipeline_executor,
        "extract_llm_response_info",
        lambda output_llm: {"code": "int main(void){return 0;}\n", "generated_header": "#pragma once\n"},
    )

    seen = {}

    def _fake_process_llm_generated_code(**kwargs):
        seen["kwargs"] = kwargs
        return {"verify_success": True, "critics_success": True, "critics_score": 1.0, "findings": []}

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", _fake_process_llm_generated_code)

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    llm_dir = Path(cfg.output_folder) / "test-llm-shutdown"
    sample_dir = llm_dir / "sample_000"
    attempt_dir = sample_dir / "attempt_000"
    assert (llm_dir / "prompt.txt").is_file()
    assert (sample_dir / "output.json").is_file()
    assert (attempt_dir / "output.json").is_file()
    assert (llm_dir / "output.json").is_file()
    assert (Path(cfg.output_folder) / "output_pipeline.json").is_file()

    # copied headers + interface into attempt folder
    assert (attempt_dir / "types.h").is_file()
    assert (attempt_dir / "shutdown_algorithm.is").is_file()

    settings = seen["kwargs"]["settings"]
    assert settings.timeout_s == 77
    assert settings.critic_context.get("framac_wp_no_qed") is True
    assert settings.critic_options["framac-wp"]["verification_header_template_path"].endswith("ver.h")

    with (Path(cfg.output_folder) / "output_pipeline.json").open("r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["name"] == "cfg-name"
    assert data["input_headers"] == []
    assert "input_headers_json" not in data
    assert "module_state_header_content" not in data
    assert "total_elapsed_time" in data


@pytest.mark.unit
def test_execute_pipeline_prepared_records_real_parse_error_and_continues_samples(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path, n_programs=2)
    runtime = _FakeRuntime(cfg.llms_used)

    responses = iter(["truncated output", json.dumps({"c": "int f(void){return 0;}", "h": "int f(void);"})])
    runtime.llms_available[cfg.llms_used[0]] = SimpleNamespace(prompt=lambda *a, **kw: SimpleNamespace(text=lambda: next(responses)))

    calls = {"n": 0}

    def _fake_process_llm_generated_code(**kwargs):
        calls["n"] += 1
        return {"verify_success": True, "critics_success": True, "critics_score": 1.0, "findings": []}

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", _fake_process_llm_generated_code)

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    assert calls["n"] == 1
    sample = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    failure = json.loads((sample / "output.json").read_text())
    assert failure["raw_output"] == "truncated output"
    assert failure["critics_success"] is False
    assert failure["critics_results"] == []
    assert failure["generation_stop_reason"] == "max_generation_iterations_reached"
    assert (sample / "attempt_000/output.json").is_file()


@pytest.mark.unit
def test_real_parse_failure_is_repaired_with_raw_response_and_diagnostics(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    cfg.max_generation_iterations = 3
    raw_failure = 'BEGIN_C\nint f(void) { return 0; }\nEND_C'
    responses = iter([raw_failure, json.dumps({"c": "int f(void){return 0;}", "h": "int f(void);"})])
    prompts = []

    def prompt(text, **kwargs):
        prompts.append(text)
        raw = next(responses)
        return SimpleNamespace(text=lambda: raw)

    runtime = SimpleNamespace(llms_available={cfg.llms_used[0]: SimpleNamespace(prompt=prompt)})
    processed = []
    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", lambda **kw: processed.append(kw) or {"critics_success": True})
    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)
    assert len(prompts) == 2
    assert len(processed) == 1
    assert "one complete BEGIN_C/END_C" in prompts[1]
    assert raw_failure in prompts[1]
    sample = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    result = json.loads((sample / "output.json").read_text())
    assert "error" not in result
    assert result["generation_attempt_count"] == 2
    assert result["generation_attempts"][0]["error"]
    assert result["generation_stop_reason"] == "all_critics_passed"
    assert result["exact_model_used"] == cfg.llms_used[0]


@pytest.mark.unit
def test_execute_pipeline_prepared_applies_module_state_injection(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path, with_module_state=True)
    runtime = _FakeRuntime(cfg.llms_used)

    monkeypatch.setattr(
        pipeline_executor,
        "extract_llm_response_info",
        lambda output_llm: {"code": "int main(void){return 0;}\n", "generated_header": "#pragma once\n"},
    )

    injected = {"called": False}

    def _fake_inject(code, header_name, header_content):
        injected["called"] = True
        assert header_name == "module_state_and_constants.h"
        assert "#define X 1" in header_content
        return "/* injected */\n" + code

    monkeypatch.setattr(pipeline_executor, "_inject_module_state_constants", _fake_inject)

    seen = {}

    def _fake_process_llm_generated_code(**kwargs):
        seen["code"] = kwargs["generated_code"]
        return {"verify_success": True, "critics_success": True, "critics_score": 1.0, "findings": []}

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", _fake_process_llm_generated_code)

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    assert injected["called"] is True
    assert seen["code"].startswith("/* injected */")


@pytest.mark.unit
def test_execute_pipeline_prepared_uses_interface_stem_for_generated_c_filename(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    cfg.case_study = "sgmm_full"
    cfg.interface_path = str(tmp_path / "sgmm.is")
    Path(cfg.interface_path).write_text("void Sgmm_10ms(void);\n", encoding="utf-8")

    runtime = _FakeRuntime(cfg.llms_used)

    monkeypatch.setattr(
        pipeline_executor,
        "extract_llm_response_info",
        lambda output_llm: {"code": "int main(void){return 0;}\n", "generated_header": "#pragma once\n"},
    )

    seen = {}

    def _fake_process_llm_generated_code(**kwargs):
        seen["file_path"] = kwargs["file_path"]
        return {"verify_success": True, "critics_success": True, "critics_score": 1.0, "findings": []}

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", _fake_process_llm_generated_code)

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    assert Path(seen["file_path"]).name == "sgmm.c"


@pytest.mark.unit
def test_llm_output_dir_name_sanitizes_bedrock_profile_name_for_windows_fs():
    raw = "bedrock-profile/arn:aws:bedrock:eu-west-1:123:inference-profile/eu.anthropic.claude-3-7-sonnet-20250219-v1:0"
    out = pipeline_executor._llm_output_dir_name(raw)

    assert out
    assert len(out) <= 80
    assert ":" not in out
    assert "/" not in out and "\\" not in out


@pytest.mark.unit
def test_execute_pipeline_prepared_writes_output_txt_with_timing_metrics(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    runtime = _FakeRuntime(cfg.llms_used)

    monkeypatch.setattr(
        pipeline_executor,
        "extract_llm_response_info",
        lambda output_llm: {"code": "int main(void){return 0;}\n", "generated_header": "#pragma once\n"},
    )

    monkeypatch.setattr(
        pipeline_executor,
        "process_llm_generated_code",
        lambda **kwargs: {
            "verify_success": True,
            "critics_success": True,
            "critics_score": 1.0,
            "critics_results": [
                {
                    "tool": "compile",
                    "metrics": {
                        "elapsed_time_s": 1.1,
                        "process_real_s": 1.0,
                        "process_user_s": 0.6,
                        "process_sys_s": 0.2,
                    },
                }
            ],
        },
    )

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    llm_dir = Path(cfg.output_folder) / pipeline_executor._llm_output_dir_name(cfg.llms_used[0])
    out_txt = llm_dir / "sample_000" / "output.txt"
    assert out_txt.is_file()
    content = out_txt.read_text(encoding="utf-8")
    assert "elapsed_time_s" in content
    assert "process_real_s" in content
    assert "process_user_s" in content
    assert "process_sys_s" in content


@pytest.mark.unit
def test_execute_pipeline_prepared_retries_until_critics_pass(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    cfg.max_generation_iterations = 3
    runtime = _FakeRuntime(cfg.llms_used)

    monkeypatch.setattr(
        pipeline_executor,
        "extract_llm_response_info",
        lambda output_llm: {"code": "int main(void){return 0;}\n", "generated_header": "#pragma once\n"},
    )

    critic_results = [
        {"verify_success": False, "critics_success": False, "critics_score": 0.0, "critics_results": []},
        {"verify_success": True, "critics_success": True, "critics_score": 1.0, "critics_results": []},
    ]
    process_calls = {"n": 0}

    def _fake_process_llm_generated_code(**kwargs):
        process_calls["n"] += 1
        return critic_results.pop(0)

    repair_prompts = []

    def _fake_build_repair_prompt(**kwargs):
        repair_prompts.append(kwargs)
        return kwargs["original_prompt"] + "\nREPAIR"

    monkeypatch.setattr(pipeline_executor, "process_llm_generated_code", _fake_process_llm_generated_code)
    monkeypatch.setattr(pipeline_executor, "_build_repair_prompt", _fake_build_repair_prompt)

    pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)

    output_json = Path(cfg.output_folder) / "test-llm-shutdown" / "sample_000" / "output.json"
    data = json.loads(output_json.read_text(encoding="utf-8"))

    assert process_calls["n"] == 2
    assert len(repair_prompts) == 1
    assert data["critics_success"] is True
    assert data["generation_stop_reason"] == "all_critics_passed"
    assert data["generation_attempt_count"] == 2
    assert [attempt["critics_success"] for attempt in data["generation_attempts"]] == [False, True]
    assert [attempt["generation_iteration"] for attempt in data["generation_attempts"]] == [0, 1]
    assert all(attempt["total_elapsed_time_attempt"] >= 0 for attempt in data["generation_attempts"])


@pytest.mark.unit
@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_one_repair_retries_completed_wp_goal_timeouts_with_full_feedback(tmp_path, monkeypatch, repair_succeeds):
    cfg = _make_cfg(tmp_path)
    # The GUI maps one repair iteration to two total generation attempts.
    cfg.max_generation_iterations = 2
    cfg.critic_options = {}
    cfg.critics = ["compile", "framac-wp", "cppcheck-misra"]
    prompts = []
    checks = {"wp": 0, "misra": 0}
    response = "BEGIN_C\nvoid ShutdownAlgorithm_10ms(void) {}\nEND_C\nBEGIN_H\nvoid ShutdownAlgorithm_10ms(void);\nEND_H"

    def prompt(text, **kwargs):
        prompts.append(text)
        return SimpleNamespace(text=lambda: response)

    def wp_command(*args, **kwargs):
        checks["wp"] += 1
        if checks["wp"] > 1 and repair_succeeds:
            return "[wp] Proved goals: 2 / 2\n", "", True, 0, {}
        return ("[wp] [Timeout] typed_real_step_ensures_flag_init\n"
                "[wp] Proved goals: 1 / 2\n"
                "Goal Post-condition flag_init:\nGOOD_B_PRED(stored_status) ==> read_flag == TRUE\n",
                "", True, 0, {})

    def misra(inp):
        checks["misra"] += 1
        passed = checks["misra"] > 1
        return {"success": passed, "score": float(passed), "summary": "MISRA ok" if passed else "MISRA scope finding"}

    monkeypatch.setattr(critics_framac_wp, "run_command", wp_command)
    cfg.critics_instances = [
        SimpleNamespace(name="compile", run=lambda inp: {"success": True, "score": 1.0}),
        critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2),
        SimpleNamespace(name="cppcheck-misra", run=misra),
    ]
    runtime = SimpleNamespace(llms_available={cfg.llms_used[0]: SimpleNamespace(prompt=prompt)})

    passed = pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime)
    sample = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    result = json.loads((sample / "output.json").read_text())

    assert len(prompts) == checks["wp"] == checks["misra"] == 2
    assert passed is repair_succeeds
    assert prompts[0] == "PROMPT"
    assert "flag_init" in prompts[1]
    assert "GOOD_B_PRED(stored_status) ==> read_flag == TRUE" in prompts[1]
    assert "MISRA scope finding" in prompts[1]
    assert "property is unproved, not necessarily false" in prompts[1]
    assert "Do not weaken or change" in prompts[1]
    assert result["generation_attempt_count"] == 2
    assert result["generation_attempts"][0]["critics_outcome"] == "timed_out"
    assert result["generation_attempts"][0]["critics_results"][1]["repairable"] is True
    assert result["generation_stop_reason"] == (
        "all_critics_passed" if repair_succeeds else "max_generation_iterations_reached"
    )
    assert (sample / "attempt_000/output.json").is_file()
    assert (sample / "attempt_001/output.json").is_file()


@pytest.mark.unit
@pytest.mark.parametrize("compiler_symbol", ["cruise_speed", "unrelated_symbol"])
def test_wp_binding_error_allows_repair_when_compiler_confirms_same_symbol(tmp_path, monkeypatch, compiler_symbol):
    cfg = _make_cfg(tmp_path)
    cfg.max_generation_iterations = 2
    cfg.critics = ["compile", "test-execution", "framac-wp"]
    Path(cfg.critic_options["framac-wp"]["verification_header_template_path"]).write_text(
        '#include "shutdown_algorithm.c"\n', encoding="utf-8"
    )
    prompts = []
    responses = iter(("cruise_target_speed", "cruise_speed"))

    def prompt(text, **kwargs):
        prompts.append(text)
        name = next(responses)
        return SimpleNamespace(text=lambda: f"BEGIN_C\nstatic float {name};\nEND_C\nBEGIN_H\nvoid step(void);\nEND_H")

    def compile_candidate(inp):
        if len(prompts) == 2:
            return {"success": True, "score": 1.0}
        return {
            "success": False, "score": 0.0, "summary": "Compilation failed.",
            "findings": [{"severity": "error", "message": f"unit_tests.c:114:40: error: '{compiler_symbol}' undeclared"}],
        }

    def wp_command(*args, **kwargs):
        if len(prompts) == 2:
            return "[wp] Proved goals: 2 / 2\n", "", True, 0, {}
        return (
            "[kernel:annot-error] cruise_control_contracts.h:69: Failure:\n"
            "  unbound logic variable cruise_speed. Ignoring specification of function cruise_control_init\n"
            "[kernel] User Error: warning annot-error treated as fatal error.\n"
            "[kernel] Frama-C aborted: invalid user input.\n",
            "", True, 1, {},
        )

    monkeypatch.setattr(critics_framac_wp, "run_command", wp_command)
    cfg.critics_instances = [
        SimpleNamespace(name="compile", run=compile_candidate),
        SimpleNamespace(name="test-execution", run=lambda inp: {"success": True, "score": 1.0}),
        critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2),
    ]
    runtime = SimpleNamespace(llms_available={cfg.llms_used[0]: SimpleNamespace(prompt=prompt)})

    repair_expected = compiler_symbol == "cruise_speed"
    assert pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime) is repair_expected
    sample = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    final = json.loads((sample / "output.json").read_text())
    assert len(prompts) == final["generation_attempt_count"] == (2 if repair_expected else 1)
    first = json.loads((sample / "attempt_000/output.json").read_text())
    compile_result, tests, wp = first["critics_results"]
    assert compile_result["outcome"] == "failed_verification"
    assert tests["reason"] == "dependency_failed"
    assert wp["repairable"] is repair_expected
    if repair_expected:
        assert wp["outcome"] == "failed_verification"
        assert wp["findings"][0]["location"] == {"file": "cruise_control_contracts.h", "line": 69}
        assert "could not bind 'cruise_speed' referenced by ACSL" in prompts[1]
        assert final["generation_stop_reason"] == "all_critics_passed"
    else:
        assert wp["outcome"] == "tool_error"
        assert final["generation_stop_reason"] == "critic_infrastructure_failure"


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["process_timeout", "proof_process_timeout", "tool_error"])
def test_wp_failure_can_continue_only_with_repairable_evidence(tmp_path, monkeypatch, failure):
    cfg = _make_cfg(tmp_path)
    cfg.max_generation_iterations = 2
    cfg.critic_options = {}
    cfg.critics = ["framac-wp", "cppcheck-misra"]
    prompts = []

    def prompt(text, **kwargs):
        prompts.append(text)
        return SimpleNamespace(text=lambda: "BEGIN_C\nvoid ShutdownAlgorithm_10ms(void) {}\nEND_C\nBEGIN_H\nvoid ShutdownAlgorithm_10ms(void);\nEND_H")

    def wp_command(*args, **kwargs):
        if failure == "proof_process_timeout":
            return "[wp] 120 goals scheduled\n", "Timeout", False, None, {}
        if failure == "process_timeout":
            return "partial output", "Timeout", False, None, {}
        return "fatal error: tool crashed", "", True, 1, {}

    monkeypatch.setattr(critics_framac_wp, "run_command", wp_command)
    cfg.critics_instances = [
        critics_framac_wp.FramaCWPCritic(solvers=["Alt-Ergo"], wp_timeout=2),
        SimpleNamespace(name="cppcheck-misra", run=lambda inp: {"success": False, "score": 0.0}),
    ]
    runtime = SimpleNamespace(llms_available={cfg.llms_used[0]: SimpleNamespace(prompt=prompt)})

    assert pipeline_executor.execute_pipeline_prepared(cfg, runtime=runtime) is False
    sample = Path(cfg.output_folder) / cfg.llms_used[0] / "sample_000"
    result = json.loads((sample / "output.json").read_text())
    if failure == "proof_process_timeout":
        assert len(prompts) == result["generation_attempt_count"] == 2
        assert result["generation_stop_reason"] == "max_generation_iterations_reached"
        assert result["critics_blocking"] == []
        assert "Frama-C/WP timed out during proof checking" in prompts[1]
        assert (sample / "attempt_001").is_dir()
    else:
        assert len(prompts) == result["generation_attempt_count"] == 1
        assert result["generation_stop_reason"] == "critic_infrastructure_failure"
        assert result["critics_blocking"] == ["framac-wp"]
        assert not (sample / "attempt_001").exists()


@pytest.mark.unit
def test_build_repair_prompt_includes_failed_attempt_and_failed_critics():
    prompt = pipeline_executor._build_repair_prompt(
        original_prompt="ORIGINAL TASK\n",
        attempt_entry={
            "code": "int bad(void) { return missing; }\n",
            "generated_header": "int bad(void);\n",
            "critics_success": False,
            "critics_score": 0.0,
            "verify_success": False,
            "verify_message": "At least one critic failed.",
            "critics_results": [
                {"tool": "compile", "success": False, "score": 0.0, "summary": "missing undeclared"},
                {"tool": "cppcheck-misra", "success": True, "score": 1.0, "summary": "ok"},
            ],
        },
    )

    assert prompt.startswith("===== Original Task =====")
    assert "ORIGINAL TASK" in prompt
    assert "int bad(void) { return missing; }" in prompt
    assert "int bad(void);" in prompt
    assert "Verification summary:" in prompt
    assert "- Critics passed: False" in prompt
    assert "- Verification message: At least one critic failed." in prompt
    assert "Failed critic diagnostics:" in prompt
    assert "1. compile" in prompt
    assert "Summary: missing undeclared" in prompt
    assert "cppcheck-misra" not in prompt


def test_repair_prompt_only_contains_code_verification_diagnostics():
    prompt = pipeline_executor._build_repair_prompt(original_prompt="Implement step", attempt_entry={
        "critics_results": [
            {"tool": "compile", "outcome": "failed_verification", "success": False, "summary": "undefined identifier"},
            {"tool": "wp", "outcome": "tool_error", "success": False, "summary": "repair the installation"},
            {"tool": "mem", "outcome": "timed_out", "success": False, "summary": "increase process timeout"},
        ],
    })
    assert "undefined identifier" in prompt
    assert "repair the installation" not in prompt
    assert "increase process timeout" not in prompt


def test_repair_prompt_can_bound_verbose_diagnostics_without_changing_saved_evidence():
    raw_output = "FIRST GOAL\n" + ("→ verbose proof\n" * 10000) + "LAST GOAL"
    attempt = {
        "code": "int step(void) { return 0; }",
        "generated_header": "int step(void);",
        "critics_results": [
            {"tool": "framac-wp", "outcome": "failed_verification", "summary": "Proof failed.", "raw_output": raw_output},
            {"tool": "compile", "outcome": "failed_verification", "summary": "Unresolved identifier."},
        ],
    }
    prompt = pipeline_executor._build_repair_prompt(
        original_prompt="Implement step.", attempt_entry=attempt, max_diagnostic_field_bytes=2048,
    )

    assert len(prompt.encode("utf-8")) < 4096
    for text in ("Implement step.", attempt["code"], attempt["generated_header"], "Proof failed.",
                 "FIRST GOAL", "LAST GOAL", "diagnostic shortened", "Unresolved identifier."):
        assert text in prompt
    assert attempt["critics_results"][0]["raw_output"] == raw_output


@pytest.mark.unit
def test_format_diagnostic_payload_for_llm_handles_nested_details():
    formatted = pipeline_executor._format_diagnostic_payload_for_llm(
        {
            "critics_success": False,
            "critics_score": 0.25,
            "verify_success": False,
            "verify_message": "Verification failed.",
            "critics_results": [
                {
                    "tool": "framac-wp",
                    "summary": "proof obligations failed",
                    "findings": [
                        {"location": "foo.c:12", "message": "postcondition may fail"},
                    ],
                    "metrics": {"elapsed_time_s": 1.5},
                    "raw_output": "goal typed_postcond is unknown",
                }
            ],
        }
    )

    assert "```json" not in formatted
    assert "Verification summary:" in formatted
    assert "1. framac-wp" in formatted
    assert "Findings:" in formatted
    assert "- location: foo.c:12" in formatted
    assert "- elapsed_time_s: 1.5" in formatted
    assert "Raw Output: goal typed_postcond is unknown" in formatted
