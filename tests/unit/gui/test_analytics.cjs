const { test } = require("node:test");
const assert = require("node:assert/strict");
const analytics = require("../../../src/spec2code/gui/analytics.js");

test("iteration timing separates wall duration from critic time and preserves missing data", () => {
  const data = { generation_attempts: [
    { total_elapsed_time_attempt: 20, critics_results: [{ tool: "compile", elapsed_time_s: 2 }, { tool: "wp" }] },
    { total_elapsed_time_attempt: 30, critics_results: [{ tool: "compile", elapsed_time_s: 3 }, { tool: "wp", elapsed_time_s: 10 }] },
  ] };
  const figures = analytics.figures(data, analytics.summarize(data));
  assert.deepEqual(figures.find((f) => f.title === "Attempt duration").rows.map((r) => r.value), [20, 30]);
  const perIteration = figures.find((f) => f.title === "Iteration time breakdown");
  assert.deepEqual(perIteration.rows.map((r) => r.value), [null, 2, null, 18, null, 3, 10, 17]);
  assert.ok(perIteration.rows.some((r) => r.label.includes("LLM + other")));
  assert.match(perIteration.chart, /stacked-bar/);
  const total = figures.find((f) => f.title === "Critic time across iterations");
  assert.deepEqual(total.rows.map((r) => r.value), [5, 10, 35]);
  assert.equal(total.rows[2].label, "LLM + other");
  for (const [index, row] of total.rows.entries()) {
    assert.ok(perIteration.chart.includes(`<rect x="12" y="${12 + index * 20}" width="10" height="10" fill="${row.color}"`));
    assert.ok(total.chart.includes(`fill="${row.color}"`));
  }
  assert.equal(total.rows[1].timingCoverage, "1/2");
  assert.doesNotMatch(total.chart, /\d+\/\d+ timings/);
  assert.match(total.chart, /text-anchor="end"/);
  assert.doesNotMatch(perIteration.chart, /critic timings/);
});

test("recorded LLM time and derived remainder sum to the iteration duration", () => {
  const data = { generation_attempts: [{ total_elapsed_time_attempt: 20, llm_invocation_elapsed_s: 5,
    critics_results: [{ tool: "compile", elapsed_time_s: 2 }] }] };
  const f = analytics.figures(data, analytics.summarize(data)).find((f) => f.title === "Iteration time breakdown");
  assert.deepEqual(f.rows.map((r) => r.value), [5, 2, 13]);
  assert.match(f.rows[0].label, /Initial attempt · LLM invocation/);
  assert.match(f.rows[2].label, /Other time/);
});

test("focused rendering hides irrelevant empty figures and labels critic ownership", () => {
  const container = { innerHTML: "", querySelectorAll: () => [] };
  analytics.render(container, { critics_results: [] }, { titles: ["Resource usage and limits"], showStats: false });
  assert.ok(!container.innerHTML.includes("<figure"));
  const result = { critics_results: [{ tool: "framac-wp", success: false, metrics: { total_goals: 4, proved_goals: 3 } }] };
  analytics.render(container, result, { titles: ["Proof obligations"], owner: "framac-wp", showStats: false });
  assert.ok(container.innerHTML.includes("framac-wp · Proof obligations"));
  assert.ok(!container.innerHTML.includes("Resource usage"));
  assert.ok(!container.innerHTML.includes("Critic pass rate"));
});

test("runtime pie shares use measured seconds and do not invent missing timings", () => {
  const data = { critics_results: [
    { tool: "compile", elapsed_time_s: 3 },
    { tool: "framac-wp", metrics: { elapsed_time_s: 1 } },
    { tool: "missing" },
    { tool: "zero", elapsed_time_s: 0 },
  ] };
  const figure = analytics.figures(data, analytics.summarize(data)).find((f) => f.title === "Critic runtime");
  assert.ok(figure.chart.includes('data-chart-type="pie"'));
  assert.ok(figure.rows.find((row) => row.label === "compile").display.includes("75%"));
  assert.ok(figure.rows.find((row) => row.label === "framac-wp").display.includes("25%"));
  assert.equal(figure.rows.find((row) => row.label === "missing").value, null);
  assert.equal(figure.rows.find((row) => row.label === "missing").display, "Not reported");
  assert.ok(!figure.chart.includes('data-tool="missing"'));
  assert.ok(!figure.chart.includes('data-tool="zero"'));
  assert.equal((figure.chart.match(/<path /g) || []).length, 2);
});

test("runtime pie handles a single measured critic and all-zero measurements", () => {
  for (const value of [2, 0]) {
    const data = { critics_results: [{ tool: "compile", elapsed_time_s: value }] };
    const figure = analytics.figures(data, analytics.summarize(data)).find((f) => f.title === "Critic runtime");
    assert.ok(!figure.chart.includes("NaN"));
    assert.ok(!figure.chart.includes("Infinity"));
    assert.ok(value ? figure.chart.includes('data-tool="compile"') : figure.chart.includes("No positive"));
  }
});

test("explicit failures, absent results and unknown scores never become passes", () => {
  assert.equal(analytics.status({ success: false, score: 1, findings: [] }), "failed");
  assert.equal(analytics.status({ success: false, score: 0.8 }), "failed");
  assert.equal(analytics.status({ success: true, findings: [{ severity: "info" }] }), "passed");
  assert.equal(analytics.summarize({}).overall, "unknown");
  assert.equal(analytics.status({}), "unknown");
  assert.equal(analytics.summarize({ error: "parse failed" }).overall, "failed");
});

test("operational outcomes stay distinct from code failures even with a full score", () => {
  const data = { critics_results: [
    { tool: "wp", outcome: "tool_error", success: false, score: 1 },
    { tool: "compile", outcome: "failed_verification", success: false, score: 0 },
    { tool: "memory", outcome: "skipped", success: false, score: 0 },
    { tool: "size", outcome: "timed_out", success: false, score: 0 },
  ] };
  const stats = analytics.summarize(data);
  assert.equal(stats.outcomes.passed, 0);
  for (const key of ["tool_error", "failed", "skipped", "timed_out"]) assert.equal(stats.outcomes[key], 1);
  assert.equal(stats.overall, "tool_error");
  const chart = analytics.figures(data, stats).find((f) => f.title === "Critic outcomes").chart;
  assert.ok(chart.includes("Tool error"));
  assert.ok(chart.includes("Skipped / unavailable"));
  assert.ok(!chart.includes("NaN"));
  assert.equal(analytics.summarize({ critics_outcome: "skipped", critics_results: [] }).overall, "skipped");
});

test("timing statistics distinguish zero from missing, and source counts deduplicate lines", () => {
  const data = { critics_results: [
    { tool: "compile", success: true, elapsed_time_s: 0, findings: [{ location: { file: "x.c", line: 1 } }] },
    { tool: "wp", success: false, metrics: { elapsed_time_s: 0.4 }, findings: [{ severity: "error", location: { file: "x.c", line: 1 } }, { severity: "warning" }] },
    { tool: "unmeasured" },
  ] };
  const stats = analytics.summarize(data);
  assert.equal(stats.criticSeconds, 0.4);
  assert.equal(stats.median, 0.2);
  assert.equal(stats.durations.length, 2);
  assert.equal(stats.lines, 1);
  assert.equal(stats.findings.length - stats.located.length, 1);
  assert.equal(stats.overall, "failed");
  assert.equal(analytics.summarize({}).criticSeconds, null);
});

test("figures use actual proof metrics, preserve unknowns, escape labels and include repair history", () => {
  const data = { critics_results: [{ tool: '<script>"&', metrics: { total_goals: 8, proved_goals: 6 }, findings: [{ rule: "<img>" }] }], generation_attempts: [{ critics_results: [{ success: false }], total_elapsed_time_attempt: 1.5 }, { critics_results: [{ success: true }], total_elapsed_time_attempt: 2 }] };
  const figures = analytics.figures(data, analytics.summarize(data));
  assert.deepEqual(figures.find((f) => f.title === "Proof obligations").rows.map((r) => r.value), [6, 2]);
  assert.deepEqual(figures.find((f) => f.title === "Repair progress").rows.map((r) => r.value), [0, 1]);
  assert.equal(figures.find((f) => f.title === "Scores by critic").rows[0].value, null);
  for (const figure of figures) {
    assert.ok(!figure.chart.includes("<script>"));
    assert.ok(!figure.chart.includes("<img>"));
    assert.ok(!figure.chart.includes("NaN"));
  }
});
