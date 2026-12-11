import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

from spec2code.cli import experiment
from spec2code.core import experiment_batch as batch
from spec2code.core import experiment_models
from spec2code.core.experiment_status import export_workbook, progress, publish
from tests.support.factories import build_config_dict, write_config, write_shutdown_case_study


@pytest.fixture
def cases(tmp_path):
    paths = write_shutdown_case_study(tmp_path)
    (paths["headers_dir"] / "cruise_control_contracts.h").write_text("/* fixture contracts */", encoding="utf-8")
    harness = tmp_path / "harness.c"
    harness.write_text("int main(void) { return 0; }", encoding="utf-8")
    case_dir = tmp_path / "case-configs"
    case_dir.mkdir()
    cfg = build_config_dict(paths)
    cfg.update(critics=list(batch.CRITICS), critic_options={"compile": {"test_harness_path": str(harness)}})
    for case in batch.CASES:
        write_config(case_dir / f"{case}.json", [cfg])
    return case_dir, harness


def _prepare(root, cases, mode):
    batch.prepare(
        root, cases, batch.REPO_ROOT / "config/experiment_providers.yaml",
        mode=mode, revision="fixture-revision",
    )
    return json.loads((root / "state.json").read_text(encoding="utf-8"))


def test_offline_matrix_and_workbook(tmp_path, cases):
    root = tmp_path / "cohort"
    state = _prepare(root, cases[0], "cohort")
    overview, pairs, rows = progress(state)
    assert overview["queued"] == len(rows) == 240
    assert overview["elapsed_s"] == 0
    assert len(pairs) == 24 and {pair["scheduled"] for pair in pairs} == {10}
    assert {row["case"] for row in rows} == set(batch.CASES)
    config, = json.loads((root / rows[0]["config"]).read_text(encoding="utf-8"))
    assert config["max_generation_iterations"] == 4
    assert config["n_programs_generated"] == 1
    assert config["temperature"] == 0.7
    assert config["critic_options"]["framac-wp"]["wp_timeout"] == 10
    assert config["critic_options"]["framac-wp"]["cache"] == "none"
    for kind in ("control-flow", "data-flow"):
        options = config["critic_options"][f"vernfr-{kind}"]
        assert options == {
            "script_path": str(batch.BUNDLED_VERNFR_SCRIPTS[kind]),
            "interface_path": config["interface_path"], "timeout": 180,
        }
    assert "240 trajectories" in (root / "status.html").read_text(encoding="utf-8")
    workbook = load_workbook(export_workbook(root))
    assert workbook.sheetnames == ["Overview", "Model x case", "Trajectories"]
    assert workbook["Trajectories"].max_row == 241
    assert workbook["Trajectories"]["M2"].hyperlink
    workbook.close()
    with pytest.raises(FileExistsError):
        _prepare(root, cases[0], "cohort")


def test_bedrock_queue_freezes_one_model_and_summarizes_each_configuration(tmp_path, cases):
    root = tmp_path / "queue"
    state = _prepare(root, cases[0], "queue")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["cases"] == list(batch.CASES)
    assert manifest["models"] == {"gpt-oss": batch.BEDROCK_GPT_OSS}
    assert manifest["samples_per_pair"] == 10 and manifest["max_attempts"] == 6
    bedrock = root / "frozen/bedrock.json"
    assert json.loads(bedrock.read_text(encoding="utf-8"))["region"] == "eu-west-1"
    assert str(bedrock) in manifest["sha256"]
    rows = state["trajectories"]
    assert len(rows) == 40
    assert {row["status"] for row in rows} == {"queued"}
    for row in rows:
        config, = json.loads((root / row["config"]).read_text(encoding="utf-8"))
        assert config["llms_used"] == [batch.BEDROCK_GPT_OSS]
        assert config["n_programs_generated"] == 1 and config["max_generation_iterations"] == 6
        assert batch._llm_output_dir_name(batch.BEDROCK_GPT_OSS) in row["evidence"]

    snapshot = (root / "status.html").read_text(encoding="utf-8")
    assert "Upcoming configurations" in snapshot and "at most 240 model requests" in snapshot
    for row in rows[:10]:
        row.update(status="exhausted", attempts=6)
    rows[0].update(status="accepted", attempts=1, initial_accepted=True, accepted_at=0)
    rows[1].update(status="interrupted", attempts=2)
    rows[10].update(status="running", attempts=1, phase="compile")
    publish(root, state)
    snapshot = (root / "status.html").read_text(encoding="utf-8")
    assert "Running configurations" in snapshot and "Finished configurations" in snapshot
    assert "<td>cruise-control</td><td>gpt-oss</td><td>10</td><td>10</td><td>0</td><td>1</td>" in snapshot
    assert "is not automatically sent again" in snapshot


def test_drift_blocks_execution(tmp_path, cases):
    root = tmp_path / "pilot"
    _prepare(root, cases[0], "pilot")
    batch.verify_frozen(root)
    cases[1].write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="harness.c"):
        batch.verify_frozen(root)


def test_trajectory_links_to_its_saved_spec2code_report(tmp_path, cases):
    root = tmp_path / "pilot"
    state = _prepare(root, cases[0], "pilot")
    completed, blocked, queued, *_ = state["trajectories"]
    completed["status"] = "exhausted"
    blocked["status"] = "blocked"
    report_path = Path(completed["output"]) / "reports/last-run.html"
    (root / report_path).parent.mkdir(parents=True)
    (root / report_path).write_text("<html>Spec2Code Results</html>", encoding="utf-8")
    publish(root, state)

    dashboard = (root / "status.html").read_text(encoding="utf-8")
    assert f'href="{report_path.as_posix()}">Open Spec2Code report</a>' in dashboard
    for row in (blocked, queued):
        assert f'{row["output"]}/reports/last-run.html' not in dashboard
    workbook = load_workbook(export_workbook(root))
    sheet = workbook["Trajectories"]
    report_column = [cell.value for cell in sheet[1]].index("report") + 1
    cell = sheet.cell(2, report_column)
    assert cell.value == "Open Spec2Code report"
    assert cell.hyperlink.target == "../" + report_path.as_posix()
    assert sheet.cell(3, report_column).hyperlink is None
    workbook.close()


def test_pilot_iterations_show_changes_between_recorded_attempts(tmp_path, cases):
    root = tmp_path / "pilot"
    state = _prepare(root, cases[0], "pilot")
    item = state["trajectories"][0]
    item.update(status="exhausted", attempts=1)
    sample_dir = (root / item["evidence"]).parent
    for index, (outcome, value) in enumerate((("failed_verification", 0), ("passed", 1))):
        record = sample_dir / f"attempt_{index:03d}/output.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({
            "code": f"int f(void) {{ return {value} < 1; }}\n",
            "generated_header": "int f(void);",
            "critics_outcome": outcome,
            "critics_results": [{"tool": "cppcheck-misra", "outcome": outcome}],
            "total_elapsed_time_attempt": 2 + index,
        }), encoding="utf-8")
        if index == 0:
            publish(root, state)
            initial = (root / "status.html").read_text(encoding="utf-8")
            assert "Initial (0)" in initial and "No repair attempts recorded" in initial
    item.update(status="accepted", attempts=2)
    publish(root, state)
    dashboard = (root / "status.html").read_text(encoding="utf-8")
    assert "Pilot iterations" in dashboard
    assert "cppcheck-misra: failed verification → passed" in dashboard
    assert 'attempt_001/output.json">Attempt JSON</a>' in dashboard
    assert "Repair 1: C/header diff" in dashboard
    assert "-int f(void) { return 0 &lt; 1; }" in dashboard
    assert "+int f(void) { return 1 &lt; 1; }" in dashboard
    assert "No repair attempts recorded" not in dashboard


@pytest.mark.skipif(os.name != "posix", reason="VDI worker uses POSIX locking")
def test_resume_never_reissues_an_interrupted_model_request(tmp_path, cases, monkeypatch):
    root = tmp_path / "pilot"
    prepared = _prepare(root, cases[0], "pilot")
    assert len(prepared["trajectories"]) == 6
    first, = json.loads((root / prepared["trajectories"][0]["config"]).read_text(encoding="utf-8"))
    assert first["max_generation_iterations"] == 1
    calls = []

    def fake_run(root: Path, item, state, lock_fd):
        calls.append(item["model"])
        assert batch._apply_log(item, "[14:00:00]   [program 1/1] attempt 1/1 | prompt -> astra")
        if len(calls) == 1:
            raise KeyboardInterrupt
        assert batch._apply_log(item, "[critics] 2/6 start: test-execution")
        evidence = root / item["evidence"]
        evidence.parent.mkdir(parents=True)
        evidence.write_text(json.dumps({
            "critics_success": True, "generation_stop_reason": "all_critics_passed",
            "generation_attempts": [{
                "critics_success": True, "llm_invocation_elapsed_s": 2.0,
                "critics_results": [{"elapsed_time_s": 0.5}],
            }],
        }), encoding="utf-8")
        assert batch._final_result(root, item)

    monkeypatch.setattr(batch, "_run_trajectory", fake_run)
    with pytest.raises(KeyboardInterrupt):
        batch.run(root, audit={}, model="astra")
    batch.run(root, audit={}, model="astra")
    batch.run(root, audit={}, model="fable")
    partial = json.loads((root / "state.json").read_text(encoding="utf-8"))
    assert calls == ["astra", "fable"]
    assert [session["model"] for session in partial["sessions"]] == ["astra", "fable"]
    assert "finished_at" not in partial
    assert progress(partial)[0]["queued"] == 4
    batch.run(root, audit={})
    batch.run(root, audit={})
    overview, pairs, rows = progress(json.loads((root / "state.json").read_text(encoding="utf-8")))
    assert calls == list(batch.MODELS)
    assert overview["interrupted"] == 1 and overview["accepted"] == 5
    assert overview["finished"] == overview["initial_requests_started"] == 6
    assert rows[0]["status"] == "interrupted"
    assert pairs[1]["model_s_recorded"] == 2.0


@pytest.mark.skipif(os.name != "posix", reason="VDI worker uses POSIX locking")
def test_bedrock_queue_pauses_after_expired_sso(tmp_path, cases, monkeypatch):
    root = tmp_path / "queue"
    _prepare(root, cases[0], "queue")
    process = subprocess.Popen

    def fake_pipeline(cmd, **kwargs):
        traceback_tail = (
            "botocore.exceptions.TokenRetrievalError: "
            "Error when retrieving token from sso: Token has expired and refresh failed"
        )
        script = f"import sys; print({traceback_tail!r}, file=sys.stderr); sys.exit(1)"
        return process([sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr(batch.subprocess, "Popen", fake_pipeline)
    with pytest.raises(RuntimeError, match="AWS SSO expired"):
        batch.run(root, audit={})
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    first, *remaining = state["trajectories"]
    assert first["status"] == "blocked" and first["stop_reason"] == "aws_sso_expired"
    assert all(item["status"] == "queued" for item in remaining)
    assert "ended" in state["sessions"][0]
    assert "finished_at" not in state


@pytest.mark.skipif(os.name != "posix", reason="VDI worker uses POSIX locking")
@pytest.mark.parametrize("mode", ["pilot", "queue"])
def test_worker_streams_subprocess_evidence_to_the_status_files(tmp_path, cases, monkeypatch, mode):
    root = tmp_path / mode
    state = _prepare(root, cases[0], mode)
    item = state["trajectories"][0]
    item.update(status="running", started=state["updated"])
    process = subprocess.Popen

    def fake_pipeline(cmd, **kwargs):
        assert cmd[1:4] == ["-m", "spec2code.cli.run_pipeline", "--no-open-report"]
        assert kwargs["env"]["SPEC2CODE_LLM_CONFIG"] == str(root / "frozen/providers.yaml")
        if mode == "queue":
            assert kwargs["env"]["AWS_REGION"] == "eu-west-1"
            assert kwargs["env"]["AWS_MAX_ATTEMPTS"] == "1"
        script = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "print('[12:00:00] [program 1/1] attempt 1/1 | prompt -> astra')\n"
            "print('[critics] 1/6 start: compile')\n"
            "path = Path(sys.argv[1])\n"
            "path.parent.mkdir(parents=True)\n"
            "path.write_text(json.dumps({'generation_attempts': [{'critics_success': False}],"
            "'generation_stop_reason': 'max_generation_iterations_reached'}))\n"
        )
        return process([sys.executable, "-c", script, str(root / item["evidence"])], **kwargs)

    monkeypatch.setattr(batch.subprocess, "Popen", fake_pipeline)
    with (root / ".worker.lock").open("a") as lock:
        batch._run_trajectory(root, item, state, lock.fileno())
    assert item["status"] == "exhausted"
    assert item["initial_accepted"] is False
    assert "start: compile" in (root / item["log"]).read_text(encoding="utf-8")
    assert "compile" in (root / "progress.csv").read_text(encoding="utf-8")


def test_catalog_readiness_reports_missing_tools_and_model_ids(monkeypatch):
    registry = (batch.REPO_ROOT / "config/experiment_providers.yaml").read_text(encoding="utf-8")
    def which(program):
        return None if program in {"yices", "cppcheck"} else program

    def tool(args, **kwargs):
        output = "Z3 CVC5 Alt-Ergo" if "list-provers" in args else "test version"
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    calls = []

    def catalog(provider):
        calls.append(provider["api_key_env"])
        if provider["api_key_env"] == "ANTHROPIC_API_KEY":
            raise RuntimeError("Missing environment variable ANTHROPIC_API_KEY.")
        return {"gpt-6.2-astra", "gemini-4-carbon", batch.MODELS["qwen"], batch.MODELS["llama"]}

    monkeypatch.setattr(experiment_models.shutil, "which", which)
    monkeypatch.setattr(experiment_models.subprocess, "run", tool)
    monkeypatch.setattr(experiment_models, "_catalog", catalog)
    versions, errors = experiment_models.check_readiness(registry, batch.MODELS, batch.SOLVERS)
    assert versions["gcc"] == "test version"
    assert calls.count("VLLM_API_KEY") == 1
    assert any("Why3 does not list yices" in error for error in errors)
    assert any("VerNFR plug-in" in error for error in errors)
    assert any("ANTHROPIC_API_KEY" in error for error in errors)
    assert any("openai/gpt-oss-120b" in error for error in errors)
    calls.clear()
    _, errors = experiment_models.check_readiness(registry, batch.MODELS, batch.SOLVERS, model="astra")
    assert calls == ["OPENAI_API_KEY"]
    assert not any("ANTHROPIC_API_KEY" in error or "openai/gpt-oss-120b" in error for error in errors)


def test_registry_rejects_replaced_checkpoint():
    registry = (batch.REPO_ROOT / "config/experiment_providers.yaml").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="qwen: unexpected model"):
        experiment_models.validate_registry(registry.replace(batch.MODELS["qwen"], "substitute"), batch.MODELS)


def test_cohort_cli_accepts_readiness_for_only_the_selected_model(tmp_path, monkeypatch):
    root = tmp_path / "cohort"
    (root / "frozen").mkdir(parents=True)
    (root / "frozen/providers.yaml").write_text("fixture", encoding="utf-8")
    (root / "manifest.json").write_text('{"mode": "cohort"}', encoding="utf-8")
    readiness = tmp_path / "readiness.json"
    readiness.write_text(json.dumps({
        "pilot_run": "astra-pilot", "reference_evidence": "reference logs",
        "context_evidence": "astra context review", "deployment_revisions": {"astra": "astra revision"},
    }), encoding="utf-8")
    calls = []

    def check(text, models, solvers, *, model):
        assert model == "astra"
        return {"frama-c": "33"}, []

    def run(root, *, audit, model):
        calls.append((root, audit, model))

    monkeypatch.setattr(experiment, "verify_frozen", lambda root: None)
    monkeypatch.setattr(experiment, "check_readiness", check)
    monkeypatch.setattr(experiment, "run", run)
    assert experiment.main(["run", str(root), "--model", "astra", "--approve-inference", "--readiness", str(readiness)]) == 0
    assert calls == [(root, {
        "tool-versions.json": {"frama-c": "33"},
        "reference-evidence.json": {"reference_evidence": "reference logs"},
        "readiness-astra.json": {
            "pilot_run": "astra-pilot", "context_evidence": "astra context review",
            "deployment_revision": "astra revision",
        },
    }, "astra")]
