/* Explicit server/browser/native choices, shared by the config editor. */
window.Spec2CodeFiles = {
  async json(url, payload) {
    const response = await fetch(url, payload === undefined ? { cache: "no-store" } : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await response.json();
    if (!response.ok || data.ok === false) { const error = new Error(data.error || `Request failed (${response.status})`); error.data = data; error.status = response.status; throw error; }
    return data;
  },
  async base64(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
    return btoa(binary);
  },
  download(name, data, type = "application/json") {
    const url = URL.createObjectURL(new Blob([typeof data === "string" ? data : JSON.stringify(data, null, 2)], { type }));
    const link = document.createElement("a"); link.href = url; link.download = name; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
};
(function () {
  const el = (id) => document.getElementById(id);
  let request = {};
  let sequence = 0;
  const close = () => { el("filePickerModal").classList.add("hidden"); el("filePickerModal").setAttribute("aria-hidden", "true"); };
  const error = (e) => { el("pickerList").textContent = e.message; };
  function picked(path) {
    const field = el(request.target);
    field.value = path; field.dispatchEvent(new Event("input", { bubbles: true })); close();
  }
  async function search() {
    const token = ++sequence;
    const params = new URLSearchParams({ kind: request.kind || "file", ext: request.ext || "", q: el("pickerSearch").value, limit: "300" });
    const data = await window.Spec2CodeFiles.json(`/api/files?${params}`);
    if (token !== sequence) return;
    el("pickerList").replaceChildren();
    for (const path of data.entries || []) { const button = document.createElement("button"); button.className = "picker-item"; button.textContent = path; button.type = "button"; button.onclick = () => picked(path); el("pickerList").append(button); }
    if (!data.entries?.length) el("pickerList").textContent = "No matching server paths.";
  }
  document.addEventListener("click", (event) => {
    const button = event.target.closest(".picker-btn"); if (!button) return;
    request = { target: button.dataset.pickerTarget, kind: button.dataset.pickerKind || "file", ext: button.dataset.pickerExt || "" };
    el("pickerUpload").hidden = request.kind !== "file"; el("pickerSearch").value = "";
    el("filePickerModal").classList.remove("hidden"); el("filePickerModal").setAttribute("aria-hidden", "false"); search().catch(error);
  });
  el("pickerSearch").oninput = () => search().catch(error);
  el("pickerClose").onclick = close;
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
  el("filePickerModal").onclick = (event) => { if (event.target === el("filePickerModal")) close(); };
  el("pickerNative").onclick = () => window.Spec2CodeFiles.json("/api/native-pick", request).then((data) => { if (data.path) picked(data.path); }).catch(error);
  el("pickerUpload").onclick = () => {
    const input = document.createElement("input"); input.type = "file"; input.accept = request.ext;
    input.onchange = async () => {
      try { const file = input.files[0]; if (!file) return; const data = await window.Spec2CodeFiles.json("/api/upload-picker-file", { filename: file.name, content_b64: await window.Spec2CodeFiles.base64(file) }); picked(data.path); } catch (e) { error(e); }
    };
    input.click();
  };
})();
