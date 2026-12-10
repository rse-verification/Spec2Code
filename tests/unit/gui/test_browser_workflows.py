"""Opt-in Chromium workflow: SPEC2CODE_BROWSER_TESTS=1 pytest -m e2e."""
import json
import os
import threading
from pathlib import Path

import pytest

from spec2code.gui import report, run_server


@pytest.mark.e2e
@pytest.mark.skipif(os.getenv("SPEC2CODE_BROWSER_TESTS") != "1", reason="Opt-in Playwright browser test")
def test_offline_results_browse_models_samples_and_attempts(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("SPEC2CODE_OUTPUT_ROOT", str(tmp_path))
    samples = []
    for model in ("astra", "gpt-oss"):
        for index in range(10):
            path = tmp_path / model / f"sample_{index:03d}" / "output.json"
            path.parent.mkdir(parents=True)
            data = {
                "sample_index": index, "code": f"{model} sample {index + 1} final",
                "generation_attempts": [{"generation_iteration": i} for i in range(10)],
            }
            path.write_text(json.dumps(data), encoding="utf-8")
            history = {str(i): {"code": f"{model} sample {index + 1} iteration {i}"} for i in range(9)}
            samples.append({"model": model, "path": str(path), "result": data, "history": history})
    report.render_last_run_report(latest_output_json=path, samples=samples)

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel=os.getenv("SPEC2CODE_BROWSER_CHANNEL") or None)
        page = browser.new_page()
        page.goto((tmp_path / "reports/last-run.html").as_uri())
        playwright.expect(page.locator("#resultModelSelect option")).to_have_count(2)
        playwright.expect(page.locator("#resultSampleSelect option")).to_have_count(10)
        playwright.expect(page.locator("#attemptSelect option")).to_have_count(10)
        page.locator("#resultModelSelect").select_option("astra")
        page.locator("#resultSampleSelect").select_option("0")
        page.locator('[data-attempt="0"]').click()
        page.locator("#attemptSelect").select_option("8")
        page.locator("#tabCode").click()
        playwright.expect(page.locator("#sourceViewer")).to_contain_text("astra sample 1 iteration 8")
        page.locator("#resultModelSelect").select_option("gpt-oss")
        playwright.expect(page.locator("#sourceViewer")).to_contain_text("gpt-oss sample 1 final")
        browser.close()


@pytest.mark.e2e
@pytest.mark.skipif(os.getenv("SPEC2CODE_BROWSER_TESTS") != "1", reason="Opt-in Playwright browser test")
def test_unified_config_roundtrip_and_focused_results(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    env = {"SPEC2CODE_WORKSPACE_ROOT": str(tmp_path / "workspace"), "SPEC2CODE_OUTPUT_ROOT": str(tmp_path / "output")}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(run_server, "_effective_runtime_env", lambda extra=None: dict(run_server.SETTINGS_STORE.env_snapshot({**env, **(extra or {})})))
    monkeypatch.setattr(run_server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(run_server, "REPORTS_DIR", tmp_path / "output/reports")
    monkeypatch.setattr(run_server, "GUI_TMP_DIR", tmp_path / "output/gui_tmp")
    monkeypatch.setattr(run_server, "_discover_provider_models", lambda env: (["openai/gpt-test", "openai/text-embedding-3-small", "vllm/org/code"] + (["openrouter/anthropic/claude-test"] if env.get("OPENROUTER_API_KEY") else []), []))
    monkeypatch.setattr(run_server, "_credential_ready_models", lambda env: ([], {}))
    monkeypatch.setattr(run_server, "_list_bedrock_models", lambda env, **kwargs: ([], None))
    monkeypatch.setattr(run_server, "_detect_why3_solvers", lambda: [])
    project_dir = tmp_path / "controller"
    (project_dir / "headers/nested").mkdir(parents=True)
    (project_dir / "my requirements.md").write_text("Control temperature")
    (project_dir / "controller.is").write_text("module controller")
    (project_dir / "headers/types.h").write_text("typedef int value_t;")
    (project_dir / "headers/nested/constants.h").write_text("#define LIMIT 5")
    # Project-local outputs must be visible on Results, not only shared output/.
    sample = tmp_path / "workspace/projects/controller/output/model/sample_000/output.json"
    source_path = str(sample.parent / "controller.c")
    data = {"critics_success": False, "critics_results": [
        {"tool": "compile", "success": True, "score": 1, "elapsed_time_s": 0.05, "findings": []},
        {"tool": "framac-wp", "success": False, "score": 0.75, "elapsed_time_s": 0.15, "metrics": {"total_goals": 4, "proved_goals": 3}, "findings": [{"severity": "error", "message": "Postcondition failed", "rule": "fixture-rule", "location": {"file": source_path, "line": 2}}]},
    ], "generation_attempts": [{"critics_results": [{"success": False}], "total_elapsed_time_attempt": 1}],
        "generated_file_path": source_path, "code": "int step(void) {\n return 1;\n}", "generated_header": "int step(void);",
        "filled_prompt": "Fixture prompt for this attempt", "raw_output": "Fixture raw model response"}
    submitted = []

    def start_job(*, config_path, runtime_env):
        cfg = json.loads(config_path.read_text())[0]
        submitted.append(cfg)
        data["configuration"] = cfg
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_text(json.dumps(data))
        report.render_last_run_report(latest_output_json=sample)
        return "browser-test"

    monkeypatch.setattr(run_server, "_start_pipeline_job", start_job)
    monkeypatch.setattr(run_server, "_run_job_status", lambda run_id: {"ok": True, "done": True, "returncode": 0})
    server = run_server.ThreadingHTTPServer(("127.0.0.1", 0), run_server._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel=os.getenv("SPEC2CODE_BROWSER_CHANNEL") or None)
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{base}/settings#provider-openrouter")
            playwright.expect(page.locator("#openrouterApiKey")).to_be_visible()
            page.locator("#openrouterApiKey").fill("browser-fixture-router-key")
            page.locator("#openrouterApiKey").dispatch_event("change")
            playwright.expect(page.locator("#openrouterApiKeyStatus")).to_have_text("Configured")
            assert "browser-fixture-router-key" not in page.request.get(f"{base}/api/settings").text()
            page.goto(f"{base}/runner")
            playwright.expect(page.locator("#configPrograms")).to_have_value("1")
            assert page.locator(".mode-toggle").count() == 0
            page.locator("#addModelBtn").click()
            playwright.expect(page.locator("#modelsSelect legend")).to_have_count(6)
            page.locator('#modelsSelect input[value="openai/gpt-test"]').check()
            assert page.locator('#modelsSelect input[value="openai/text-embedding-3-small"]').is_disabled()
            page.locator("#modelProviderFilter").select_option("openrouter")
            page.locator('#modelsSelect input[value="openrouter/anthropic/claude-test"]').check()
            page.locator("#modelProviderFilter").select_option("")
            page.locator('#modelsSelect input[value="vllm/org/code"]').check()
            page.locator("#refreshModelsBtn").click()
            playwright.expect(page.locator(".model-chip")).to_have_count(3)
            page.locator("#projectFolderInput").set_input_files(project_dir)
            playwright.expect(page.locator("#projectImportReview")).to_be_visible()
            assert page.locator("#importSpec").input_value() == "my requirements.md"
            page.locator("#confirmProjectImport").click()
            playwright.expect(page.locator("#status")).to_contain_text("Imported project")
            assert page.locator("#configRequirements").input_value().endswith("my requirements.md")
            critic = page.locator('#criticsCatalog [data-critic="cppcheck-misra"]')
            if not critic.is_visible():
                page.locator("#criticsCatalog .add-critic-button").click()
                page.get_by_label("Choose critic to add", exact=True).select_option("cppcheck-misra")
            playwright.expect(critic.locator('[data-opt-key="misra_rules_path"]')).to_be_visible()
            playwright.expect(critic.locator('[data-opt-key="cppcheck_jobs"]')).to_be_hidden()
            critic.locator(".critic-advanced summary").click()
            critic.locator('[data-opt-key="cppcheck_jobs"]').fill("2")
            critic.locator(".critic-advanced summary").click()
            page.locator("#configTemperature").fill("0")
            page.locator("#configRepairs").fill("2")
            page.locator("#generationPreset").select_option("modular-verified")
            playwright.expect(page.locator("#generationCustom")).to_be_hidden()
            page.locator("#generationPreset").select_option("custom")
            page.locator("#generationFunctions").select_option("static-helpers")
            page.locator("#generationAssertions").select_option("runtime")
            page.locator('[data-generation-key="include_headers"]').uncheck()
            page.locator("#saveAsConfigBtn").click()
            page.locator("#savedConfigName").fill("browser-config")
            page.locator("#confirmSaveConfig").click()
            playwright.expect(page.locator("#status")).to_contain_text("Saved")
            with page.expect_download() as event:
                page.locator("#downloadConfigBtn").click()
            downloaded = json.loads(Path(event.value.path()).read_text())
            assert downloaded[0]["temperature"] == 0
            assert downloaded[0]["max_generation_iterations"] == 3
            assert downloaded[0]["generation_policy"] == {
                "preset": "custom", "functions": "static-helpers", "loops": "forbid",
                "annotations": "none", "assertions": "runtime",
                "include_headers": False, "include_verification_header": False,
            }
            assert downloaded[0]["critic_options"]["cppcheck-misra"]["cppcheck_jobs"] == 2
            assert "browser-fixture-router-key" not in json.dumps(downloaded)
            # Reopen the workspace file; no changes or values should be lost.
            page.locator("#newConfigBtn").click()
            # Load opens the OS picker directly, not the server library panel.
            upload = json.loads(json.dumps(downloaded))
            upload[0]["natural_spec_path"] = "my requirements.md"
            original_directory = Path(downloaded[0]["natural_spec_path"]).parent
            (original_directory / "auto-config.json").write_text(json.dumps(upload))
            with page.expect_file_chooser() as picker:
                page.locator("#loadConfigBtn").click()
            picker.value.set_files({"name": "auto-config.json", "mimeType": "application/json", "buffer": json.dumps(upload).encode()})
            playwright.expect(page.locator("#status")).to_contain_text("detected automatically")
            assert not page.locator("#configBaseDialog").is_visible()
            assert page.locator("#configRequirements").input_value() == downloaded[0]["natural_spec_path"]
            with page.expect_file_chooser() as picker:
                page.locator("#loadConfigBtn").click()
            assert not page.locator("#configLibrary").is_visible()
            picker.value.set_files({"name": "local-config.json", "mimeType": "application/json", "buffer": json.dumps(upload).encode()})
            playwright.expect(page.locator("#configBaseDialog")).to_be_visible()
            page.locator("#configBaseDir").fill(str(Path(downloaded[0]["natural_spec_path"]).parent))
            page.locator("#confirmUploadedConfigBtn").click()
            playwright.expect(page.locator("#configBaseDialog")).not_to_be_visible()
            playwright.expect(page.locator("#configTemperature")).to_have_value("0")
            assert page.locator("#configRequirements").input_value() == downloaded[0]["natural_spec_path"]
            page.locator("#savedConfigsBtn").click()
            page.locator("#savedConfigSelect").select_option(label="browser-config · saved")
            page.locator("#loadSavedConfigBtn").click()
            playwright.expect(page.locator("#configTemperature")).to_have_value("0")
            playwright.expect(page.locator("#configRepairs")).to_have_value("2")
            playwright.expect(page.locator("#generationPreset")).to_have_value("custom")
            playwright.expect(page.locator("#generationAssertions")).to_have_value("runtime")
            playwright.expect(page.locator('[data-generation-key="include_headers"]')).not_to_be_checked()
            playwright.expect(page.locator(".model-chip")).to_have_count(3)
            for id in ("configPrograms", "configTemperature", "configRepairs"):
                assert page.locator(f"#{id}").bounding_box()["x"] == page.locator("#configPrograms").bounding_box()["x"]
            page.screenshot(path=str(tmp_path / "runner.png"), full_page=True)
            page.locator("#runBtn").click()
            playwright.expect(page.locator("#status")).to_contain_text("Run completed")
            assert submitted[0]["temperature"] == 0
            assert submitted[0]["critic_options"]["cppcheck-misra"]["cppcheck_jobs"] == 2
            assert submitted[0]["llms_used"] == downloaded[0]["llms_used"]
            assert "nested/constants.h" in submitted[0]["headers_manifest"]

            page.goto(f"{base}/results")
            playwright.expect(page.locator("#runTitle")).to_contain_text("Not verified")
            playwright.expect(page.locator('[data-result-tab]')).to_have_count(6)
            playwright.expect(page.locator(".results-toolbar #refreshResultsBtn")).to_have_count(1)
            playwright.expect(page.locator("#attemptSelect option")).to_have_count(1)
            playwright.expect(page.locator(".source-tabs")).to_have_count(0)
            assert page.locator('#iterationAnalytics svg[data-chart-type="line"]').count() == 1
            page.locator('[data-attempt="0"]').click()
            assert not page.locator("#panelCritics").is_visible()
            page.locator('#criticOverview tr[data-index="1"]').click()
            playwright.expect(page.locator("#panelCritics")).to_be_visible()
            playwright.expect(page.locator("#criticDetail")).to_contain_text("framac-wp")
            playwright.expect(page.locator("#criticDetail .critic-evidence-card")).to_have_count(2)
            playwright.expect(page.locator("#criticDetail .compact-proof strong")).to_have_text("3 / 4")
            assert "Resource usage" not in page.locator("#panelCritics").inner_text()
            page.locator('#findingsTable [data-finding]').click()
            playwright.expect(page.locator("#panelCode")).to_be_visible()
            assert "return 1" in page.locator("#sourceViewer").inner_text()
            page.locator('#sourceViewer [data-line="2"]').hover()
            playwright.expect(page.locator("#sourceDiagnosticTooltip")).to_contain_text("framac-wp")
            page.locator("#runOverviewBtn").click()
            playwright.expect(page.locator("#runOverviewPanel")).to_be_visible()
            playwright.expect(page.locator(".attempt-step")).to_have_count(1)
            page.locator('[data-attempt="0"]').click()
            page.locator("#tabExecution").click()
            assert "framac-wp: 3 / 4 proved" in page.locator("#evidenceSummary").inner_text()
            assert "Repair progress" not in page.locator("#executionAnalytics").inner_text()
            assert page.locator('#executionAnalytics svg[data-chart-type="pie"]').count() == 1
            page.screenshot(path=str(tmp_path / "runtime-pie.png"), full_page=True)
            with page.expect_download() as event:
                page.locator("#executionAnalytics [data-chart]").click()
            assert event.value.suggested_filename == "critic-runtime.svg"
            assert 'data-chart-type="pie"' in Path(event.value.path()).read_text()
            page.locator("#tabPrompt").click()
            playwright.expect(page.locator("#panelPrompt")).to_be_visible()
            playwright.expect(page.locator("#promptViewer")).to_have_text("Fixture prompt for this attempt")
            assert not page.locator("#panelExecution").is_visible()
            page.locator("#tabResponse").click()
            playwright.expect(page.locator("#responseViewer")).to_have_text("Fixture raw model response")
            page.locator("#tabOverview").click()
            page.screenshot(path=str(tmp_path / "results.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            page.set_viewport_size({"width": 1400, "height": 1000})
            page.locator("#runAgainBtn").click()
            playwright.expect(page.locator("#configTemperature")).to_have_value("0")
            playwright.expect(page.locator("#configRepairs")).to_have_value("2")

            # Batch editing and unknown option values must survive the form.
            batch = [dict(submitted[0]), {**submitted[0], "name": "second-run", "temperature": 0.2, "llms_used": ["openai/unavailable-fixture"]}]
            batch[0]["future_option"] = {"nested": [1, 2, 3]}
            batch[0]["critic_options"]["cppcheck-misra"]["future_check"] = "keep-me"
            batch[0]["critics"].append("framac-wp")
            batch[0]["critic_options"]["framac-wp"] = {"solvers": ["Z3", "Alt-Ergo"], "wp_timeout": 10}
            page.locator("#rawConfigSection summary").click()
            page.locator("#configJson").fill(json.dumps(batch))
            page.locator("#applyJsonBtn").click()
            playwright.expect(page.locator("#status")).to_contain_text("JSON edits applied")
            page.locator("#runDefinition").select_option("1")
            playwright.expect(page.locator("#configTemperature")).to_have_value("0.2")
            playwright.expect(page.locator(".model-chip.unavailable")).to_have_count(1)
            page.locator("#runDefinition").select_option("0")
            page.locator("#saveAsConfigBtn").click()
            page.locator("#savedConfigName").fill("batch-config")
            page.locator("#confirmSaveConfig").click()
            playwright.expect(page.locator("#status")).to_contain_text("Saved")
            with page.expect_download() as event:
                page.locator("#downloadConfigBtn").click()
            saved_batch = json.loads(Path(event.value.path()).read_text())
            assert len(saved_batch) == 2
            assert saved_batch[0]["future_option"] == {"nested": [1, 2, 3]}
            assert saved_batch[0]["critic_options"]["cppcheck-misra"]["future_check"] == "keep-me"
            assert saved_batch[0]["critic_options"]["framac-wp"]["solvers"] == ["Z3", "Alt-Ergo"]
            assert saved_batch[0]["critics"] == batch[0]["critics"]
            page.locator("#runScope").select_option("all")
            page.locator("#runBtn").click()
            playwright.expect(page.locator("#status")).to_contain_text("Unavailable models")
            assert len(submitted) == 1

            page.goto((tmp_path / "output/reports/last-run.html").as_uri())
            playwright.expect(page.locator("#runOverviewPanel")).to_be_visible()
            page.locator('[data-attempt="0"]').click()
            playwright.expect(page.locator("#panelOverview")).to_be_visible()
            playwright.expect(page.locator('[data-result-tab]')).to_have_count(6)
            page.locator("#tabPrompt").click()
            playwright.expect(page.locator("#promptViewer")).to_have_text("Fixture prompt for this attempt")
            page.locator("#tabResponse").click()
            playwright.expect(page.locator("#responseViewer")).to_have_text("Fixture raw model response")
            assert page.locator("#runAgainBtn").is_disabled()
            page.locator("#tabCritics").click()
            page.locator("#findingCriticFilter").select_option("framac-wp")
            playwright.expect(page.locator("#criticDetail .compact-proof strong")).to_have_text("3 / 4")
            # Missing metrics/locations in older evidence must remain usable.
            infrastructure = {"critics_success": False, "critics_outcome": "tool_error", "generation_stop_reason": "critic_infrastructure_failure", "critics_results": [{"tool": "wp", "outcome": "tool_error", "success": False, "score": 0, "findings": [{"severity": "error", "message": "Process failed", "location": None}]}]}
            sample.write_text(json.dumps(infrastructure))
            page.goto(f"{base}/results")
            playwright.expect(page.locator("#runTitle")).to_contain_text("Tool error")
            page.locator('[data-attempt="0"]').click()
            page.locator("#tabCritics").click()
            page.locator("#findingCriticFilter").select_option("wp")
            assert page.locator("#criticAnalytics .analytics-figure").count() == 0
            page.locator("#tabCode").focus()
            page.keyboard.press("ArrowRight")
            playwright.expect(page.locator("#panelPrompt")).to_be_visible()
            page.keyboard.press("End")
            playwright.expect(page.locator("#panelExecution")).to_be_visible()
            page.goto(f"{base}/verify")
            page.locator(".picker-btn").first.click()
            playwright.expect(page.locator("#pickerUpload")).to_be_visible()
            page.keyboard.press("Escape")
            assert not errors
            page.wait_for_load_state("networkidle")
            page.context.close(); browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)
