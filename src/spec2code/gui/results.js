"use strict";
const el = (id) => document.getElementById(id);
const analytics = window.Spec2CodeAnalytics;
const embedded = !!window.__PIPELINE_DATA__;
const offline = window.location.protocol === "file:";
document.body.classList.toggle("offline-report", offline);
let activeData = null, critics = [], findings = [], selectedFinding = null, sourceTab = "c", sourceSequence = 0;
let rootData = null, attempts = [], attemptIndex = 0, attemptSequence = 0;
let samples = [], sampleIndex = 0, modelNames = [], sampleGroup = null;
const attemptCache = new Map();
const attemptLabel = (index) => `${index === 0 ? "Initial attempt" : `Repair attempt ${index}`}${index === attempts.length - 1 ? " · Final" : ""}`;
function updateLocation(values) {
  if (offline || embedded) return;
  const url = new URL(window.location.href);
  Object.entries(values).forEach(([key, value]) => url.searchParams.set(key, value));
  window.history.replaceState(null, "", url);
}
const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const statusText = (value) => ({ failed: "Not verified", unknown: "Incomplete", warning: "Partial", passed: "Passed", tool_error: "Tool error", timed_out: "Timed out", skipped: "Incomplete checks" }[value] || "Incomplete");
const seconds = (value) => analytics.numeric(value) === null ? "Not reported" : Number(value) < 60 ? `${Number(Number(value).toFixed(3))} s` : `${Math.floor(Number(value) / 60)}m ${Math.round(Number(value) % 60)}s`;
const baseName = (value) => String(value || "").replace(/\\/g, "/").split("/").at(-1);
const formatLocation = (value) => value?.file ? `${baseName(value.file)}${value.line ? `:${value.line}` : ""}` : "No source location";
const pill = (critic) => `<span class="status-label ${analytics.status(critic)}">${analytics.label(analytics.status(critic))}</span>`;
const generationFailed = (data) => !!data?.error && !(data.critics_results || []).length;
let resultPage = new URL(window.location.href).searchParams.get("view") === "attempt" ? "attempt" : "run";
function setResultPage(page) {
  resultPage = page;
  document.querySelector(".focused-results").classList.toggle("run-overview-mode", page === "run");
  el("runOverviewPanel").hidden = page !== "run";
  el("runOverviewBtn").setAttribute("aria-pressed", String(page === "run"));
  const data = page === "run" ? rootData : activeData;
  const notice = el("generationFailureNotice");
  notice.hidden = !generationFailed(data);
  notice.innerHTML = notice.hidden ? "" : `<h2>Generation failed — critics not run</h2><p>${escape(data.error)}</p>${data.response_metadata && Object.keys(data.response_metadata).length ? `<details><summary>Provider response details</summary><pre class="evidence-pre">${escape(JSON.stringify(data.response_metadata, null, 2))}</pre></details>` : ""}`;
  updateLocation({ view: page });
  document.querySelectorAll("[data-attempt]").forEach((button) => {
    const selected = page === "attempt" && Number(button.dataset.attempt) === attemptIndex;
    button.setAttribute("aria-pressed", String(selected));
    button.classList.toggle("active", selected);
  });
}
function criticFindings(critic) {
  const reported = critic.findings || [];
  if (critic.tool !== "framac-wp") return reported;
  // Older result JSONs only contain "Not all goals proved"; recover IDs from raw WP output.
  const details = [];
  const seen = new Set();
  const raw = critic.raw_output || "";
  const pattern = /^\s*\[wp\]\s*\[(Timeout|Failed|Unknown|Unproved)\]\s*(?:\([^)]+\)\s*)?(\S+)/gm;
  let match;
  while ((match = pattern.exec(raw))) {
    const [, state, goal] = match;
    if (seen.has(goal)) continue;
    seen.add(goal);
    if (reported.some((f) => f.rule === goal || f.message?.includes(goal))) continue;
    const next = raw.slice(pattern.lastIndex).split("\n").slice(0, 3).join("\n").match(/\[wp\]\s+(.+?):(\d+):/);
    details.push({ severity: state === "Timeout" ? "warning" : "error", rule: goal,
      message: state === "Timeout" ? `Proof goal timed out: ${goal}. Unproved, not a counterexample.` : goal.includes("smoke") ? `Smoke-test failure: ${goal}. Possible unreachable code or inconsistent assumptions.` : `Proof goal ${state.toLowerCase()}: ${goal}. Not proved; this alone is not a counterexample.`,
      location: next ? { file: next[1], line: Number(next[2]) } : { file: activeData.verification_header_path } });
  }
  return details.length ? [...reported.filter((f) => !/Not all goals proved/i.test(f.message || "")), ...details] : reported;
}
const misraClassification = (finding) => {
  if (finding.tool !== "cppcheck-misra") return "";
  return finding.classification || finding.category || (finding.message || "").match(/\b(Mandatory|Required|Advisory)\b/i)?.[1] || "Unclassified";
};

function switchTab(name, focus = false) {
  setResultPage("attempt");
  const tooltip = document.getElementById("sourceDiagnosticTooltip");
  if (tooltip) tooltip.hidden = true;
  updateLocation({ tab: name });
  document.querySelectorAll("[data-result-tab]").forEach((button) => {
    const selected = button.dataset.resultTab === name;
    button.setAttribute("aria-selected", String(selected)); button.tabIndex = selected ? 0 : -1;
    el(`panel${button.dataset.resultTab}`).hidden = !selected;
    if (selected && focus) button.focus();
  });
}
document.querySelectorAll("[data-result-tab]").forEach((button, index, buttons) => {
  button.onclick = () => switchTab(button.dataset.resultTab);
  button.onkeydown = (event) => {
    const target = event.key === "ArrowRight" ? (index + 1) % buttons.length : event.key === "ArrowLeft" ? (index + buttons.length - 1) % buttons.length : event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : null;
    if (target !== null) { event.preventDefault(); switchTab(buttons[target].dataset.resultTab, true); }
  };
});
function download(name, data) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const link = document.createElement("a"); link.href = url; link.download = name; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
const isResult = (data) => data && typeof data === "object" && ["critics_results", "error", "code"].some((key) => key in data);
const sampleModel = (sample) => sample.model || sample.result.exact_model_used || "Model not reported";
function loadData(payload) {
  const data = payload?.result || payload?.data?.result || payload?.data || payload;
  const recorded = payload?.samples || payload?.data?.samples;
  const available = Array.isArray(recorded) ? recorded.filter((sample) => isResult(sample?.result)) : [];
  if (!available.length) {
    if (!isResult(data)) throw new Error("Choose a sample output.json or verification result.");
    available.push({ path: payload?.path, result: data });
  }
  samples = available;
  modelNames = [...new Set(samples.map(sampleModel))];
  const params = new URL(window.location.href).searchParams;
  const group = samples.map((sample) => sample.path || sample.result.generated_file_path).join("\n");
  const preserve = sampleGroup === null || sampleGroup === group;
  sampleGroup = group;
  const requested = preserve ? Number(params.get("sample") ?? NaN) : NaN;
  const initial = samples.findLastIndex((sample) => sample.path && sample.path === payload?.path);
  const fallback = initial >= 0 ? initial : samples.length - 1;
  const index = samples[requested] ? requested : fallback;
  el("sampleNavigation").hidden = samples.length < 2;
  el("resultModelSelect").replaceChildren(...modelNames.map((name) => new Option(name, name)));
  el("sampleCount").textContent = `${modelNames.length} ${modelNames.length === 1 ? "model" : "models"} · ${samples.length} samples`;
  selectSample(index, preserve ? Number(params.get("attempt") ?? NaN) : NaN);
}
function selectSample(sample, requested = NaN) {
  sampleIndex = sample;
  const chosen = samples[sample];
  const data = chosen.result;
  const model = sampleModel(chosen);
  el("resultModelSelect").value = model;
  el("resultSampleSelect").replaceChildren(...samples.flatMap((entry, index) => {
    if (sampleModel(entry) !== model) return [];
    const config = entry.result.configuration;
    const label = [`Sample ${Number(entry.result.sample_index ?? 0) + 1}`, config?.case_study || config?.name].filter(Boolean).join(" · ");
    return [new Option(label, index)];
  }));
  el("resultSampleSelect").value = sampleIndex;
  updateLocation({ sample: sampleIndex });
  rootData = data;
  attemptCache.clear();
  attempts = data.generation_attempts?.length ? data.generation_attempts : [data];
  attempts = attempts.map((attempt, index) => {
    const evidence = index === attempts.length - 1 ? data : chosen.history?.[index];
    if (evidence) attemptCache.set(index, evidence);
    return { ...attempt, critics_results: evidence?.critics_results || attempt.critics_results };
  });
  const index = Number.isInteger(requested) && requested >= 0 && requested < attempts.length ? requested : attempts.length - 1;
  selectAttempt(index, false);
  hydrateFindingCounts();
}
async function hydrateFindingCounts() {
  const run = rootData;
  if (offline) return;
  const path = run.generated_file_path || run.verification_header_path;
  if (!path) return;
  const directory = String(path).replace(/\\/g, "/").replace(/\/[^/]*$/, "").replace(/\/attempt_\d+$/, "");
  await Promise.all(attempts.map(async (attempt, index) => {
    if ((attempt.critics_results || []).every((c) => Array.isArray(c.findings) || c.finding_count != null)) return;
    const target = `${directory}/attempt_${String(attempt.generation_iteration ?? index).padStart(3, "0")}/output.json`;
    try {
      const response = await fetch(`/api/artifact?path=${encodeURIComponent(target)}`);
      if (!response.ok) return;
      const data = await response.json();
      if (rootData !== run || !Array.isArray(data.critics_results)) return;
      attempts[index] = { ...attempt, critics_results: data.critics_results };
      attemptCache.set(index, data);
    } catch (_) { /* The overview marks counts as partial when history is inaccessible. */ }
  }));
  if (rootData === run) renderAttempts();
}
function displayAttempt(data) {
  activeData = data; critics = Array.isArray(data.critics_results) ? data.critics_results : [];
  findings = critics.flatMap((critic, criticIndex) => criticFindings(critic).map((finding, index) => ({ ...finding, id: `${criticIndex}-${index}`, tool: critic.tool || "unknown", severity: ["error", "warning", "info"].includes(finding.severity) ? finding.severity : "info" })));
  findings.sort((a, b) => ({ error: 0, warning: 1, info: 2 }[a.severity] - { error: 0, warning: 1, info: 2 }[b.severity]));
  selectedFinding = null; el("diagnosticViewer").hidden = true;
  const previous = el("findingCriticFilter").value;
  el("findingCriticFilter").replaceChildren(new Option("All critics", ""), ...critics.map((critic) => new Option(critic.tool, critic.tool)));
  if (critics.some((critic) => critic.tool === previous)) el("findingCriticFilter").value = previous;
  renderOverview(); renderCritic(); renderFindings(); renderSource(); renderExecution(); renderAttempts();
  el("runAgainBtn").disabled = !data.configuration || offline;
  el("runAgainBtn").title = !data.configuration ? "This older result has no configuration snapshot. Load a config in Runner." : offline ? "Download the configuration and load it in Runner." : "Load this run's exact configuration in Runner";
}
async function selectAttempt(index, navigate = true) {
  if (index < 0 || index >= attempts.length) return;
  const token = ++attemptSequence;
  attemptIndex = index;
  if (navigate) setResultPage("attempt");
  updateLocation({ attempt: index });
  let data = attemptCache.get(index);
  let unavailable = false;
  if (!data) {
    const summary = attempts[index];
    if (summary.code != null || summary.raw_output != null) data = summary;
    else if (!offline) {
      const path = rootData.generated_file_path || rootData.verification_header_path;
      if (path) {
        const directory = String(path).replace(/\\/g, "/").replace(/\/[^/]*$/, "");
        const sample = directory.replace(/\/attempt_\d+$/, "");
        const target = `${sample}/attempt_${String(summary.generation_iteration ?? index).padStart(3, "0")}/output.json`;
        try {
          const response = await fetch(`/api/artifact?path=${encodeURIComponent(target)}`);
          if (response.ok) data = await response.json();
        } catch (_) { /* Summary remains useful when historical artifacts are unavailable. */ }
      }
    }
    unavailable = !data;
    if (data) attemptCache.set(index, data);
    else data = { ...summary, code: "", filled_prompt: "", raw_output: "", generated_header: "" };
  }
  if (token !== attemptSequence) return;
  displayAttempt({ configuration: rootData.configuration, exact_model_used: rootData.exact_model_used, sample_index: rootData.sample_index, ...data });
  el("attemptNotice").textContent = unavailable ? "This attempt has summary evidence only; its code, prompt and response are unavailable. Open the server-backed result to retrieve historical artifacts." : "";
}
function renderAttempts() {
  const run = { ...rootData, generation_attempts: attempts };
  analytics.render(el("iterationAnalytics"), run, { titles: ["Repair progress", "Iteration outcomes", "Iteration time breakdown", "Critic time across iterations"], showStats: false, showNotes: false });
  const first = analytics.summarize(attempts[0]), final = analytics.summarize(rootData);
  const duration = rootData.total_elapsed_time_program ?? (attempts.every((a) => analytics.numeric(a.total_elapsed_time_attempt) !== null) ? attempts.reduce((sum, a) => sum + Number(a.total_elapsed_time_attempt), 0) : null);
  const allCritics = attempts.flatMap((a) => a.critics_results || []);
  const completeCounts = allCritics.every((c) => Array.isArray(c.findings) || c.finding_count != null);
  const severityCount = (severity) => allCritics.reduce((sum, c) => sum + (Array.isArray(c.findings) ? c.findings.filter((f) => f.severity === severity).length : c.finding_counts?.[severity] || 0), 0);
  const errors = severityCount("error"), warnings = severityCount("warning");
  const totalFindings = allCritics.reduce((sum, c) => sum + (Array.isArray(c.findings) ? c.findings.length : Number(c.finding_count || 0)), 0);
  const evaluated = (stats) => stats.critics.length ? `${stats.outcomes.passed}/${stats.critics.length}` : "Not evaluated";
  const cards = [["Final outcome", generationFailed(rootData) ? "Generation failed" : statusText(final.overall)], ["Initial → final passes", `${evaluated(first)} → ${evaluated(final)}`], ["Attempts", attempts.length], ["Total duration", seconds(duration)], ["Total findings across iterations", `${totalFindings}${completeCounts ? "" : " (partial)"}`], ["Generation failures", attempts.filter(generationFailed).length], ["Errors / warnings across attempts", `${errors} / ${warnings}${completeCounts ? "" : " (partial)"}`]];
  el("runMetricCards").innerHTML = cards.map(([name, value]) => `<div class="metric-card"><span>${escape(name)}</span><strong>${escape(value)}</strong></div>`).join("");
  el("fullRunIdentity").textContent = [rootData.configuration?.case_study || rootData.configuration?.name, sampleModel(samples[sampleIndex]), `Sample ${Number(rootData.sample_index || 0) + 1}`].filter(Boolean).join(" · ");
  el("fullRunSummary").textContent = "";
  el("attemptSelect").replaceChildren(...attempts.map((_, index) => new Option(attemptLabel(index), index)));
  el("attemptSelect").value = attemptIndex;
  el("previousAttempt").disabled = attemptIndex === 0;
  el("nextAttempt").disabled = attemptIndex === attempts.length - 1;
  el("attemptProgress").innerHTML = attempts.map((attempt, index) => {
    const stats = analytics.summarize(attempt), diagnostics = (attempt.critics_results || []).flatMap((c) => c.findings || []);
    return `<button type="button" data-attempt="${index}" aria-pressed="${index === attemptIndex}" class="attempt-step ${index === attemptIndex ? "active" : ""}"><strong>${escape(attemptLabel(index))}</strong><span>${generationFailed(attempt) ? "Generation failed · Critics not run" : `${escape(statusText(stats.overall))} · ${stats.critics.length ? `${stats.outcomes.passed}/${stats.critics.length}` : "Not evaluated"}`}</span><small>${generationFailed(attempt) ? escape(attempt.error) : `${diagnostics.filter((f) => f.severity === "error").length} errors · ${diagnostics.filter((f) => f.severity === "warning").length} warnings`} · ${seconds(attempt.total_elapsed_time_attempt)}</small></button>`;
  }).join("");
  el("attemptProgress").querySelectorAll("[data-attempt]").forEach((button) => { button.onclick = () => selectAttempt(Number(button.dataset.attempt)); });
  setResultPage(resultPage);
}
function renderOverview() {
  const stats = analytics.summarize(activeData);
  const errors = findings.filter((f) => f.severity === "error").length, warnings = findings.filter((f) => f.severity === "warning").length;
  const elapsed = activeData.total_elapsed_time_attempt ?? activeData.verify_elapsed_time ?? activeData.total_elapsed_time_program;
  el("runTitle").innerHTML = `<span class="status-pill ${stats.overall}">${statusText(stats.overall)}</span> <span class="hint">${stats.outcomes.passed}/${critics.length} passed</span>`;
  el("runIdentity").textContent = activeData.configuration?.case_study || activeData.configuration?.name || "Result";
  el("runIdentity").title = [activeData.configuration?.name, activeData.exact_model_used, `Sample ${Number(activeData.sample_index || 0) + 1}`, attemptLabel(attemptIndex)].filter(Boolean).join(" · ");
  el("resultsSummaryText").textContent = "";
  el("resultsSummaryText").title = `${errors} errors · ${warnings} warnings · ${seconds(elapsed)}`;
  const blockers = critics.filter((critic) => ["tool_error", "timed_out", "skipped"].includes(analytics.status(critic)) && critic.repairable !== true).length;
  const cards = [["Critics passed", `${stats.outcomes.passed} / ${critics.length}`], ["Code failures", stats.outcomes.failed], ["Operational blockers", blockers], ["Duration", seconds(elapsed)]];
  el("metricCards").innerHTML = cards.map(([name, value]) => `<div class="metric-card"><span>${name}</span><strong>${value}</strong></div>`).join("");
  el("criticOverview").innerHTML = critics.map((critic, index) => `<tr data-index="${index}" class="critic-row" tabindex="0"><td>${escape(critic.tool)}</td><td>${pill(critic)}</td><td>${(critic.findings || []).length}</td><td>${seconds(analytics.duration(critic))}</td><td class="main-issue" title="${escape(critic.summary)}">${escape(critic.summary)}</td></tr>`).join("") || '<tr><td colspan="5" class="empty-cell">No critic evidence was reported.</td></tr>';
  for (const row of el("criticOverview").querySelectorAll("[data-index]")) {
    const open = () => { el("findingCriticFilter").value = critics[Number(row.dataset.index)].tool; renderCritic(); renderFindings(); switchTab("Critics"); };
    row.onclick = open; row.onkeydown = (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); open(); } };
  }
  const attention = critics.filter((critic) => analytics.status(critic) !== "passed");
  el("attentionSummary").innerHTML = `${activeData.error ? `<p class="status err">${escape(activeData.error)}</p>` : ""}<p class="hint">${escape((activeData.generation_stop_reason || "No stop reason reported").replace(/_/g, " "))}</p>` + (attention.length ? attention.map((critic) => `<p>${pill(critic)} <strong>${escape(critic.tool)}</strong> · ${escape(critic.summary || "Inspect this critic's evidence.")}</p>`).join("") : `<p>${critics.length ? "All selected critics passed. Inspect individual evidence in Critics." : "No completed checks. This is not a verified pass."}</p>`);
  const artifacts = [["c", activeData.generated_file_path, "Implementation"], ["header", activeData.generated_header_path, "Public header"], ["acsl", activeData.verification_header_path || activeData.generated_acsl_path, "Verification"]];
  el("artifactSelect").replaceChildren(...artifacts.filter(([key, path]) => path || (key === "c" ? activeData.code : key === "header" ? activeData.generated_header : activeData.verification_header || activeData.generated_acsl)).map(([key, path, label]) => new Option(path ? baseName(path) : label, key)));
  if (![...el("artifactSelect").options].some((o) => o.value === sourceTab)) sourceTab = "c";
  el("artifactSelect").value = sourceTab;
}
function metricRows(critic) {
  const m = critic.metrics || {};
  const labels = { proved_goals: "Proved obligations", total_goals: "Total obligations", goals_proved: "Proved obligations", goals_total: "Total obligations", cppcheck_gating_findings: "Gating native findings", misra_required_generated: "Required MISRA violations", misra_advisory_generated: "Advisory MISRA violations", violations: "Violations", gating_findings: "Gating findings", prohibited_constructs: "Prohibited constructs", binary_size_bytes: "Binary size (B)", binary_size_limit_bytes: "Binary limit (B)", peak_heap_bytes: "Peak heap (B)", peak_stack_bytes: "Peak stack (B)", peak_total_bytes: "Peak total (B)", memcheck_error_count: "Memory errors" };
  return Object.entries(labels).filter(([key]) => !["proved_goals", "total_goals", "goals_proved", "goals_total"].includes(key) && m[key] != null).map(([key, label]) => `<div><span>${label}</span><strong>${escape(m[key])}</strong></div>`).join("");
}
function renderCritic() {
  el("criticAnalytics").replaceChildren();
  el("criticDetail").innerHTML = critics.map((critic) => {
    const metrics = critic.metrics || {}, total = Number(metrics.total_goals ?? metrics.goals_total), proved = Number(metrics.proved_goals ?? metrics.goals_proved ?? 0);
    const proof = critic.tool === "framac-wp" && total > 0;
    const share = proof ? Math.max(0, Math.min(100, proved / total * 100)) : 0;
    const unprovedColor = analytics.status(critic) === "timed_out" ? "#dc922e" : "#db4545";
    const goals = findings.filter((f) => f.tool === critic.tool && f.rule && !f.rule.startsWith("misra"));
    return `<article class="critic-evidence-card"><div class="section-heading"><h3>${escape(critic.tool)}</h3>${pill(critic)}</div><p class="hint">${seconds(analytics.duration(critic))}</p>${proof ? `<div class="compact-proof"><svg viewBox="0 0 120 120" role="img" aria-label="${proved} of ${total} obligations proved"><circle cx="60" cy="60" r="44" fill="none" stroke="${unprovedColor}" stroke-width="18"/><circle cx="60" cy="60" r="44" fill="none" stroke="#369569" stroke-width="18" pathLength="100" stroke-dasharray="${share} ${100 - share}" transform="rotate(-90 60 60)"/></svg><div><strong>${proved} / ${total}</strong><span>Proved obligations</span></div></div>` : ""}${goals.length && critic.tool === "framac-wp" ? `<ul class="unproved-goals">${goals.map((f) => `<li class="${f.severity}">${escape(f.rule)}<small>${escape(f.message)}</small></li>`).join("")}</ul>` : ""}<div class="evidence-summary critic-metrics">${metricRows(critic)}</div><details class="editor-details"><summary>Command and native metrics</summary><pre class="evidence-pre">${escape(JSON.stringify(metrics, null, 2))}</pre></details><details class="editor-details"><summary>Raw output</summary><pre class="evidence-pre">${escape(critic.raw_output || "No raw output recorded.")}</pre></details></article>`;
  }).join("") || '<p class="hint">No critic evidence recorded.</p>';
}
function renderFindings() {
  const search = el("findingSearch").value.trim().toLowerCase(), tool = el("findingCriticFilter").value, severity = el("findingSeverityFilter").value;
  const filtered = findings.filter((f) => (!tool || f.tool === tool) && (!severity || f.severity === severity) && (!search || [f.tool, f.message, f.rule, f.location?.file].some((value) => String(value || "").toLowerCase().includes(search))));
  el("findingsCount").textContent = `${filtered.length} of ${findings.length} findings`;
  const row = (f) => `<tr><td><span class="severity-label ${f.severity}">${f.severity === "warning" && /timed out|timeout/i.test(f.message) ? "timeout" : f.severity}</span></td><td>${escape(f.tool)}</td><td title="${escape(f.location?.file)}">${escape(formatLocation(f.location))}</td><td>${escape(f.rule || "—")}${misraClassification(f) ? `<span class="misra-classification">${escape(misraClassification(f))}</span>` : ""}</td><td class="finding-message" title="${escape(f.message)}">${escape(f.message)}</td><td><button type="button" class="link-button" data-finding="${f.id}">${matchingSource(f) ? "Open code" : "View"}</button></td></tr>`;
  const generated = filtered.filter((f) => matchingSource(f)), other = filtered.filter((f) => !matchingSource(f));
  el("findingsTable").innerHTML = ["c", "header", "acsl"].map((key) => {
    const group = generated.filter((f) => matchingSource(f) === key);
    return group.length ? `<tr><th colspan="6">${escape(formatLocation(group[0].location).split(":")[0])} · ${group.length} diagnostics</th></tr>${group.map(row).join("")}` : "";
  }).join("") + (other.length ? `<tr><td colspan="6"><details${other.some((f) => f.tool === "framac-wp") ? " open" : ""}><summary>Support files and unlocated diagnostics (${other.length})</summary><table class="findings-table"><tbody>${other.map(row).join("")}</tbody></table></details></td></tr>` : "") || '<tr><td colspan="6" class="empty-cell">No findings match this selection. A failed check may have diagnostics in its raw output.</td></tr>';
  el("findingsTable").querySelectorAll("[data-finding]").forEach((button) => { button.onclick = () => selectFinding(findings.find((f) => f.id === button.dataset.finding)); });
}
function matchingSource(finding) {
  const file = String(finding?.location?.file || "").replace(/\\/g, "/");
  if (!file) return null;
  for (const [tab, path] of [["c", activeData.generated_file_path], ["header", activeData.generated_header_path], ["acsl", activeData.verification_header_path || activeData.generated_acsl_path]]) {
    if (path && (file === String(path).replace(/\\/g, "/") || !file.includes("/") && file === baseName(path))) return tab;
  }
  return null;
}
function selectFinding(finding) {
  selectedFinding = finding;
  el("diagnosticViewer").hidden = false;
  const tab = matchingSource(finding);
  el("diagnosticViewer").innerHTML = `<h3>${escape(finding.rule || "Diagnostic")} · ${escape(finding.tool)}</h3><p>${escape(finding.message)}</p><p class="hint">${escape(finding.location?.file || "No source location")}${finding.location?.line ? `:${finding.location.line}` : ""}</p>${tab ? '<button id="showSourceBtn" type="button" class="secondary-action">Open location in code</button>' : '<p class="hint">This diagnostic is not located in an available generated source artifact.</p>'}`;
  if (tab) {
    el("showSourceBtn").onclick = async () => { sourceTab = tab; switchTab("Code"); await renderSource(); el("sourceViewer").querySelector(`[data-line="${Number(finding.location.line || 1)}"]`)?.scrollIntoView({ block: "center" }); };
    el("showSourceBtn").click();
  }
}
async function renderSource() {
  document.getElementById("sourceDiagnosticTooltip")?.remove();
  const token = ++sourceSequence;
  let text = sourceTab === "c" ? activeData.code : sourceTab === "header" ? activeData.generated_header : activeData.verification_header || activeData.generated_acsl;
  const path = sourceTab === "c" ? activeData.generated_file_path : sourceTab === "header" ? activeData.generated_header_path : activeData.verification_header_path || activeData.generated_acsl_path;
  el("artifactSelect").value = sourceTab;
  el("artifactLinksResults").innerHTML = path && !offline ? `<a href="/api/artifact?path=${encodeURIComponent(path)}" target="_blank" rel="noopener">Open file ↗</a>` : "";
  el("sourcePath").textContent = path || "No artifact path reported";
  if (!text && sourceTab === "acsl" && path && !offline) {
    try { const response = await fetch(`/api/artifact?path=${encodeURIComponent(path)}`); if (response.ok) text = await response.text(); } catch (_) { /* Older/offline evidence can have no accessible ACSL. */ }
  }
  if (token !== sourceSequence) return;
  const localFindings = findings.filter((f) => matchingSource(f) === sourceTab);
  el("sourceDiagnostics").textContent = localFindings.length ? `${localFindings.length} diagnostics · Hover or focus a highlighted line for details.` : "";
  el("sourceViewer").innerHTML = String(text || "No source content available for this artifact.").replace(/\r\n?/g, "\n").split("\n").map((line, index) => {
    const onLine = findings.filter((f) => matchingSource(f) === sourceTab && Number(f.location?.line) === index + 1);
    const kind = onLine.some((f) => f.severity === "error") ? "error" : onLine.length ? "warning" : "";
    return `<div class="source-line ${kind}" data-line="${index + 1}"${onLine.length ? ` tabindex="0" aria-label="Line ${index + 1}, ${onLine.length} diagnostics"` : ""}><span>${index + 1}</span><code>${escape(line || " ")}</code><i aria-hidden="true">${onLine.length ? "!" : ""}</i></div>`;
  }).join("");
  const tooltip = document.createElement("div");
  tooltip.id = "sourceDiagnosticTooltip";
  tooltip.className = "source-diagnostic-tooltip";
  tooltip.setAttribute("role", "tooltip");
  tooltip.hidden = true;
  document.body.append(tooltip);
  const hide = () => {
    tooltip.hidden = true;
    el("sourceViewer").querySelectorAll("[aria-describedby]").forEach((line) => line.removeAttribute("aria-describedby"));
  };
  const show = (line) => {
    const diagnostics = localFindings.filter((f) => Number(f.location?.line) === Number(line.dataset.line));
    tooltip.innerHTML = diagnostics.map((f) => `<div><strong class="tooltip-${f.severity}">${escape(f.severity)} · ${escape(f.tool)}${f.rule ? ` · ${escape(f.rule)}` : ""}</strong><p>${escape(f.message)}</p></div>`).join("");
    tooltip.hidden = false;
    tooltip.style.left = "12px"; tooltip.style.top = "12px";
    const rect = line.getBoundingClientRect(), box = tooltip.getBoundingClientRect();
    tooltip.style.left = `${Math.max(12, Math.min(rect.left + 52, window.innerWidth - box.width - 12))}px`;
    tooltip.style.top = `${Math.max(12, rect.bottom + box.height + 8 < window.innerHeight ? rect.bottom + 6 : rect.top - box.height - 6)}px`;
    line.setAttribute("aria-describedby", tooltip.id);
  };
  el("sourceViewer").querySelectorAll(".source-line[tabindex]").forEach((line) => {
    line.onmouseenter = () => show(line);
    line.onmouseleave = () => { if (document.activeElement !== line) hide(); };
    line.onfocus = () => show(line);
    line.onblur = hide;
    line.onkeydown = (event) => { if (event.key === "Escape") hide(); };
  });
  el("sourceViewer").onscroll = hide;
}
function renderExecution() {
  const goals = critics.filter((c) => c.metrics?.total_goals != null || c.metrics?.goals_total != null).map((c) => `${c.tool}: ${c.metrics.proved_goals ?? c.metrics.goals_proved ?? "?"} / ${c.metrics.total_goals ?? c.metrics.goals_total} proved`).join("; ");
  el("evidenceSummary").innerHTML = `<div><span>Model</span><strong>${escape(activeData.exact_model_used || "Not reported")}</strong></div><div><span>Sample</span><strong>${Number(activeData.sample_index || 0) + 1}</strong></div><div><span>Displayed attempt / stop reason</span><strong>${escape(attemptLabel(attemptIndex))} · ${escape(rootData.generation_stop_reason || "Not reported")}</strong></div><div><span>Total run duration</span><strong>${seconds(rootData.total_elapsed_time_program)}</strong></div>${goals ? `<div><span>Proof obligations (per critic)</span><strong>${escape(goals)}</strong></div>` : ""}`;
  const titles = critics.some((c) => analytics.duration(c) !== null) ? ["Critic runtime"] : [];
  analytics.render(el("executionAnalytics"), activeData, { titles, showStats: false, showNotes: false });
  el("configurationViewer").textContent = activeData.configuration ? JSON.stringify([activeData.configuration], null, 2) : "This older result has no saved configuration snapshot.";
  el("configurationDownload").disabled = !activeData.configuration;
  el("promptViewer").textContent = activeData.filled_prompt || "No prompt recorded.";
  el("responseViewer").textContent = activeData.raw_output || "No model response recorded.";
}
async function refreshResults() {
  try {
    const [run, verify] = await Promise.all(["/api/latest-result", "/api/latest-verify"].map(async (url) => { const response = await fetch(url, { cache: "no-store" }); return response.json(); }));
    const chosen = verify.ok && (!run.ok || Number(verify.mtime) >= Number(run.mtime)) ? verify : run;
    if (!chosen.ok) throw new Error("No saved result is available. Run a pipeline or open a sample JSON.");
    loadData(chosen);
  } catch (error) { el("runTitle").textContent = "No result available"; el("resultsSummaryText").textContent = error.message; }
}
el("refreshResultsBtn").onclick = refreshResults; el("refreshResultsBtn").hidden = embedded;
el("findingCriticFilter").onchange = () => { renderCritic(); renderFindings(); el("diagnosticViewer").hidden = true; };
el("findingSearch").oninput = renderFindings; el("findingSeverityFilter").onchange = renderFindings;
el("artifactSelect").onchange = () => { sourceTab = el("artifactSelect").value; renderSource(); };
el("resultModelSelect").onchange = () => {
  const model = el("resultModelSelect").value;
  const caseStudy = rootData.configuration?.case_study;
  const candidates = samples.map((sample, index) => ({ sample, index })).filter(({ sample }) => sampleModel(sample) === model);
  const sameCase = candidates.filter(({ sample }) => sample.result.configuration?.case_study === caseStudy);
  const matching = sameCase.find(({ sample }) => sample.result.sample_index === rootData.sample_index);
  selectSample((matching || sameCase[0] || candidates[0]).index);
};
el("resultSampleSelect").onchange = () => selectSample(Number(el("resultSampleSelect").value));
el("attemptSelect").onchange = () => selectAttempt(Number(el("attemptSelect").value));
el("previousAttempt").onclick = () => selectAttempt(attemptIndex - 1);
el("nextAttempt").onclick = () => selectAttempt(attemptIndex + 1);
el("runOverviewBtn").onclick = () => setResultPage("run");
el("evidenceDownload").onclick = () => { if (rootData) download("spec2code-evidence.json", rootData); };
el("configurationDownload").onclick = () => { if (activeData?.configuration) download("config.json", [activeData.configuration]); };
el("runAgainBtn").onclick = () => { if (!activeData?.configuration || offline) return; sessionStorage.setItem("spec2code.runAgain", JSON.stringify([activeData.configuration])); window.location.href = "/runner"; };
el("resultFileInput").onchange = async () => { try { const file = el("resultFileInput").files[0]; if (file) loadData(JSON.parse(await file.text())); } catch (error) { el("resultsSummaryText").textContent = error.message; } };
el("resultFileInput").parentElement.onkeydown = (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); el("resultFileInput").click(); } };
if (embedded) { try { loadData(window.__PIPELINE_DATA__); } catch (error) { el("resultsSummaryText").textContent = error.message; } } else if (!offline) refreshResults();
else { el("runTitle").textContent = "Open a result"; el("resultsSummaryText").textContent = "Choose a sample output.json to inspect its evidence."; }
const initialTab = new URL(window.location.href).searchParams.get("tab");
if (["Overview", "Critics", "Code", "Prompt", "Response", "Execution"].includes(initialTab)) {
  const page = resultPage;
  switchTab(initialTab);
  setResultPage(page);
}
setResultPage(resultPage);
