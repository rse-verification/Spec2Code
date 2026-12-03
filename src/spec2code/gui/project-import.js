window.Spec2CodeProjectImport = function ({ onImport, status }) {
  const el = (id) => document.getElementById(id);
  const filesApi = window.Spec2CodeFiles;
  let pending = [];
  async function imported(payload) {
    status("Importing project…", true);
    const data = await filesApi.json("/api/projects/import", payload);
    await onImport(data.project);
    status(`Imported project '${data.project.id}'.`, true);
  }
  async function review(input) {
    const files = [...input.files]; if (!files.length) return;
    if (files.length > 5000 || files.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) throw new Error("Choose at most 5000 files totaling 50 MB.");
    pending = files.map((file) => ({ file, path: file.webkitRelativePath ? file.webkitRelativePath.split("/").slice(1).join("/") : file.name }));
    const paths = pending.map((item) => item.path).sort();
    const manifestFile = pending.find((item) => item.path === "spec2code.project.json");
    const manifest = manifestFile ? JSON.parse(await manifestFile.file.text()) : {};
    const options = (id, choices, value, placeholder) => { el(id).replaceChildren(new Option(placeholder, ""), ...choices.map((path) => new Option(path === "." ? "Project root" : path, path))); el(id).value = choices.includes(value) ? value : ""; };
    const specs = paths.filter((path) => /\.(txt|md|rst)$/i.test(path));
    const interfaces = paths.filter((path) => /\.is$/i.test(path));
    const headers = paths.filter((path) => /\.h$/i.test(path));
    const dirs = new Set(["."]);
    paths.forEach((path) => { const parts = path.split("/"); parts.pop(); while (parts.length) { dirs.add(parts.join("/")); parts.pop(); } });
    options("importSpec", paths.filter((path) => path !== "spec2code.project.json"), manifest.spec || specs.find((path) => /(^|\/)(nlspec|spec|requirements)[^/]*\.(txt|md|rst)$/i.test(path)) || (specs.length === 1 ? specs[0] : ""), "Choose requirements");
    options("importInterface", interfaces, manifest.interface || (interfaces.length === 1 ? interfaces[0] : ""), "Choose interface");
    options("importHeaders", [...dirs].sort(), manifest.headers || (dirs.has("headers") ? "headers" : "."), "Choose headers directory");
    const verification = headers.filter((path) => /_ver\.h$/i.test(path));
    options("importVerification", headers, manifest.verification_header || (verification.length === 1 ? verification[0] : ""), "None");
    el("importProjectName").value = (files[0].webkitRelativePath?.split("/")[0] || interfaces[0]?.replace(/\.is$/, "") || "project").replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "") || "project";
    el("projectImportSummary").textContent = `${files.length} files. Relative paths and filenames are preserved.`;
    el("projectImportReview").classList.remove("hidden"); el("inputChooser").classList.remove("hidden"); input.value = "";
  }
  el("importProjectFolderBtn").onclick = () => el("projectFolderInput").click();
  el("importProjectFilesBtn").onclick = () => el("projectFilesInput").click();
  el("importProjectZipBtn").onclick = () => el("projectZipInput").click();
  for (const id of ["projectFolderInput", "projectFilesInput"]) el(id).onchange = () => review(el(id)).catch((error) => status(error.message, false));
  el("projectZipInput").onchange = async () => { try { const file = el("projectZipInput").files[0]; if (file) await imported({ filename: file.name, content_b64: await filesApi.base64(file) }); } catch (error) { status(error.message, false); } finally { el("projectZipInput").value = ""; } };
  el("cancelProjectImport").onclick = () => { pending = []; el("projectImportReview").classList.add("hidden"); };
  el("confirmProjectImport").onclick = async () => {
    el("confirmProjectImport").disabled = true;
    try {
      const selections = { spec: el("importSpec").value, interface: el("importInterface").value, headers: el("importHeaders").value, verification_header: el("importVerification").value };
      if (!selections.spec || !selections.interface || !selections.headers) throw new Error("Choose requirements, an interface and a headers directory.");
      const files = []; for (const item of pending) files.push({ path: item.path, content_b64: await filesApi.base64(item.file) });
      await imported({ project_name: el("importProjectName").value.trim(), files, selections });
      pending = []; el("projectImportReview").classList.add("hidden");
    } catch (error) { status(error.message, false); } finally { el("confirmProjectImport").disabled = false; }
  };
};
