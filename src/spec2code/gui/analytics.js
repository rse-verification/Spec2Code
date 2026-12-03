/* Shared by the live Results page and offline reports; no charting service required. */
(function (root) {
  "use strict";
  const colors = { passed: "#369569", failed: "#d85b53", tool_error: "#a978c8", timed_out: "#c3942b", skipped: "#8993a4", warning: "#c3942b", unknown: "#8993a4", error: "#d85b53", info: "#4e8ac9" };
  const labels = { passed: "Passed", failed: "Failed verification", tool_error: "Tool error", timed_out: "Timed out", skipped: "Skipped / unavailable", warning: "Partial (legacy)", unknown: "Unknown" };
  const label = (value) => labels[value] || value;
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const numeric = (value) => value !== null && value !== undefined && value !== "" && typeof value !== "boolean" && Number.isFinite(Number(value)) ? Number(value) : null;
  const nonnegative = (value) => { const n = numeric(value); return n !== null && n >= 0 ? n : null; };
  const format = (value) => value === null ? "Not reported" : Number(value.toFixed(3)).toLocaleString();
  const duration = (critic) => nonnegative(critic.elapsed_time_s ?? critic.metrics?.elapsed_time_s);
  const severity = (value) => ["error", "warning", "info"].includes(String(value).toLowerCase()) ? String(value).toLowerCase() : "info";

  function status(critic) {
    if (critic.outcome != null) {
      const normalized = critic.outcome === "failed_verification" ? "failed" : critic.outcome;
      if (!["passed", "failed", "tool_error", "timed_out", "skipped"].includes(normalized)) return "unknown";
      return normalized === "passed" && critic.success === false ? "tool_error" : normalized;
    }
    // The explicit critic verdict is authoritative, including partial proof failures.
    if (critic.success === false) return "failed";
    if (critic.success === true) return "passed";
    if ((critic.findings || []).some((f) => severity(f.severity) === "error")) return "failed";
    const score = numeric(critic.score);
    if (score === 1) return "passed";
    if (score === 0) return "failed";
    return score !== null && score > 0 && score < 1 ? "warning" : "unknown";
  }

  function summarize(data = {}) {
    const critics = Array.isArray(data.critics_results) ? data.critics_results : [];
    const outcomes = { passed: 0, failed: 0, tool_error: 0, timed_out: 0, skipped: 0, warning: 0, unknown: 0 };
    const severities = { error: 0, warning: 0, info: 0 };
    const findings = [];
    critics.forEach((critic) => {
      outcomes[status(critic)] += 1;
      (critic.findings || []).forEach((finding) => {
        const item = { ...finding, tool: critic.tool || "unknown", severity: severity(finding.severity) };
        findings.push(item);
        severities[item.severity] += 1;
      });
    });
    const durations = critics.map(duration).filter((n) => n !== null).sort((a, b) => a - b);
    const middle = Math.floor(durations.length / 2);
    const median = durations.length ? (durations[middle] + durations[Math.floor((durations.length - 1) / 2)]) / 2 : null;
    const criticSeconds = durations.length ? durations.reduce((a, b) => a + b, 0) : null;
    const located = findings.filter((f) => f.location?.file && Number.isInteger(f.location.line) && f.location.line > 0);
    const lines = new Set(located.map((f) => `${f.location.file}:${f.location.line}`));
    const overall = outcomes.tool_error || data.critics_outcome === "tool_error" ? "tool_error"
      : outcomes.timed_out ? "timed_out" : outcomes.failed ? "failed"
      : outcomes.skipped || data.critics_outcome === "skipped" ? "skipped"
      : data.error || data.critics_success === false ? "failed"
      : !critics.length || outcomes.unknown ? "unknown" : outcomes.warning ? "warning" : "passed";
    return { critics, outcomes, findings, severities, durations, median, criticSeconds, located, lines: lines.size, overall };
  }

  function bars(rows, maximum) {
    const max = maximum || Math.max(...rows.map((r) => r.value ?? 0), 1);
    const height = Math.max(50, rows.length * 42 + 12);
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 ${height}" role="img" aria-label="Bar chart; exact values in the table below"><rect width="640" height="${height}" fill="#f7f9fc"/>${rows.map((row, i) => {
      const y = i * 42 + 12;
      const label = String(row.label);
      return `<g><title>${escape(label)}: ${escape(row.display ?? format(row.value))}</title><text x="10" y="${y + 19}" fill="#243247" font-size="12">${escape(label.length > 25 ? `${label.slice(0, 24)}…` : label)}</text><rect x="205" y="${y}" width="300" height="28" rx="4" fill="#e2e8f0"/>${row.value !== null ? `<rect x="205" y="${y}" width="${Math.max(0, Math.min(300, row.value / max * 300))}" height="28" rx="4" fill="${row.color || colors.info}"/>` : ""}<text x="515" y="${y + 19}" fill="#243247" font-size="12">${escape(row.display ?? format(row.value))}</text></g>`;
    }).join("")}</svg>`;
  }

  function distribution(outcomes) {
    const height = Math.max(200, Object.keys(outcomes).length * 30 + 20);
    const total = Object.values(outcomes).reduce((a, b) => a + b, 0);
    let offset = 0;
    const arcs = Object.entries(outcomes).map(([key, count]) => {
      const percent = total ? count / total * 100 : 0;
      const arc = `<circle cx="100" cy="100" r="70" pathLength="100" fill="none" stroke="${colors[key]}" stroke-width="28" stroke-dasharray="${percent} ${100 - percent}" stroke-dashoffset="${-offset}" transform="rotate(-90 100 100)"><title>${key}: ${count}</title></circle>`;
      offset += percent;
      return arc;
    }).join("");
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 460 ${height}" role="img" aria-label="Critic outcomes"><rect width="460" height="${height}" fill="#f7f9fc"/><circle cx="100" cy="100" r="70" fill="none" stroke="#e2e8f0" stroke-width="28"/>${arcs}<text x="100" y="106" text-anchor="middle" fill="#243247" font-size="26">${total}</text>${Object.entries(outcomes).map(([key, count], i) => `<circle cx="205" cy="${25 + i * 30}" r="6" fill="${colors[key]}"/><text x="220" y="${30 + i * 30}" fill="#243247" font-size="13">${label(key)}: ${count}</text>`).join("")}</svg>`;
  }

  function counted(items, key) {
    const counts = new Map();
    items.forEach((item) => { const label = key(item); counts.set(label, (counts.get(label) || 0) + 1); });
    return [...counts].map(([label, value]) => ({ label, value })).sort((a, b) => b.value - a.value || a.label.localeCompare(b.label));
  }

  function runtimePie(rows) {
    const total = rows.reduce((sum, row) => sum + (row.value ?? 0), 0);
    const palette = timingPalette;
    const height = Math.max(260, rows.length * 34 + 24);
    let angle = -Math.PI / 2;
    const slices = total > 0 ? rows.map((row, index) => {
      if (!(row.value > 0)) return "";
      const share = row.value / total;
      const end = angle + share * Math.PI * 2;
      const title = `${row.label}: ${row.display}`;
       const attributes = `data-tool="${escape(row.label)}" fill="${row.color || palette[index % palette.length]}"`;
      const shape = share >= 1 ? `<circle ${attributes} cx="125" cy="125" r="100"><title>${escape(title)}</title></circle>`
        : `<path ${attributes} d="M125 125 L${125 + 100 * Math.cos(angle)} ${125 + 100 * Math.sin(angle)} A100 100 0 ${share > 0.5 ? 1 : 0} 1 ${125 + 100 * Math.cos(end)} ${125 + 100 * Math.sin(end)} Z"><title>${escape(title)}</title></path>`;
      angle = end;
      return shape;
    }).join("") : '<text x="125" y="122" text-anchor="middle" fill="#243247" font-size="14">No positive</text><text x="125" y="142" text-anchor="middle" fill="#243247" font-size="14">measured runtime</text>';
    return `<svg xmlns="http://www.w3.org/2000/svg" data-chart-type="pie" viewBox="0 0 800 ${height}" role="img" aria-label="Runtime pie chart; shares exclude missing timings"><rect width="800" height="${height}" fill="#f7f9fc"/><circle cx="125" cy="125" r="100" fill="#e2e8f0"/>${slices}${rows.map((row, index) => `<g><title>${escape(row.label)}: ${escape(row.display)}</title><rect x="270" y="${15 + index * 34}" width="12" height="12" fill="${row.color || (row.value === null ? colors.unknown : palette[index % palette.length])}"/><text x="292" y="${26 + index * 34}" fill="#243247" font-size="13">${escape(String(row.label).length > 33 ? row.label.slice(0, 32) + "…" : row.label)}</text><text x="780" y="${26 + index * 34}" text-anchor="end" fill="#243247" font-size="13">${escape(row.display)}</text></g>`).join("")}</svg>`;
  }

  function iterationLine(attempts) {
    const width = Math.max(640, attempts.length * 85), height = 260;
    const points = attempts.map((attempt, index) => {
      const s = summarize(attempt);
      const value = s.critics.length ? 100 * s.outcomes.passed / s.critics.length : null;
      return { x: attempts.length === 1 ? width / 2 : 60 + index * (width - 100) / (attempts.length - 1),
        y: value === null ? null : 210 - value * 1.7, stats: s, index };
    });
    // Do not connect across an attempt with no completed critic evidence.
    const segments = [];
    let segment = [];
    points.forEach((p) => { if (p.y === null) { if (segment.length) segments.push(segment); segment = []; } else segment.push(p); });
    if (segment.length) segments.push(segment);
    return `<svg xmlns="http://www.w3.org/2000/svg" data-chart-type="line" viewBox="0 0 ${width} ${height}" role="img" aria-label="Passing critic percentage across original and repair iterations"><rect width="${width}" height="${height}" fill="#f7f9fc"/>${[0, 25, 50, 75, 100].map((n) => `<line x1="60" y1="${210 - n * 1.7}" x2="${width - 35}" y2="${210 - n * 1.7}" stroke="#d8e0eb"/><text x="12" y="${214 - n * 1.7}" fill="#243247" font-size="12">${n}%</text>`).join("")}${segments.map((s) => `<polyline points="${s.map((p) => `${p.x},${p.y}`).join(" ")}" fill="none" stroke="#4e8ac9" stroke-width="3"/>`).join("")}${points.map((p) => `${p.y !== null ? `<circle cx="${p.x}" cy="${p.y}" r="5" fill="${colors[p.stats.overall]}"><title>${p.index ? `Repair ${p.index}` : "Original"}: ${p.stats.outcomes.passed}/${p.stats.critics.length} critics passed</title></circle><text x="${p.x}" y="${p.y - 12}" text-anchor="middle" fill="#243247" font-size="12">${p.stats.outcomes.passed}/${p.stats.critics.length}</text>` : ""}<text x="${p.x}" y="240" text-anchor="middle" fill="#243247" font-size="12">${p.index ? `Repair ${p.index}` : "Original"}</text>`).join("")}</svg>`;
  }

  function iterationOutcomes(attempts, tools) {
    const width = Math.max(640, 200 + attempts.length * 115), height = 85 + tools.length * 36;
    const cell = (width - 205) / attempts.length;
    return `<svg xmlns="http://www.w3.org/2000/svg" data-chart-type="heatmap" viewBox="0 0 ${width} ${height}" role="img" aria-label="Each critic outcome across all repair iterations"><rect width="${width}" height="${height}" fill="#f7f9fc"/>${attempts.map((_, i) => `<text x="${190 + (i + .5) * cell}" y="24" text-anchor="middle" fill="#243247" font-size="12">${i ? `Repair ${i}` : "Original"}</text>`).join("")}${tools.map((tool, row) => `<text x="8" y="${53 + row * 36}" fill="#243247" font-size="12">${escape(tool)}</text>${attempts.map((a, index) => { const c = (a.critics_results || []).find((c) => c.tool === tool); const state = c ? status(c) : "unknown"; return `<g><title>${escape(tool)} · ${index ? `Repair ${index}` : "Original"}: ${escape(label(state))}</title><rect x="${192 + index * cell}" y="${34 + row * 36}" width="${cell - 6}" height="29" rx="4" fill="${colors[state]}"/><text x="${190 + (index + .5) * cell}" y="${53 + row * 36}" fill="#fff" font-size="10" text-anchor="middle">${escape(label(state))}</text></g>`; }).join("")}`).join("")}</svg>`;
  }

  const attemptName = (index) => index ? `Repair attempt ${index}` : "Initial attempt";
  function iterationTiming(attempt, tools) {
    const checks = attempt.critics_results || [];
    const llm = nonnegative(attempt.llm_invocation_elapsed_s);
    const rows = [{ label: "LLM invocation", value: llm }, ...tools.map((tool) => {
      const critic = checks.find((c) => c.tool === tool);
      return { label: tool, value: critic ? duration(critic) : null };
    })];
    const total = nonnegative(attempt.total_elapsed_time_attempt);
    const known = rows.reduce((sum, row) => sum + (row.value ?? 0), 0);
    const complete = checks.every((c) => duration(c) !== null);
    rows.push({
      label: llm === null ? "LLM + other" : complete ? "Other time" : "Other / unmeasured critics",
      value: total !== null && total >= known - .001 ? Math.max(0, total - known) : null,
    });
    return rows;
  }
  const timingPalette = ["#398cff", "#b56aff", "#21b882", "#f5ae28", "#ef5261", "#1ecbd1", "#ef75c5", "#a6c936", "#cc854b", "#8b9cb7"];
  function timingSeries(attempts, tools) {
    const rows = attempts.flatMap((a) => iterationTiming(a, tools));
    return [...new Set(rows.map((r) => r.label))].filter((label) =>
      tools.includes(label) || rows.some((r) => r.label === label && r.value !== null));
  }
  function criticTimingByIteration(attempts, tools) {
    const palette = timingPalette;
    const timing = attempts.map((a) => iterationTiming(a, tools));
    const series = timingSeries(attempts, tools);
    const totals = timing.map((rows) => rows.reduce((sum, row) => sum + (row.value ?? 0), 0));
    const max = Math.max(...totals, 1), legendHeight = series.length * 20 + 18;
    const height = legendHeight + attempts.length * 45 + 20;
    return `<svg xmlns="http://www.w3.org/2000/svg" data-chart-type="stacked-bar" viewBox="0 0 860 ${height}" role="img" aria-label="LLM, critic and remaining time per iteration, in seconds"><rect width="860" height="${height}" fill="#f7f9fc"/>${series.map((tool, i) => `<rect x="12" y="${12 + i * 20}" width="10" height="10" fill="${palette[i % palette.length]}"/><text x="30" y="${22 + i * 20}" fill="#243247" font-size="12">${escape(tool)}</text>`).join("")}${attempts.map((a, i) => {
      let offset = 0;
      const segments = series.map((tool, index) => {
        const value = timing[i].find((row) => row.label === tool)?.value ?? null;
        if (value === null) return "";
        const x = 145 + offset / max * 390; offset += value;
        return `<rect x="${x}" y="${legendHeight + i * 45}" width="${value / max * 390}" height="25" fill="${palette[index % palette.length]}"><title>${escape(tool)}: ${format(value)} s</title></rect>`;
      }).join("");
      return `<text x="10" y="${legendHeight + 17 + i * 45}" fill="#243247" font-size="12">${attemptName(i)}</text>${segments}<text x="840" y="${legendHeight + 17 + i * 45}" text-anchor="end" fill="#243247" font-size="12">${timing[i].some((r) => r.value !== null) ? `${format(totals[i])} s` : "Time unavailable"}</text>`;
    }).join("")}</svg>`;
  }

  function figures(data, stats) {
    const { critics, outcomes, findings, severities } = stats;
    const result = [];
    const add = (title, note, rows, chart) => result.push({
      title, note, rows: rows.map((row) => ({ ...row, label: String(row.label ?? "Unknown").replace(/\bOriginal\b/g, "Initial attempt").replace(/\bRepair (\d+)/g, "Repair attempt $1") })),
      chart: (chart || (rows.length ? bars(rows) : ""))
        .replaceAll('fill="#f7f9fc"', 'fill="var(--surface, #f7f9fc)"')
        .replaceAll('fill="#243247"', 'fill="var(--text, #243247)"')
        .replace(/\bOriginal\b/g, "Initial attempt").replace(/\bRepair (\d+)/g, "Repair attempt $1")
        .replaceAll('stroke="#d8e0eb"', 'stroke="var(--line, #d8e0eb)"')
        .replaceAll('fill="#e2e8f0"', 'fill="var(--surface-soft, #e2e8f0)"'),
    });
    add("Critic outcomes", "Code failures, tool errors, timeouts and skipped checks are reported separately. Legacy reports use their success flag.", Object.entries(outcomes).map(([key, value]) => ({ label: label(key), value })), distribution(outcomes));
    const scores = critics.map((c) => ({ label: c.tool, value: numeric(c.score), display: numeric(c.score) === null ? "Not reported" : `${format(Number(c.score) * 100)}%`, color: colors[status(c)] }));
    add("Scores by critic", "Scores have tool-specific meanings; they are not averaged into a quality grade.", scores, scores.length ? bars(scores, 1) : "");
    const runtimeTotal = critics.reduce((sum, critic) => sum + (duration(critic) ?? 0), 0);
    const runtimeRows = [...critics].sort((a, b) => (duration(b) ?? -1) - (duration(a) ?? -1)).map((critic) => {
      const value = duration(critic);
      return { label: critic.tool || "unknown", value, display: value === null ? "Not reported" : `${format(value)} s${runtimeTotal > 0 ? ` (${format(value / runtimeTotal * 100)}%)` : ""}` };
    });
    add("Critic runtime", "Measured seconds for the displayed attempt. Pie shares use measured critic time only; missing timings remain unknown.", runtimeRows, runtimeRows.length ? runtimePie(runtimeRows) : "");
    add("Finding severity", "Counts of diagnostic records, including informational findings.", Object.entries(severities).map(([label, value]) => ({ label, value, color: colors[label] })));
    add("Findings by critic", "Zero findings does not necessarily mean a check passed.", critics.map((c) => ({ label: c.tool, value: (c.findings || []).length, color: colors[status(c)] })));
    add("Most frequent rules", "Top 10 rule identifiers, grouped by critic. Diagnostics without a rule are included.", counted(findings, (f) => `${f.tool}: ${f.rule || "No rule"}`).slice(0, 10));
    add("Source hotspots", "Top 10 files by diagnostic count. Full paths are available in the data table.", counted(findings, (f) => f.location?.file || "No source location").slice(0, 10));
    const goals = critics.flatMap((c) => {
      const m = c.metrics || {};
      const total = nonnegative(m.total_goals ?? m.goals_total), proved = nonnegative(m.proved_goals ?? m.goals_proved);
      return total !== null && proved !== null && proved <= total ? [{ label: `${c.tool}: proved`, value: proved, color: colors.passed }, { label: `${c.tool}: unproved`, value: total - proved, color: colors.failed }] : [];
    });
    add("Proof obligations", "Reported proof goals only; zero obligations is not proof of correctness.", goals);
    const resources = critics.flatMap((c) => ["binary_size_bytes", "binary_size_limit_bytes", "peak_heap_bytes", "heap_limit_bytes", "peak_stack_bytes", "stack_limit_bytes", "peak_total_bytes"].flatMap((key) => {
      const value = nonnegative(c.metrics?.[key]);
      if (value === null || (key.includes("limit") && value === 0)) return [];
      return [{ label: `${c.tool}: ${key.replace(/_/g, " ")}`, value, display: `${format(value)} B`, color: key.includes("limit") ? colors.unknown : colors.info }];
    }));
    add("Resource usage and limits", "Bytes reported by size/memory critics. Zero (disabled) memory limits are omitted.", resources);
    const attempts = Array.isArray(data.generation_attempts) ? data.generation_attempts : [];
    if (attempts.length) {
      add("Repair progress", "Passing critics across all iterations; regressions and missing evidence remain visible.", attempts.map((a, i) => {
        const s = summarize(a);
        return { label: attemptName(i), value: s.outcomes.passed, display: `${s.outcomes.passed} / ${s.critics.length}`, color: colors[s.overall] };
      }), iterationLine(attempts));
      const tools = [...new Set(attempts.flatMap((a) => (a.critics_results || []).map((c) => c.tool)))];
      if (tools.length) add("Iteration outcomes", "Green: passed; red: not verified; orange: timeout; purple: tool error; grey: skipped or unreported.", tools.flatMap((tool) => attempts.map((a, i) => {
        const c = (a.critics_results || []).find((c) => c.tool === tool);
        return { label: `${tool} · ${i ? `Repair ${i}` : "Original"}`, value: null, display: c ? label(status(c)) : "Not reported" };
      })), iterationOutcomes(attempts, tools));
      add("Attempt duration", "Generation plus evaluation wall-clock seconds for each attempt.", attempts.map((a, i) => ({ label: i ? `Repair ${i}` : "Original", value: nonnegative(a.total_elapsed_time_attempt) })));
      add("Iteration time breakdown", "", attempts.flatMap((a, i) => iterationTiming(a, tools).map((row) => ({
          label: `${attemptName(i)} · ${row.label}`, value: row.value,
        }))), criticTimingByIteration(attempts, tools));
      if (tools.length) {
        const cumulative = timingSeries(attempts, tools).map((tool, index) => {
          const checks = attempts.flatMap((a) => iterationTiming(a, tools).filter((r) => r.label === tool));
          const measured = checks.map((r) => r.value).filter((n) => n !== null);
          const value = measured.length ? measured.reduce((sum, n) => sum + n, 0) : null;
          return { label: tool, value, color: timingPalette[index % timingPalette.length], timingCoverage: `${measured.length}/${checks.length}`, display: value === null ? "Not reported" : `${format(value)} s` };
        });
        add("Critic time across iterations", "", cumulative, runtimePie(cumulative));
      }
    }
    return result;
  }

  function render(container, data, options = {}) {
    if (!container) return;
    const s = summarize(data);
    const cards = [
      ["Critic pass rate", s.critics.length ? `${format(s.outcomes.passed / s.critics.length * 100)}%` : "Not reported"],
      ["Failed / unknown", `${s.outcomes.failed} / ${s.outcomes.unknown}`],
      ["Tool errors / timeouts", `${s.outcomes.tool_error} / ${s.outcomes.timed_out}`],
      ["Skipped checks", s.outcomes.skipped],
      ["Findings", s.findings.length], ["Affected source lines", s.lines],
      ["Unlocated findings", s.findings.length - s.located.length],
      ["Measured critic time", s.criticSeconds === null ? "Not reported" : `${format(s.criticSeconds)} s`],
      ["Median critic time", s.median === null ? "Not reported" : `${format(s.median)} s`],
      ["Timing coverage", `${s.durations.length} / ${s.critics.length}`],
    ];
    const charts = figures(data, s).filter((figure) => (!options.titles || options.titles.includes(figure.title)) && figure.rows.length && figure.chart);
    const stats = options.showStats === false ? "" : `<div class="analytics-stats">${cards.map(([label, value]) => `<div><span>${escape(label)}</span><strong>${escape(value)}</strong></div>`).join("")}</div>`;
    container.innerHTML = `${stats}<div class="analytics-grid">${charts.map((f, i) => `<figure class="analytics-figure"><figcaption>${escape(options.owner ? `${options.owner} · ${f.title}` : f.title)}</figcaption>${options.showNotes !== false && f.note ? `<p>${escape(f.note)}</p>` : ""}${f.chart}<button type="button" data-chart="${i}">Download SVG</button><details><summary>View data (${f.rows.length})</summary><table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>${f.rows.map((r) => `<tr><td>${escape(r.label)}</td><td>${escape(r.display ?? format(r.value))}</td></tr>`).join("")}</tbody></table></details></figure>`).join("")}</div>`;
    container.querySelectorAll("[data-chart]").forEach((button) => button.addEventListener("click", () => {
      const figure = charts[Number(button.dataset.chart)];
      const url = URL.createObjectURL(new Blob([figure.chart], { type: "image/svg+xml" }));
      const link = document.createElement("a");
      link.href = url; link.download = `${figure.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.svg`;
      document.body.appendChild(link);
      link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    }));
  }
  const api = { numeric, duration, status, label, colors, summarize, figures, render };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Spec2CodeAnalytics = api;
})(typeof window === "undefined" ? globalThis : window);
