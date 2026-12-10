"use strict";
const el = (id) => document.getElementById(id);
const api = window.Spec2CodeFiles;
const clone = (value) => JSON.parse(JSON.stringify(value));
const fresh = () => ({ name: "new-run", case_study: "custom", selected_prompt_template: "zero-shot", llms_used: [], n_programs_generated: 1, max_generation_iterations: 1, temperature: 0.7, critics: ["compile"], critic_options: {}, headers_manifest: {}, include_dirs: [], output_folder: "output/test_runs/custom" });
let configs = [fresh()], active = 0, baseDir = "", saved = null, dirty = false, rawDirty = false, ready = false;
let modelPayload = { providers: [], all_models: [] }, projects = [], library = [], pendingUpload = null, uploadName = "", uploadFilename = "";
const criticsUi = window.Spec2CodeCriticsUI.create({ container: el("criticsCatalog"), idPrefix: "runner-opt", pipeline: true, onChange: () => { if (ready) changed(); } });

function status(text, ok = true) { el("status").textContent = text; el("status").className = `status ${ok ? "ok" : "err"}`; el("executionStatus").textContent = text; if (!ok && el("saveConfigDialog").open) el("saveConfigError").textContent = text; if (!ok && el("configBaseDialog").open) el("configBaseError").textContent = text; }
function setRunnerTab(name) {
  for (const tab of ["configuration", "execution"]) {
    const selected = name === tab;
    el(`${tab}Panel`).hidden = !selected;
    el(`${tab}Tab`).setAttribute("aria-selected", String(selected));
    el(`${tab}Tab`).tabIndex = selected ? 0 : -1;
  }
}
function setRunBusy(busy) {
  el("runBtn").disabled = busy;
  el("runBtn").setAttribute("aria-busy", String(busy));
  el("runButtonText").textContent = busy ? "Running…" : "Run pipeline";
  el("runSpinner").hidden = !busy;
  el("executionSpinner").hidden = !busy;
}
["configuration", "execution"].forEach((tab) => {
  el(`${tab}Tab`).onclick = () => setRunnerTab(tab);
  el(`${tab}Tab`).onkeydown = (event) => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const target = event.key === "Home" ? "configuration" : event.key === "End" ? "execution" : tab === "configuration" ? "execution" : "configuration";
      setRunnerTab(target); el(`${target}Tab`).focus();
    }
  };
});
el("expandLogBtn").onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await el("executionPanel").requestFullscreen();
  } catch (_) { status("Full screen is unavailable in this browser; the log remains expanded.", false); }
};
document.addEventListener("fullscreenchange", () => { el("expandLogBtn").textContent = document.fullscreenElement ? "Exit full screen" : "Full screen"; });
function identity() { el("configIdentity").textContent = `${saved?.name || "Unsaved configuration"}${dirty ? " · modified" : ""}`; }
function syncJson() { if (!rawDirty) el("configJson").value = JSON.stringify(configs, null, 2); identity(); }
function fieldNumber(id, fallback) { return el(id).value === "" ? fallback : Number(el(id).value); }
const generationFields = [...document.querySelectorAll("[data-generation-key]")];
const generationDefaults = Object.fromEntries(generationFields.map((field) => [
  field.dataset.generationKey, field.type === "checkbox" ? field.defaultChecked : field.value,
]));
function renderGenerationPolicy(policy) {
  const preset = policy ? policy.preset ?? "custom" : "";
  el("generationPreset").value = preset;
  el("generationCustom").hidden = preset !== "custom";
  el("generationPolicyHint").hidden = !preset;
  for (const field of generationFields) {
    const key = field.dataset.generationKey;
    const value = policy?.[key] ?? generationDefaults[key];
    if (field.type === "checkbox") field.checked = value;
    else field.value = value;
  }
}
function changeGenerationPolicy() {
  const cfg = configs[active];
  const preset = el("generationPreset").value;
  if (!preset) delete cfg.generation_policy;
  else if (preset === "custom") {
    cfg.generation_policy = { preset, ...Object.fromEntries(generationFields.map((field) => [
      field.dataset.generationKey, field.type === "checkbox" ? field.checked : field.value,
    ])) };
  } else cfg.generation_policy = { preset };
  renderGenerationPolicy(cfg.generation_policy);
  changed();
}
el("generationPreset").onchange = changeGenerationPolicy;
generationFields.forEach((field) => { field.onchange = changeGenerationPolicy; });
function commit() {
  const cfg = configs[active];
  document.querySelectorAll("[data-config-key]").forEach((field) => {
    const key = field.dataset.configKey;
    if (field.type === "number") cfg[key] = fieldNumber(field.id, key === "temperature" ? 0.7 : 1);
    else if (field.value.trim()) cfg[key] = field.value.trim();
    else delete cfg[key];
  });
  cfg.max_generation_iterations = fieldNumber("configRepairs", 0) + 1;
  cfg.include_dirs = el("configIncludeDirs").value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  const manifest = JSON.parse(el("configHeadersManifest").value || "{}");
  if (!manifest || typeof manifest !== "object" || Array.isArray(manifest)) throw new Error("Prompt headers must be a JSON object.");
  cfg.headers_manifest = manifest;
  Object.assign(cfg, criticsUi.collect());
}
function changed() { try { commit(); dirty = true; renderDefinitions(); syncJson(); } catch (error) { status(error.message, false); } }
function renderDefinitions() { el("runDefinition").replaceChildren(...configs.map((cfg, index) => new Option(cfg.name || `Run ${index + 1}`, String(index)))); el("runDefinition").value = String(active); el("runDefinitionCount").textContent = `${configs.length} run definition${configs.length === 1 ? "" : "s"}`; }
function renderEditor() {
  ready = false;
  const cfg = configs[active];
  document.querySelectorAll("[data-config-key]").forEach((field) => { field.value = cfg[field.dataset.configKey] ?? (field.dataset.configKey === "temperature" ? 0.7 : field.dataset.configKey === "n_programs_generated" ? 1 : ""); field.title = field.value; });
  el("configVerification").value = cfg.verification_header_path ?? cfg.critic_options?.["framac-wp"]?.verification_header_template_path ?? "";
  el("configRepairs").value = Math.max(1, Number(cfg.max_generation_iterations ?? 1)) - 1;
  renderGenerationPolicy(cfg.generation_policy);
  el("configIncludeDirs").value = (cfg.include_dirs || []).join("\n");
  el("configHeadersManifest").value = JSON.stringify(cfg.headers_manifest || {}, null, 2);
  criticsUi.apply({ ...cfg, critics: cfg.critics ?? ["compile"] });
  renderDefinitions(); renderModels(); syncJson(); ready = true;
}
function canReplace() { return !dirty && !rawDirty || window.confirm("Replace unsaved configuration changes?"); }
async function applyData(data, metadata = null) {
  configs = clone(data); active = 0; saved = metadata; dirty = false; rawDirty = false;
  renderEditor(); status("Configuration loaded. All run definitions and options are available.");
  if (configs[0].llms_used?.length) el("modelBrowser").open = false;
}
async function load(payload, metadata) {
  const data = await api.json("/api/configurations/load", payload);
  baseDir = data.base_dir;
  await applyData(data.configurations, metadata ? { ...metadata, path: data.path, revision: data.revision } : null);
  if (data.auto_base_resolved) status("Configuration loaded. Its directory was detected automatically.");
  pendingUpload = null; el("configBaseDialog").close(); el("configLibrary").classList.add("hidden");
}
async function loadLibrary() {
  const data = await api.json("/api/configurations"); library = data.configurations || [];
  baseDir ||= data.base_dir || "";
  el("savedConfigSelect").replaceChildren(new Option("Choose a saved config or template", ""), ...library.map((item, i) => new Option(`${item.name} · ${item.kind}`, String(i))));
}
function checkEditor() {
  if (rawDirty) throw new Error("Apply or discard the JSON edits before saving or running.");
  commit();
  for (const cfg of configs) {
    if (!Number.isInteger(cfg.n_programs_generated) || cfg.n_programs_generated < 1) throw new Error("Programs per model must be an integer of at least 1.");
    if (!Number.isInteger(cfg.max_generation_iterations) || cfg.max_generation_iterations < 1) throw new Error("Repair iterations must be a non-negative integer.");
    if (!Number.isFinite(cfg.temperature) || cfg.temperature < 0) throw new Error("Temperature must be a non-negative number.");
  }
}
async function canonical() { checkEditor(); return api.json("/api/configurations/load", { configurations: configs, base_dir: baseDir || undefined }); }
async function saveConfig(name, revision) {
  checkEditor();
  const data = await api.json("/api/configurations/save", { name, revision, configurations: configs, base_dir: baseDir || undefined });
  configs = data.configurations; saved = { name: data.name, path: data.path, revision: data.revision, kind: "saved" }; dirty = false;
  renderEditor(); await loadLibrary(); el("saveConfigDialog").close(); status(`Saved '${data.name}'.`);
}
function openSaveAs() { el("savedConfigName").value = saved?.name || configs[active].name || "configuration"; el("saveConfigError").textContent = ""; el("saveConfigDialog").showModal(); }
function action(handler) { return async (event) => { try { await handler(event); } catch (error) { status(error.message, false); } }; }

// Open the browser's OS file picker directly from the click gesture. In a
// Windows browser this is the Windows picker, even when the server is in WSL.
el("loadConfigBtn").onclick = () => { el("configLibrary").classList.add("hidden"); el("configFileInput").click(); };
el("savedConfigsBtn").onclick = action(async () => { el("configLibrary").classList.toggle("hidden"); await loadLibrary(); });
el("closeConfigLibrary").onclick = () => el("configLibrary").classList.add("hidden");
el("newConfigBtn").onclick = () => { if (canReplace()) applyData([fresh()]); };
el("loadSavedConfigBtn").onclick = action(async () => { const item = library[Number(el("savedConfigSelect").value)]; if (!el("savedConfigSelect").value || !item) throw new Error("Choose a configuration."); if (canReplace()) await load({ path: item.path }, item); });
el("loadPathConfigBtn").onclick = action(async () => { if (canReplace()) await load({ path: el("configPath").value }); });
el("configFileInput").onchange = action(async () => {
  try {
    const file = el("configFileInput").files[0]; if (!file || !canReplace()) return;
    uploadName = file.name.replace(/\.json$/i, "");
    uploadFilename = file.name;
    pendingUpload = JSON.parse(await file.text());
    try { await load({ configurations: pendingUpload, filename: uploadFilename }, { name: uploadName, kind: "upload" }); }
    catch (error) {
      if (!error.data?.needs_base_dir) throw error;
      el("configBaseDir").value = ""; el("configBaseError").textContent = "";
      const matches = error.data.base_candidates || [];
      el("configBaseChoices").hidden = !matches.length;
      el("configBaseSelect").replaceChildren(new Option("Choose a matching location", ""), ...matches.map((match) => new Option(match.label, match.directory)));
      el("configBaseGuidance").textContent = matches.length ? "Choose the matching config location below, or paste its folder path." : "The config was not found in the server's input/workspace directories. Paste its Windows folder path; no /mnt/c conversion is needed.";
      el("configBaseDialog").showModal();
    }
  } finally { el("configFileInput").value = ""; }
});
el("configBaseSelect").onchange = () => { el("configBaseDir").value = el("configBaseSelect").value; };
el("confirmUploadedConfigBtn").onclick = action(async () => { if (!el("configBaseDir").value.trim()) throw new Error("Choose a matching location or paste the original config folder path."); await load({ configurations: pendingUpload, filename: uploadFilename, base_dir: el("configBaseDir").value }, { name: uploadName, kind: "upload" }); });
el("cancelUploadedConfigBtn").onclick = () => { pendingUpload = null; el("configBaseDialog").close(); };
el("saveConfigBtn").onclick = action(async () => { if (saved?.kind === "saved") await saveConfig(saved.name, saved.revision); else openSaveAs(); });
el("saveAsConfigBtn").onclick = openSaveAs;
el("saveConfigForm").onsubmit = action(async (event) => { event.preventDefault(); if (el("savedConfigName").reportValidity()) await saveConfig(el("savedConfigName").value.trim()); });
el("cancelSaveConfig").onclick = () => el("saveConfigDialog").close();
el("downloadConfigBtn").onclick = action(async () => { const data = await canonical(); api.download(`${saved?.name || configs[active].name || "configuration"}.json`, data.configurations); });
el("runDefinition").onchange = action(() => { if (rawDirty) { el("runDefinition").value = String(active); throw new Error("Apply the JSON edits before changing run definitions."); } commit(); active = Number(el("runDefinition").value); renderEditor(); });
document.querySelectorAll("[data-config-key],#configRepairs,#configIncludeDirs,#configHeadersManifest").forEach((field) => field.addEventListener("input", () => {
  if (field.id === "configVerification" && configs[active].critic_options?.["framac-wp"]?.verification_header_template_path) {
    if (field.value.trim()) configs[active].critic_options["framac-wp"].verification_header_template_path = field.value.trim();
    else delete configs[active].critic_options["framac-wp"].verification_header_template_path;
    criticsUi.apply(configs[active]);
  }
  if (ready) changed();
}));
el("configJson").oninput = () => { rawDirty = true; dirty = true; identity(); };
el("applyJsonBtn").onclick = action(async () => { const data = await api.json("/api/configurations/load", { configurations: JSON.parse(el("configJson").value), base_dir: baseDir || undefined }); const previous = saved; await applyData(data.configurations, previous); dirty = true; identity(); status("JSON edits applied."); });

function modelLabel(name) { if (!name.startsWith("bedrock-profile/arn:")) return name; const parts = name.slice("bedrock-profile/".length).split(":"); return `Bedrock ${parts[3]} · ${name.split("/").at(-1)}`; }
function renderModels() {
  const selected = new Set(configs[active].llms_used || []);
  const available = new Set();
  el("modelsSelect").replaceChildren();
  const previous = el("modelProviderFilter").value;
  const groups = modelPayload.providers || [];
  el("modelProviderFilter").replaceChildren(new Option("All providers", ""), ...groups.map((g) => new Option(g.label || g.id, g.id)));
  if (groups.some((g) => g.id === previous)) el("modelProviderFilter").value = previous;
  for (const group of groups) {
    const fieldset = document.createElement("fieldset"); fieldset.dataset.providerId = group.id; fieldset.dataset.provider = `${group.label} ${group.id}`.toLowerCase();
    const legend = document.createElement("legend"); legend.textContent = group.label; fieldset.append(legend);
    for (const model of group.models || []) {
      const name = typeof model === "string" ? model : model.name;
      if (model.ready !== false) available.add(name);
      const row = document.createElement("label"); row.className = "model-choice"; row.dataset.model = name.toLowerCase();
      const input = document.createElement("input"); input.type = "checkbox"; input.value = name; input.checked = selected.has(name); input.disabled = model.ready === false;
      const text = document.createElement("span"); text.textContent = modelLabel(name); text.title = model.reason || name;
      input.onchange = () => { const values = new Set(configs[active].llms_used || []); input.checked ? values.add(name) : values.delete(name); configs[active].llms_used = [...values]; dirty = true; renderModels(); syncJson(); };
      row.append(input, text); fieldset.append(row);
    }
    if (!group.models?.length) { const note = document.createElement("p"); note.className = "hint"; note.textContent = group.message || "No models discovered."; const link = document.createElement("a"); link.href = `/settings#provider-${group.id}`; link.textContent = " Configure provider"; note.append(link); fieldset.append(note); }
    el("modelsSelect").append(fieldset);
  }
  el("selectedModelChips").replaceChildren();
  for (const name of selected) {
    const chip = document.createElement("span"); chip.className = `model-chip ${available.has(name) ? "" : "unavailable"}`;
    const text = document.createElement("span"); text.textContent = `${modelLabel(name)}${available.has(name) ? "" : " · unavailable"}`;
    const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "×"; remove.setAttribute("aria-label", `Remove ${name}`);
    remove.onclick = () => { configs[active].llms_used = [...selected].filter((value) => value !== name); dirty = true; renderModels(); syncJson(); };
    chip.append(text, remove); el("selectedModelChips").append(chip);
  }
  el("selectedModelChips").hidden = !selected.size;
  el("modelsNote").textContent = modelPayload.note || ""; filterModels();
}
function filterModels() {
  const query = el("modelSearch").value.trim().toLowerCase(), provider = el("modelProviderFilter").value;
  for (const group of el("modelsSelect").querySelectorAll("fieldset")) {
    group.querySelectorAll(".model-choice").forEach((row) => { row.hidden = !row.dataset.model.includes(query) && !group.dataset.provider.includes(query); });
    group.hidden = !!provider && provider !== group.dataset.providerId || (!group.querySelector(".model-choice:not([hidden])") && !!query && !group.dataset.provider.includes(query));
  }
}
async function loadModels(force = false) { el("modelsLoading").classList.remove("hidden"); try { modelPayload = await api.json(`/api/models${force ? "?force=1" : ""}`); renderModels(); } finally { el("modelsLoading").classList.add("hidden"); } }
el("addModelBtn").onclick = () => {
  el("modelBrowser").open = !el("modelBrowser").open;
  if (el("modelBrowser").open) el("modelSearch").focus();
};
el("modelBrowser").ontoggle = () => el("addModelBtn").setAttribute("aria-expanded", String(el("modelBrowser").open));
el("modelSearch").oninput = filterModels; el("modelProviderFilter").onchange = filterModels;
el("refreshModelsBtn").onclick = action(() => loadModels(true));

async function loadProjects(id = "") { const data = await api.json("/api/projects"); projects = data.projects || []; el("projectSelect").replaceChildren(new Option("Choose a project", ""), ...projects.map((p) => { const option = new Option(`${p.id}${p.ready ? "" : " (incomplete)"}`, p.id); option.disabled = !p.ready; return option; })); if (id) el("projectSelect").value = id; }
async function useProject(project) {
  if (rawDirty) throw new Error("Apply the JSON edits first.");
  commit(); const cfg = configs[active]; delete cfg.project; delete cfg.project_dir;
  Object.assign(cfg, { case_study: project.id, natural_spec_path: project.spec, interface_path: project.interface, headers_dir: project.headers, include_dirs: project.include_dirs, headers_manifest: project.prompt_headers });
  if (!cfg.output_folder) cfg.output_folder = `output/test_runs/${project.id}`;
  cfg.critic_options ||= {};
  if (project.verification_header) cfg.verification_header_path = project.verification_header; else delete cfg.verification_header_path;
  if (cfg.critic_options["framac-wp"]) delete cfg.critic_options["framac-wp"].verification_header_template_path;
  for (const name of ["vernfr-control-flow", "vernfr-data-flow"]) if (cfg.critic_options[name]) cfg.critic_options[name].interface_path = project.interface;
  dirty = true; renderEditor(); el("inputChooser").classList.add("hidden"); status(`Using input files from '${project.id}'.`);
}
el("chooseProjectBtn").onclick = action(async () => { el("inputChooser").classList.toggle("hidden"); await loadProjects(); });
el("refreshProjectsBtn").onclick = action(() => loadProjects());
el("applyProjectBtn").onclick = action(async () => { const project = projects.find((p) => p.id === el("projectSelect").value); if (!project?.ready) throw new Error("Choose a ready project."); await useProject(project); });
window.Spec2CodeProjectImport({ status, onImport: async (project) => { await loadProjects(project.id); await useProject(project); } });

const pendingRunKey = "spec2code.pendingRun";
let latestRunStatus = null;

function compactRunOutput(stdout) {
  const lines = [];
  let critic = null, passedTests = 0, failedTests = [];
  function summarizeTests() {
    const total = passedTests + failedTests.length;
    if (!total) return;
    const names = failedTests.slice(0, 3).join(", ");
    const more = failedTests.length > 3 ? ` (+${failedTests.length - 3} more)` : "";
    lines.push(`[test-execution] ${passedTests}/${total} reported cases passed.${names ? ` Failed: ${names}${more}.` : ""}`);
    passedTests = 0;
    failedTests = [];
  }

  for (const line of (stdout || "").split(/\r?\n/)) {
    const start = line.match(/^\[critics\] \d+\/\d+ start: (\S+)/);
    if (start || /^\[critics\] \d+\/\d+ done: /.test(line)) {
      summarizeTests();
      critic = start?.[1] || null;
      lines.push(line);
    } else if (critic === "test-execution" && line.startsWith("{")) {
      try {
        const test = JSON.parse(line);
        if (test.passed === true) passedTests++;
        if (test.passed === false) failedTests.push(typeof test.name === "string" ? test.name : "Unnamed case");
      } catch (_) { /* Partial or unstructured output remains in the full log. */ }
    } else if (!critic || /^\[framac-wp\] /.test(line)) {
      lines.push(line);
    }
  }
  summarizeTests();
  return lines.join("\n").trimEnd();
}

function renderRunLog() {
  if (!latestRunStatus) return;
  const { stdout, stderr } = latestRunStatus;
  const full = el("showFullRunLog").checked;
  const routineInfo = /^\[\d{2}:\d{2}:\d{2}\] INFO\b/;
  const errors = full ? stderr : (stderr || "").split(/\r?\n/).filter((line) => !routineInfo.test(line)).join("\n").trim();
  el("logBox").textContent = [full ? stdout : compactRunOutput(stdout), errors].filter(Boolean).join("\n\n") || "Running…";
  if (el("followLog")?.checked) el("executionLog").scrollTop = el("executionLog").scrollHeight;
}

el("showFullRunLog").onchange = renderRunLog;

async function monitorRun(job) {
  let failures = 0;
  setRunnerTab("execution");
  while (true) {
    let state;
    try {
      state = await api.json(`/api/run-status?run_id=${encodeURIComponent(job.run_id)}`);
    } catch (error) {
      // Retry only status GETs, never the POST which starts a paid model run.
      if (error.data && Number(error.status) < 500) {
        sessionStorage.removeItem(pendingRunKey);
        throw new Error(`Cannot resume this run: ${error.message}. The server may have restarted; inspect Results before starting another run.`);
      }
      failures++;
      status(`Connection to the local server interrupted. Reconnecting (${failures}/8)… The pipeline may still be running; do not start another run.`, false);
      if (failures >= 8) throw new Error("Monitoring disconnected; the pipeline may still be running. Refresh this page or click Run to reconnect to the same job. Check Results before starting another run.");
      await new Promise((resolve) => setTimeout(resolve, Math.min(1000 * 2 ** (failures - 1), 10000)));
      continue;
    }
    failures = 0;
    latestRunStatus = state;
    renderRunLog();
    if (state.done) {
      sessionStorage.removeItem(pendingRunKey);
      status(Number(state.returncode) === 0 ? "Run completed. Open results to inspect verification." : state.error || `Run failed (exit ${state.returncode}).`, Number(state.returncode) === 0);
      el("reportLink").classList.remove("hidden");
      return;
    }
    status("Running…");
    await new Promise((resolve) => setTimeout(resolve, 800));
  }
}
el("runBtn").onclick = action(async () => {
  setRunBusy(true);
  try {
    const pending = sessionStorage.getItem(pendingRunKey);
    if (pending) { await monitorRun(JSON.parse(pending)); return; }
    const data = await canonical(); configs = data.configurations; renderEditor();
    const selected = el("runScope").value === "all" ? configs : [configs[active]];
    const available = new Set(modelPayload.all_models || []);
    for (const cfg of selected) {
      if (!cfg.llms_used?.length) throw new Error(`Select at least one model for '${cfg.name}'.`);
      const missing = cfg.llms_used.filter((name) => !available.has(name));
      if (missing.length) throw new Error(`Unavailable models: ${missing.join(", ")}. Configure their provider or remove them.`);
    }
    latestRunStatus = null;
    el("reportLink").classList.add("hidden"); setRunnerTab("execution"); el("logBox").textContent = "Starting pipeline…"; status("Running…");
    const job = await api.json("/api/run-custom-start", { config_json: JSON.stringify(selected), base_dir: baseDir });
    sessionStorage.setItem(pendingRunKey, JSON.stringify(job));
    await monitorRun(job);
  } finally { setRunBusy(false); }
});

(async function init() {
  try {
    await Promise.all([criticsUi.load(), loadLibrary(), loadProjects(), loadModels()]);
    const snapshot = sessionStorage.getItem("spec2code.runAgain");
    if (snapshot) { await load({ configurations: JSON.parse(snapshot) }); sessionStorage.removeItem("spec2code.runAgain"); }
    else renderEditor();
    const pending = sessionStorage.getItem(pendingRunKey);
    if (pending) {
      setRunBusy(true);
      try { await monitorRun(JSON.parse(pending)); }
      finally { setRunBusy(false); }
    }
  } catch (error) { status(error.message, false); }
})();
