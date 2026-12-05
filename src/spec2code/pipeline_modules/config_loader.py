# pipeline_modules/config_loader.py
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from spec2code.pipeline_modules.experiment_parameters import format_prompt
from spec2code.core.generation_policy import prompt_instructions, resolve_policy, uses_acsl
from spec2code.pipeline_modules.critics.critics_runner import build_critics_from_names
from spec2code.workspace import WorkspacePaths, apply_project_defaults


REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKSPACE = WorkspacePaths.from_env(repo_root=REPO_ROOT)
OUTPUT_ROOT = _WORKSPACE.output
CASE_STUDIES_ROOT = _WORKSPACE.case_studies
GUI_TEMPLATES_DIR = (REPO_ROOT / "config" / "gui_templates").resolve()


def _abspath(base_dir: str, path: str) -> str:
    if os.path.isabs(path):
        return os.path.normpath(path)

    normalized = path.replace("\\", "/")
    local_candidate = os.path.normpath(os.path.join(base_dir, path))

    if normalized.startswith("case_studies/"):
        if os.path.exists(local_candidate):
            return local_candidate
        suffix = normalized.split("/", 1)[1]
        return os.path.normpath(str(CASE_STUDIES_ROOT / suffix))

    if normalized.startswith("output/"):
        try:
            if Path(base_dir).resolve() == GUI_TEMPLATES_DIR:
                suffix = normalized.split("/", 1)[1]
                return os.path.normpath(str(OUTPUT_ROOT / suffix))
        except Exception:
            pass

    return local_candidate


def _require_str(cfg: Dict[str, Any], key: str) -> str:
    v = cfg.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"Config error: '{key}' is missing or not a non-empty string.")
    return v.strip()


def _require_int(cfg: Dict[str, Any], key: str) -> int:
    v = cfg.get(key)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"Config error: '{key}' is missing or not an int.")
    return v


def _require_list_str(cfg: Dict[str, Any], key: str) -> List[str]:
    v = cfg.get(key)
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ValueError(f"Config error: '{key}' is missing or not a list of non-empty strings.")
    return [x.strip() for x in v]


def _require_dict_str_str(cfg: Dict[str, Any], key: str) -> Dict[str, str]:
    v = cfg.get(key)
    if not isinstance(v, dict):
        raise ValueError(f"Config error: '{key}' is missing or not an object/dict.")
    out: Dict[str, str] = {}
    for k, val in v.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f"Config error: '{key}' has a non-string/empty filename key.")
        if not isinstance(val, str):
            raise ValueError(f"Config error: '{key}[{k}]' description must be a string.")
        out[k.strip()] = val
    return out


def _optional_bool(cfg: Dict[str, Any], key: str, default: bool) -> bool:
    v = cfg.get(key, default)
    if not isinstance(v, bool):
        raise ValueError(f"Config error: '{key}' must be boolean if present.")
    return v


def _optional_float(cfg: Dict[str, Any], key: str, default: float) -> float:
    v = cfg.get(key, default)
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise ValueError(f"Config error: '{key}' must be a number if present.")
    return float(v)


def _optional_int(cfg: Dict[str, Any], key: str, default: int) -> int:
    v = cfg.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"Config error: '{key}' must be int if present.")
    return int(v)


def _optional_bool_or_false(cfg: Dict[str, Any], key: str) -> bool:
    v = cfg.get(key, False)
    if not isinstance(v, bool):
        raise ValueError(f"Config error: '{key}' must be boolean if present.")
    return v


def _optional_path(cfg: Dict[str, Any], key: str, base_dir: str) -> Optional[str]:
    v = cfg.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"Config error: '{key}' must be a non-empty string if present.")
    return _abspath(base_dir, v.strip())


def _optional_dict_str_any(cfg: Dict[str, Any], key: str, default: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    v = cfg.get(key, default if default is not None else {})
    if not isinstance(v, dict):
        raise ValueError(f"Config error: '{key}' must be an object/dict if present.")
    out: Dict[str, Any] = {}
    for k, val in v.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f"Config error: '{key}' has a non-string/empty key.")
        out[k.strip()] = val
    return out


def _require_file(path: str, label: str) -> None:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Config error: {label} not found: {path}")


def _require_dir(path: str, label: str) -> None:
    if not os.path.isdir(path):
        raise FileNotFoundError(f"Config error: {label} directory not found: {path}")


def _read_text_file(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _load_headers_from_manifest(headers_dir: str, manifest: Dict[str, str]) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for filename, provides in manifest.items():
        hdr_path = os.path.join(headers_dir, filename)
        _require_file(hdr_path, f"header '{filename}' (from headers_manifest)")
        content = _read_text_file(hdr_path)
        items.append(
            {
                "filename": filename,
                "provides": provides or "",
                "content": content,
            }
        )
    return items


def _find_header_by_name(headers_items: List[Dict[str, str]], filename: str) -> Optional[Dict[str, str]]:
    for item in headers_items:
        if str(item.get("filename", "")) == filename:
            return item
    return None


def _pick_types_header_filename(headers_items: List[Dict[str, str]]) -> str:
    fns = [str(it.get("filename", "")) for it in headers_items]
    if "defined_types.h" in fns:
        return "defined_types.h"
    if "scania_types.h" in fns:
        return "scania_types.h"
    return fns[0] if fns else "defined_types.h"


@dataclass(frozen=True)
class PreparedCaseStudyInputs:
    input_natural_language_specification: str
    input_interface: str

    input_headers: List[Dict[str, str]]
    input_types_header_filename: str

    headers_dir: str

    @property
    def module_state_header_filename(self) -> Optional[str]:
        header = _find_header_by_name(self.input_headers, "module_state_and_constants.h")
        return str(header["filename"]) if header else None

    @property
    def module_state_header_content(self) -> Optional[str]:
        header = _find_header_by_name(self.input_headers, "module_state_and_constants.h")
        return str(header.get("content", "")) if header else None


@dataclass(frozen=True)
class PreparedConfig:
    raw_config: Dict[str, Any]
    base_dir: str

    name: str
    case_study: str
    selected_prompt_template: str
    llms_used: List[str]
    n_programs_generated: int
    max_generation_iterations: int
    output_folder: str
    natural_spec_path: str
    interface_path: str
    include_dirs: List[str]
    headers_dir: str
    headers_manifest: Dict[str, str]
    critics: List[str]
    temperature: float
    debug: bool
    timeout_s: int
    copy_headers_to_output: bool
    critic_context: Dict[str, Any]
    critic_options: Dict[str, Dict[str, Any]]

    # Loaded + prepared
    case_study_inputs: PreparedCaseStudyInputs
    filled_prompt: str
    critics_instances: List[Any]


def _validate_and_prepare_one(cfg: Dict[str, Any], base_dir: str, *, solvers: list) -> PreparedConfig:
    name = _require_str(cfg, "name")
    case_study = _require_str(cfg, "case_study")
    selected_prompt_template = _require_str(cfg, "selected_prompt_template")
    llms_used = _require_list_str(cfg, "llms_used")
    n_programs_generated = _require_int(cfg, "n_programs_generated")
    if n_programs_generated < 1:
        raise ValueError("Config error: 'n_programs_generated' must be >= 1.")

    max_generation_iterations = int(cfg.get("max_generation_iterations", 0))

    output_folder = _abspath(base_dir, _require_str(cfg, "output_folder"))

    include_dirs = [_abspath(base_dir, p) for p in _require_list_str(cfg, "include_dirs")]
    for p in include_dirs:
        _require_dir(p, "include_dirs entry")

    headers_dir = _abspath(base_dir, _require_str(cfg, "headers_dir"))
    _require_dir(headers_dir, "headers_dir")

    headers_manifest = _require_dict_str_str(cfg, "headers_manifest")

    critics = cfg.get("critics", ["compile"])
    if not isinstance(critics, list) or not all(isinstance(x, str) and x.strip() for x in critics):
        raise ValueError("Config error: 'critics' must be a list of non-empty strings if present.")
    critics = [x.strip() for x in critics]

    temperature = _optional_float(cfg, "temperature", 0.7)
    debug = _optional_bool(cfg, "debug", False)
    timeout_s = _optional_int(cfg, "timeout_s", 60)
    copy_headers_to_output = _optional_bool(cfg, "copy_headers_to_output", True)

    critic_context = _optional_dict_str_any(cfg, "critic_context", {})
    raw_critic_options = _optional_dict_str_any(cfg, "critic_options", {})
    critic_options: Dict[str, Dict[str, Any]] = {}
    for critic_name, options in raw_critic_options.items():
        if not isinstance(options, dict):
            raise ValueError(
                f"Config error: 'critic_options[{critic_name}]' must be an object/dict."
            )
        critic_options[critic_name] = dict(options)

    # Keep project-local VerNFR adapters independent of the caller's cwd.
    for critic_name in ("vernfr-control-flow", "vernfr-data-flow"):
        options = critic_options.get(critic_name, {})
        for key in ("script_path", "interface_path"):
            if key not in options:
                continue
            resolved = _optional_path(options, key, base_dir)
            if resolved is not None:
                value = options[key].replace("\\", "/")
                # Existing configs may use repository-relative tools/ paths.
                if value.startswith("tools/") and (REPO_ROOT / value).is_file():
                    resolved = str(REPO_ROOT / value)
                options[key] = resolved

    compile_opts = dict(critic_options.get("compile", {}))

    test_harness_path = _optional_path(cfg, "test_harness_path", base_dir)
    if not test_harness_path:
        raw_compile_harness = compile_opts.get("test_harness_path")
        if raw_compile_harness is not None:
            if not isinstance(raw_compile_harness, str) or not raw_compile_harness.strip():
                raise ValueError(
                    "Config error: 'critic_options[compile][test_harness_path]' "
                    "must be a non-empty string if present."
                )
            test_harness_path = _abspath(base_dir, raw_compile_harness.strip())
    if test_harness_path:
        _require_file(test_harness_path, "test_harness_path")
        compile_opts["test_harness_path"] = test_harness_path

    test_harness_source_name = cfg.get(
        "test_harness_source_name",
        compile_opts.get("test_harness_source_name"),
    )
    if test_harness_source_name is not None:
        if not isinstance(test_harness_source_name, str) or not test_harness_source_name.strip():
            raise ValueError("Config error: 'test_harness_source_name' must be a non-empty string if present.")
        compile_opts["test_harness_source_name"] = test_harness_source_name.strip()

    if compile_opts:
        critic_options["compile"] = compile_opts

    # Backward compatibility for legacy Frama-C specific keys.
    if "framac_wp_timeout_s" in cfg:
        framac_wp_timeout_s = _optional_int(cfg, "framac_wp_timeout_s", 2)
        framac_opts = dict(critic_options.get("framac-wp", {}))
        framac_opts.setdefault("wp_timeout", framac_wp_timeout_s)
        critic_options["framac-wp"] = framac_opts

    if "framac_wp_no_qed" in cfg:
        framac_wp_no_qed = _optional_bool(cfg, "framac_wp_no_qed", False)
        if framac_wp_no_qed:
            critic_context.setdefault("framac_wp_no_qed", True)

    if "framac_wp_no_split_switch" in cfg:
        framac_wp_no_split_switch = _optional_bool(cfg, "framac_wp_no_split_switch", False)
        if framac_wp_no_split_switch:
            critic_context.setdefault("framac_wp_no_split_switch", True)

    # Frama-C verification header can be provided directly in critic_options.
    framac_opts = dict(critic_options.get("framac-wp", {}))
    vht = framac_opts.get("verification_header_template_path")
    if vht is not None:
        if not isinstance(vht, str) or not vht.strip():
            raise ValueError(
                "Config error: 'critic_options[framac-wp][verification_header_template_path]' "
                "must be a non-empty string."
            )
        resolved_vht = _abspath(base_dir, vht.strip())
        _require_file(resolved_vht, "critic_options[framac-wp][verification_header_template_path]")
        framac_opts["verification_header_template_path"] = resolved_vht

    # Backward compatibility: map top-level verification_header_path into critic_options.
    legacy_verification_header_path = _optional_path(cfg, "verification_header_path", base_dir)
    if legacy_verification_header_path:
        _require_file(legacy_verification_header_path, "verification_header_path")
        framac_opts.setdefault("verification_header_template_path", legacy_verification_header_path)

    if framac_opts:
        critic_options["framac-wp"] = framac_opts


    # Required spec/interface paths (NO signature_path)
    natural_spec_path = _abspath(base_dir, _require_str(cfg, "natural_spec_path"))
    interface_path = _abspath(base_dir, _require_str(cfg, "interface_path"))

    _require_file(natural_spec_path, "natural_spec_path")
    _require_file(interface_path, "interface_path")

    # Headers: ONLY manifest ones; each must exist
    headers_items = _load_headers_from_manifest(headers_dir, headers_manifest)

    prepared_inputs = PreparedCaseStudyInputs(
        input_natural_language_specification=_read_text_file(natural_spec_path),
        input_interface=_read_text_file(interface_path),
        input_headers=headers_items,
        input_types_header_filename=_pick_types_header_filename(headers_items),
        headers_dir=headers_dir,
    )

    if not prepared_inputs.input_natural_language_specification.strip():
        raise ValueError(f"Config error: natural spec file is empty: {natural_spec_path}")
    if not prepared_inputs.input_interface.strip():
        raise ValueError(f"Config error: interface file is empty: {interface_path}")

    # Build prompt inputs dict for format_prompt
    prompt_inputs: Dict[str, Any] = {
        "input_natural_language_specification": prepared_inputs.input_natural_language_specification,
        "input_interface": prepared_inputs.input_interface,
        "input_headers": prepared_inputs.input_headers,
        "input_types_header_filename": prepared_inputs.input_types_header_filename,
    }
    if "generation_policy" in cfg:
        policy = resolve_policy(cfg["generation_policy"])
        if policy["loops"] != "forbid" and "no-loops" in critics:
            raise ValueError("The generation policy allows loops, but the no-loops critic is enabled.")
        if uses_acsl(policy):
            if "framac-wp" not in critics:
                raise ValueError("Generated ACSL requires the framac-wp critic.")
            inline_calls = framac_opts.get("inline-calls", framac_opts.get("inline_calls"))
            if inline_calls is not None and str(inline_calls).strip():
                raise ValueError("Generated ACSL requires Frama-C WP with inlining disabled.")
            framac_opts.update(rte=True, smoke_tests=True)
            critic_options["framac-wp"] = framac_opts
        verification_prompt_input = ""
        if policy["include_verification_header"]:
            template = framac_opts.get("verification_header_template_path")
            if not template:
                raise ValueError("Including the verification header in the prompt requires a verification header.")
            verification_prompt_input = "\n\nSupplied verification header (read-only reference):\n" + _read_text_file(template)
        if not policy["include_headers"]:
            prompt_inputs["input_headers"] = [
                {**header, "content": "(omitted)"} for header in prepared_inputs.input_headers
            ]
        filled_prompt = format_prompt(
            selected_prompt_template, prompt_inputs,
            generation_instructions=prompt_instructions(policy),
            verification_prompt_input=verification_prompt_input,
        )
        cfg = {**cfg, "generation_policy": policy}
    else:
        filled_prompt = format_prompt(selected_prompt_template, prompt_inputs)

    # Build critic instances now (plug & play)
    critics_instances = build_critics_from_names(
        names=critics,
        solvers=solvers,
        timeout=timeout_s,
        critic_options=critic_options,
    )

    return PreparedConfig(
        raw_config=cfg,
        base_dir=base_dir,
        name=name,
        case_study=case_study,
        selected_prompt_template=selected_prompt_template,
        llms_used=llms_used,
        n_programs_generated=n_programs_generated,
        max_generation_iterations=max_generation_iterations,
        output_folder=output_folder,
        natural_spec_path=natural_spec_path,
        interface_path=interface_path,
        include_dirs=include_dirs,
        headers_dir=headers_dir,
        headers_manifest=headers_manifest,
        critics=critics,
        temperature=temperature,
        debug=debug,
        timeout_s=timeout_s,
        copy_headers_to_output=copy_headers_to_output,
        critic_context=critic_context,
        critic_options=critic_options,
        case_study_inputs=prepared_inputs,
        filled_prompt=filled_prompt,
        critics_instances=critics_instances,
    )


def load_and_prepare_configs(config_path: str, *, solvers: list) -> List[PreparedConfig]:
    abs_config_path = os.path.abspath(config_path)
    base_dir = os.path.dirname(abs_config_path) or os.getcwd()

    with open(abs_config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError("Config error: top-level JSON must be a list of configs.")

    prepared: List[PreparedConfig] = []
    for i, cfg in enumerate(data):
        if not isinstance(cfg, dict):
            raise ValueError(f"Config error: item {i} must be an object/dict.")
        expanded = apply_project_defaults(
            cfg,
            base_dir=Path(base_dir),
            repo_root=REPO_ROOT,
        )
        prepared.append(_validate_and_prepare_one(expanded, base_dir, solvers=solvers))

    return prepared
