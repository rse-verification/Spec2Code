(function () {
  function optionInputId(prefix, criticName, key) {
    return `${prefix}-${criticName}-${key}`.replace(/[^a-zA-Z0-9_-]/g, "_");
  }

  function pickerExtForOptionKey(key) {
    const k = String(key || "").toLowerCase();
    if (k.includes("misra") && k.includes("rules")) return ".txt";
    if (k.includes("script")) return ".sh";
    if (k.includes("interface")) return ".is";
    if (k.includes("formal")) return ".h";
    return "";
  }

  function parseByType(def, rawValue, checkedValue) {
    const t = def.type;
    if (t === "bool") return !!checkedValue;
    if (t === "int") {
      const n = Number(rawValue);
      if (!Number.isFinite(n)) return null;
      return Math.trunc(n);
    }
    if (t === "float") {
      const n = Number(rawValue);
      if (!Number.isFinite(n)) return null;
      return n;
    }
    return String(rawValue || "").trim();
  }

  async function fetchCatalog() {
    const res = await fetch("/api/critics");
    const text = await res.text();
    let data = null;
    try {
      data = JSON.parse(text);
    } catch (e) {
      throw new Error(`Invalid critics catalog response (${res.status}): ${text.slice(0, 120)}`);
    }
    if (!res.ok) {
      throw new Error(data && data.error ? data.error : `Failed to load critics catalog (${res.status})`);
    }
    return Array.isArray(data.critics) ? data.critics : [];
  }

  function create(opts) {
    const container = opts.container;
    const idPrefix = opts.idPrefix || "opt";
    let criticDefs = [];
    const onChange = typeof opts.onChange === "function" ? opts.onChange : null;
    let api = null;
    let applying = false;
    let baseline = null;
    const touched = new Set();
    let addSelect;

    function refreshAvailableCritics() {
      if (!addSelect) return;
      const available = criticDefs.filter((critic) =>
        !container.querySelector(`input[data-critic-name="${critic.name}"]`)?.checked);
      addSelect.replaceChildren(new Option("Choose a critic…", ""),
        ...available.map((critic) => new Option(critic.label || critic.name, critic.name)));
      container.querySelector(".add-critic-button").disabled = !available.length;
    }

    function emitChange() {
      if (!onChange || !api || applying) return;
      try {
        onChange(api.collect());
      } catch (_err) {
        // noop
      }
    }

    function render() {
      container.innerHTML = "";
      const toolbar = document.createElement("div");
      toolbar.className = "critic-add-toolbar";
      const addButton = document.createElement("button");
      addButton.type = "button";
      addButton.className = "ghost-btn add-critic-button";
      addButton.textContent = "+";
      addButton.setAttribute("aria-label", "Add critic");
      addButton.setAttribute("aria-expanded", "false");
      addSelect = document.createElement("select");
      addSelect.setAttribute("aria-label", "Choose critic to add");
      addSelect.hidden = true;
      addButton.onclick = () => {
        addSelect.hidden = !addSelect.hidden;
        addButton.setAttribute("aria-expanded", String(!addSelect.hidden));
        if (!addSelect.hidden) addSelect.focus();
      };
      addSelect.onchange = () => {
        const checkbox = container.querySelector(`input[data-critic-name="${addSelect.value}"]`);
        if (!checkbox) return;
        checkbox.checked = true;
        checkbox.dispatchEvent(new Event("change"));
        addSelect.hidden = true;
        addButton.setAttribute("aria-expanded", "false");
        checkbox.closest(".critic-item").querySelector(".remove-critic-button").focus();
      };
      toolbar.append(addButton, addSelect);
      container.append(toolbar);
      criticDefs.forEach((critic) => {
        const item = document.createElement("div");
        item.className = "critic-item";
        item.dataset.critic = critic.name;

        const head = document.createElement("div");
        head.className = "critic-head";

        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.hidden = true;
        chk.dataset.criticName = critic.name;
        chk.checked = !!critic.default_enabled;

        const title = document.createElement("span");
        title.textContent = critic.label || critic.name;

        head.appendChild(chk);
        head.appendChild(title);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "remove-critic-button";
        remove.textContent = "×";
        remove.setAttribute("aria-label", `Remove ${critic.label || critic.name}`);
        remove.onclick = () => {
          chk.checked = false;
          chk.dispatchEvent(new Event("change"));
          addButton.focus();
        };
        head.appendChild(remove);
        item.appendChild(head);
        const purpose = {
          compile: "Builds and links the candidate with the test harness. Does not run tests.",
          "test-execution": "Runs the compiled test executable and checks its exit status. Does not compile code.",
        }[critic.name];
        if (purpose) {
          const description = document.createElement("p");
          description.className = "hint critic-purpose";
          description.textContent = purpose;
          item.append(description);
        }

        const optsWrap = document.createElement("div");
        optsWrap.className = "critic-options";
        const essential = new Set(critic.essential_options || ["timeout"]);
        const basicWrap = document.createElement("div");
        basicWrap.className = "critic-essential-options";
        const advanced = document.createElement("details");
        advanced.className = "critic-advanced";
        const advancedToggle = document.createElement("summary");
        advancedToggle.textContent = "More options";
        advanced.appendChild(advancedToggle);
        optsWrap.append(basicWrap, advanced);

        (critic.options || []).forEach((optDef) => {
          const row = document.createElement("div");
          row.className = "critic-options-row";

          const lab = document.createElement("label");
          const inputId = optionInputId(idPrefix, critic.name, optDef.key);
          lab.htmlFor = inputId;
          lab.textContent = optDef.label || optDef.key;
          if (optDef.key === "timeout" && critic.name === "compile") lab.textContent = "Compilation timeout (s)";
          if (optDef.key === "timeout" && critic.name === "test-execution") lab.textContent = "Test execution timeout (s)";

          let inp;
          if (optDef.type === "bool") {
            inp = document.createElement("input");
            inp.type = "checkbox";
            inp.checked = !!optDef.default;
          } else {
            inp = document.createElement("input");
            inp.type = optDef.type === "int" || optDef.type === "float" ? "number" : "text";
            if (optDef.type === "int") inp.step = "1";
            if (optDef.type === "float") inp.step = "any";
            inp.value = optDef.default === undefined || optDef.default === null ? "" : String(optDef.default);
            inp.autocomplete = "off";
            inp.autocorrect = "off";
            inp.autocapitalize = "off";
            inp.spellcheck = false;
          }
          inp.id = inputId;
          inp.dataset.optType = optDef.type || "string";
          inp.dataset.optKey = optDef.key;
          inp.addEventListener(optDef.type === "bool" ? "change" : "input", () => { touched.add(`${critic.name}:${optDef.key}`); emitChange(); });

          row.appendChild(lab);
          if (optDef.type === "path") {
            const wrap = document.createElement("div");
            wrap.className = "input-picker-row";
            wrap.appendChild(inp);

            const pickBtn = document.createElement("button");
            pickBtn.type = "button";
            pickBtn.className = "picker-btn";
            pickBtn.textContent = "Pick";
            pickBtn.dataset.pickerTarget = inputId;
            pickBtn.dataset.pickerKind = optDef.key === "results_root" ? "dir" : "file";
            pickBtn.dataset.pickerExt = optDef.ext || pickerExtForOptionKey(optDef.key);
            wrap.appendChild(pickBtn);

            row.appendChild(wrap);
          } else {
            row.appendChild(inp);
          }

          (optDef.required || essential.has(optDef.key) ? basicWrap : advanced).appendChild(row);
        });
        if (!advanced.querySelector(".critic-options-row")) advanced.remove();

        item.appendChild(optsWrap);

        const syncState = () => {
          item.hidden = !chk.checked;
          item.classList.toggle("disabled", !chk.checked);
          optsWrap.querySelectorAll("input,select,button").forEach((el) => {
            el.disabled = !chk.checked;
          });
          refreshAvailableCritics();
          emitChange();
        };
        chk.addEventListener("change", syncState);
        syncState();

        container.appendChild(item);
      });
      refreshAvailableCritics();
    }

    api = {
      async load() {
        criticDefs = await fetchCatalog();
        if (opts.pipeline) {
          criticDefs = criticDefs.flatMap((critic) => critic.name !== "vernfr" ? [critic] : ["control", "data"].map((kind) => ({
            ...critic, name: `vernfr-${kind}-flow`, label: `VerNFR ${kind} flow`,
            essential_options: ["interface_path", "timeout"],
            options: critic.options.filter((opt) => !["control_flow", "data_flow", "control_script_path", "data_script_path"].includes(opt.key)).concat([
              { ...critic.options.find((opt) => opt.key === `${kind}_script_path`), key: "script_path", label: "Runner script" },
            ]),
          })));
          // The verification header is edited once in Inputs. formal_c_path is
          // the standalone Verify-page alias, not a pipeline option.
          criticDefs = criticDefs.map((critic) => ({ ...critic, options: critic.options.filter((option) => option.key !== "formal_c_path") }));
        }
        render();
        emitChange();
      },
      apply(config) {
        applying = true;
        baseline = JSON.parse(JSON.stringify(config));
        touched.clear();
        criticDefs.forEach((critic) => {
          const checkbox = container.querySelector(`input[data-critic-name="${critic.name}"]`);
          checkbox.checked = (config.critics || []).includes(critic.name);
          critic.options.forEach((def) => api.setOption(critic.name, def.key,
            Object.prototype.hasOwnProperty.call(config.critic_options?.[critic.name] || {}, def.key) ? config.critic_options[critic.name][def.key] :
              opts.pipeline && def.key === "interface_path" ? config.interface_path || "" : def.default));
          checkbox.dispatchEvent(new Event("change"));
        });
        container.querySelector(".critic-unknown")?.remove();
        const unknown = (config.critics || []).filter((name) => !criticDefs.some((critic) => critic.name === name));
        if (unknown.length) { const note = document.createElement("p"); note.className = "hint critic-unknown"; note.textContent = `Additional configured critics: ${unknown.join(", ")}. Their options are retained in Advanced configuration.`; container.append(note); }
        applying = false;
      },
      setOption(criticName, key, value) {
        const input = document.getElementById(optionInputId(idPrefix, criticName, key));
        if (!input) return;
        if (input.type === "checkbox") input.checked = !!value;
        else input.value = value ?? "";
        if (!applying) { touched.add(`${criticName}:${key}`); emitChange(); }
      },
      collect() {
        const known = new Set(criticDefs.map((critic) => critic.name));
        const critics = (baseline?.critics || []).filter((name) => !known.has(name));
        const critic_options = JSON.parse(JSON.stringify(baseline?.critic_options || {}));

        criticDefs.forEach((critic) => {
          const chk = container.querySelector(`input[data-critic-name="${critic.name}"]`);
          if (!chk || !chk.checked) return;

          critics.push(critic.name);
          const opts = { ...(critic_options[critic.name] || {}) };
          (critic.options || []).forEach((optDef) => {
            if (baseline && (baseline.critics || []).includes(critic.name) && !touched.has(`${critic.name}:${optDef.key}`)) return;
            const input = document.getElementById(optionInputId(idPrefix, critic.name, optDef.key));
            if (!input) return;

            let parsed = null;
            if (optDef.type === "bool") {
              parsed = parseByType(optDef, null, input.checked);
            } else {
              const raw = input.value;
              if (!String(raw || "").trim()) { delete opts[optDef.key]; return; }
              parsed = parseByType(optDef, raw, false);
              if (parsed === null) return;
            }

            opts[optDef.key] = parsed;
          });
          if (Object.keys(opts).length > 0) critic_options[critic.name] = opts;
        });

        const ordered = baseline?.critics ? [
          ...baseline.critics.filter((name) => critics.includes(name)),
          ...critics.filter((name) => !baseline.critics.includes(name)),
        ] : critics;
        return { critics: ordered, critic_options };
      },
    };

    return api;
  }

  window.Spec2CodeCriticsUI = { create };
})();
