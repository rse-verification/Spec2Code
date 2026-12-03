"""Standalone browser regression: python tests/unit/gui/results_navigation_check.py."""
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright, expect

GUI = Path(__file__).resolve().parents[3] / "src/spec2code/gui"


def main():
    def attempt(index, success):
        path = f"/workspace/model/sample_000/attempt_{index:03d}/sgmm.c"
        return {
            "generation_iteration": index,
            "configuration": {"case_study": "sgmm", "name": "test", "llms_used": ["openai/test"]},
            "generated_file_path": path,
            "generated_header_path": path[:-1] + "h",
            "code": f"int step(void) {{\n return {index};\n}}",
            "generated_header": "int step(void);",
            "filled_prompt": f"Prompt {index}",
            "raw_output": f"Response {index}",
            "critics_results": [{
                "tool": "compile", "success": success, "outcome": "passed" if success else "failed_verification",
                "findings": [] if success else [
                    {"severity": "error", "message": "Invalid result", "location": {"file": path, "line": 2}},
                    {"severity": "warning", "message": "Support warning", "location": {"file": "/support/types.h", "line": 1}},
                ],
            }],
        }

    original, final = attempt(0, False), attempt(1, True)
    original["critics_results"].extend([
        {"tool": "framac-wp", "success": False, "outcome": "timed_out",
         "metrics": {"proved_goals": 119, "total_goals": 121},
         "findings": [{"severity": "error", "message": "Not all goals proved."}],
         "raw_output": "[wp] [Timeout] typed_main_ensures_req1\n[wp] [Failed] (Doomed) typed_main_smoke_dead_code_s1 (Qed)\n"},
        {"tool": "cppcheck-misra", "success": False, "outcome": "failed_verification",
         "findings": [{"severity": "error", "rule": "misra-c2012-10.4",
                       "message": "Essential type mismatch (Required)",
                       "location": {"file": original["generated_file_path"], "line": 2}}]},
    ])
    result = {**final, "generation_attempts": [
        {k: a[k] for k in ("generation_iteration", "critics_results")} for a in (original, final)
    ]}
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"channel": os.environ["PLAYWRIGHT_CHANNEL"]} if os.getenv("PLAYWRIGHT_CHANNEL") else {}))
        page = browser.new_page(viewport={"width": 1800, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route(request):
            url = urlparse(request.request.url)
            if url.path == "/api/latest-result":
                request.fulfill(json={"ok": True, "data": result, "mtime": 2})
            elif url.path == "/api/latest-verify":
                request.fulfill(json={"ok": False})
            elif url.path == "/api/artifact":
                path = parse_qs(url.query)["path"][0]
                request.fulfill(json=original if "attempt_000" in path else final)
            else:
                filename = "results.html" if url.path == "/results" else url.path.lstrip("/")
                path = GUI / filename
                if path.is_file():
                    request.fulfill(path=str(path))
                else:
                    request.fulfill(status=404, body="")

        page.route("http://results.test/**", route)
        page.goto("http://results.test/results")
        expect(page.locator("#attemptSelect")).to_have_value("1")
        expect(page.locator('#iterationAnalytics svg[data-chart-type="line"]')).to_have_count(1)
        expect(page.locator('#iterationAnalytics svg[data-chart-type="heatmap"]')).to_have_count(1)
        for theme in ("dark", "light"):
            page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
            assert page.evaluate("""() => [...document.querySelectorAll('#iterationAnalytics svg')].every(
                svg => getComputedStyle(svg.querySelector('rect')).fill === getComputedStyle(svg).backgroundColor)""")
        expect(page.locator("#runIdentity")).to_have_text("sgmm")
        expect(page.locator("#runOverviewPanel")).to_be_visible()
        expect(page.locator("#runMetricCards")).to_contain_text("Total findings across iterations")
        expect(page.locator("#runMetricCards .metric-card").filter(has_text="Total findings across iterations").locator("strong")).to_have_text("4")
        expect(page.locator("#iterationAnalytics .analytics-figure > p")).to_have_count(0)
        expect(page.locator("#fullRunSummary")).to_have_text("")
        expect(page.locator("#iterationAnalytics")).not_to_contain_text("Attempt duration")
        expect(page.locator('[data-attempt="0"]')).to_contain_text("Initial attempt")
        expect(page.locator("#attemptComparison")).to_have_count(0)
        expect(page.locator('#iterationAnalytics svg[data-chart-type="stacked-bar"]')).to_have_count(1)
        expect(page.locator("#panelOverview")).to_be_hidden()
        expect(page.locator(".results-toolbar [data-result-tab]")).to_have_count(6)
        expect(page.locator(".source-tab")).to_have_count(0)
        page.locator('[data-attempt="0"]').click()
        expect(page.locator("#runOverviewPanel")).to_be_hidden()
        expect(page.locator("#attemptSelect")).to_have_value("0")
        page.locator("#tabPrompt").click()
        expect(page.locator("#promptViewer")).to_have_text("Prompt 0")
        page.locator("#tabCritics").click()
        expect(page.locator(".critic-evidence-card")).to_have_count(3)
        expect(page.locator(".compact-proof strong")).to_have_text("119 / 121")
        expect(page.locator(".misra-classification")).to_have_text("Required")
        expect(page.locator(".unproved-goals")).to_contain_text("typed_main_ensures_req1")
        expect(page.locator("#findingsTable")).not_to_contain_text("Not all goals proved.")
        page.locator('#findingsTable button:has-text("Open code")').first.click()
        expect(page.locator("#panelCode")).to_be_visible()
        expect(page.locator("#sourceViewer .inline-diagnostic")).to_have_count(0)
        marked_line = page.locator('#sourceViewer .source-line.error[data-line="2"]')
        marked_line.hover()
        expect(page.locator("#sourceDiagnosticTooltip")).to_be_visible()
        expect(page.locator("#sourceDiagnosticTooltip")).to_contain_text("Invalid result")
        marked_line.focus()
        marked_line.press("Escape")
        expect(page.locator("#sourceDiagnosticTooltip")).to_be_hidden()
        page.locator("#nextAttempt").click()
        expect(page.locator("#sourceDiagnostics")).to_have_text("")
        page.locator("#runOverviewBtn").click()
        expect(page.locator(".attempt-step")).to_have_count(2)
        page.reload()
        expect(page.locator("#runOverviewPanel")).to_be_visible()
        expect(page.locator("#attemptSelect")).to_have_value("1")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert not errors, errors
        result.clear()
        result.update({
            "error": "Model returned empty text output.", "error_type": "model_output",
            "configuration": {"case_study": "stee"}, "critics_results": [],
            "generation_attempts": [{"error": "Model returned empty text output.", "critics_results": []}],
        })
        page.goto("http://results.test/results")
        expect(page.locator("#generationFailureNotice")).to_be_visible()
        expect(page.locator("#generationFailureNotice")).to_contain_text("Model returned empty text output.")
        expect(page.locator(".attempt-step")).to_contain_text("Generation failed")
        expect(page.locator(".attempt-step")).not_to_contain_text("0/0")
        assert not errors, errors
        runner = (GUI / "runner.js").read_text(encoding="utf-8")
        ui = runner[runner.index("function status("):runner.index("function identity(")]
        monitor = runner[runner.index('const pendingRunKey = '):runner.index('el("runBtn").onclick')]
        script = (
            'const el = (id) => document.getElementById(id); const api = window.Spec2CodeFiles;\n'
            + ui + monitor
            + '\nwindow.startLogTest = async () => { setRunBusy(true); try { await monitorRun({run_id:"fixture"}); } finally { setRunBusy(false); } };'
            + '\nwindow.picker = window.Spec2CodeCriticsUI.create({container: el("criticsCatalog"), pipeline:true});'
            + '\nwindow.picker.load().then(() => window.picker.apply({critics:["compile"], critic_options:{"compile":{timeout:77}}}));'
        )
        polls = []

        def runner_route(request):
            url = urlparse(request.request.url)
            if url.path == "/runner.js":
                request.fulfill(body=script, content_type="application/javascript")
            elif url.path == "/api/run-status":
                polls.append(1)
                time.sleep(.15)
                request.fulfill(json={"ok": True, "stdout": "Compiling…\nTests passed", "done": len(polls) > 1, "returncode": 0})
            elif url.path == "/api/critics":
                request.fulfill(json={"critics": [
                    {"name": "compile", "label": "Compile", "default_enabled": True, "options": [{"key": "timeout", "type": "int", "default": 60}]},
                    {"name": "test-execution", "label": "Test execution", "options": [{"key": "timeout", "type": "int", "default": 60}]},
                ]})
            elif url.path == "/runner":
                request.fulfill(path=str(GUI / "runner.html"))
            else:
                route(request)

        page.unroute("http://results.test/**")
        page.route("http://results.test/**", runner_route)
        page.goto("http://results.test/runner")
        expect(page.locator(".critic-item:visible")).to_have_count(1)
        page.locator(".add-critic-button").click()
        page.get_by_label("Choose critic to add", exact=True).select_option("test-execution")
        expect(page.locator(".critic-item:visible")).to_have_count(2)
        assert page.evaluate("window.picker.collect().critic_options.compile.timeout") == 77
        page.get_by_role("button", name="Remove Test execution", exact=True).click()
        expect(page.locator(".critic-item:visible")).to_have_count(1)
        assert page.evaluate("window.picker.collect().critics") == ["compile"]
        page.evaluate("() => { window.startLogTest(); }")
        expect(page.locator("#executionPanel")).to_be_visible()
        expect(page.locator("#executionSpinner")).to_be_visible()
        page.locator("#configurationTab").click()
        expect(page.locator("#runSpinner")).to_be_visible()
        expect(page.locator("#runBtn")).to_be_disabled()
        page.locator("#executionTab").click()
        expect(page.locator("#executionStatus")).to_contain_text("Run completed")
        expect(page.locator("#executionSpinner")).to_be_hidden()
        expect(page.locator("#logBox")).to_contain_text("Tests passed")
        expect(page.locator("#reportLink")).to_be_visible()
        assert not errors, errors
        browser.close()
    print("Results navigation, attempts, diagnostics, URL state and mobile layout passed.")


if __name__ == "__main__":
    main()
