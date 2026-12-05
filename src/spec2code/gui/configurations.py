"""Config editor persistence. Saved files remain ordinary CLI JSON arrays."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import platform
import subprocess
import tempfile
import threading

from spec2code.core.generation_policy import resolve_policy
from spec2code.workspace import WorkspacePaths, apply_project_defaults, is_discovery_directory

_LOCK = threading.Lock()
PATH_FIELDS = {"project_dir", "output_folder", "natural_spec_path", "interface_path", "verification_header_path", "headers_dir", "test_harness_path"}
OPTION_PATHS = {"verification_header_template_path", "test_harness_path", "formal_c_path", "interface_path", "misra_rules_path", "script_path", "control_script_path", "data_script_path", "options_file", "results_root"}


def is_wsl():
    return os.name != "nt" and (bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")) or "microsoft" in platform.release().lower())


def server_path(value, *, wsl=None):
    """Accept Explorer's Copy as path as well as native server paths.

    wslpath honors custom drive mounts; guessing /mnt/c would not.
    Non-WSL Linux servers cannot infer arbitrary Docker/remote host mounts.
    """
    raw = str(value or "").strip()
    if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        raw = raw[1:-1]
    wsl = is_wsl() if wsl is None else wsl
    if (wsl or os.name != "nt") and PureWindowsPath(raw).is_absolute():
        if not wsl:
            raise ValueError("This is a Windows path but the server is not in WSL. Use its mounted Linux path, or import the folder/ZIP.")
        try:
            result = subprocess.run(["wslpath", "-u", raw], capture_output=True, text=True, check=True, timeout=3)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Could not translate the Windows path with wslpath. Use an accessible Linux path or import the folder/ZIP.") from exc
        raw = result.stdout.strip()
        if not raw.startswith("/"):
            raise ValueError("wslpath did not return an absolute Linux path.")
    return raw


def uploaded_matches(data, filename, *, repo_root, env, scan_limit=20000):
    """Match name AND JSON contents only inside configured input/config roots.

    Never select arbitrarily when identical files live in different directories.
    An incomplete bounded search also requires an explicit user choice.
    """
    name = str(filename or "").replace("\\", "/").split("/")[-1]
    if not name.lower().endswith(".json"):
        return [], True
    workspace = WorkspacePaths.from_env(repo_root=repo_root, env=env)
    roots = [repo_root / "config", repo_root / "input", repo_root / "case_studies", workspace.root / "configs", workspace.projects, workspace.input, workspace.case_studies]
    signature = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    visited, directories, count = set(), {}, 0
    for root in dict.fromkeys(path.resolve() for path in roots):
        if not root.is_dir():
            continue
        for folder, subdirs, files in os.walk(root, followlinks=False):
            subdirs[:] = sorted(part for part in subdirs if is_discovery_directory(Path(folder) / part))
            for leaf in sorted(files):
                count += 1
                if count > scan_limit:
                    return sorted(directories.values(), key=lambda item: item["directory"]), False
                if leaf.casefold() != name.casefold():
                    continue
                path = Path(folder) / leaf
                if path.is_symlink() or path.resolve() in visited:
                    continue
                visited.add(path.resolve())
                try:
                    if path.stat().st_size > 15 * 1024 * 1024:
                        continue
                    candidate = json.loads(path.read_text(encoding="utf-8-sig"))
                    if json.dumps(candidate, sort_keys=True, separators=(",", ":"), allow_nan=False) != signature:
                        continue
                except (OSError, ValueError):
                    continue
                directory = str(path.parent.resolve())
                directories[directory] = {"directory": directory, "path": str(path.resolve()), "label": f"{root.name}/{path.parent.relative_to(root).as_posix()}".rstrip("/.")}
    return sorted(directories.values(), key=lambda item: item["directory"]), True


def config_array(data):
    if not isinstance(data, list) or not data or not all(isinstance(item, dict) for item in data):
        raise ValueError("Configuration must be a non-empty JSON array of run objects.")
    for index, cfg in enumerate(data, 1):
        if "generation_policy" in cfg:
            try:
                resolve_policy(cfg["generation_policy"])
            except ValueError as exc:
                raise ValueError(f"Run {index}: {exc}") from exc
        for key in ("llms_used", "critics", "include_dirs"):
            if key in cfg and (not isinstance(cfg[key], list) or not all(isinstance(value, str) for value in cfg[key])):
                raise ValueError(f"Run {index}: {key} must be a list of strings.")
        for key in ("critic_options", "critic_context", "headers_manifest"):
            if key in cfg and not isinstance(cfg[key], dict):
                raise ValueError(f"Run {index}: {key} must be an object.")
        if any(not isinstance(value, dict) for value in cfg.get("critic_options", {}).values()):
            raise ValueError(f"Run {index}: each critic_options entry must be an object.")
        for key in ("temperature", "n_programs_generated", "max_generation_iterations"):
            if key in cfg and (isinstance(cfg[key], bool) or not isinstance(cfg[key], (float, int)) or not math.isfinite(cfg[key])):
                raise ValueError(f"Run {index}: {key} must be a finite number.")
    return copy.deepcopy(data)


def has_relative_paths(data):
    for cfg in data:
        paths = [cfg.get(key) for key in PATH_FIELDS] + list(cfg.get("include_dirs", []) or [])
        for options in (cfg.get("critic_options", {}), {"context": cfg.get("critic_context", {})}):
            if isinstance(options, dict):
                for opts in options.values():
                    if isinstance(opts, dict):
                        paths.extend(opts.get(key) for key in OPTION_PATHS)
        if any(isinstance(p, str) and p.strip() and not Path(p).is_absolute() and not PureWindowsPath(p).is_absolute() for p in paths):
            return True
    return False


def normalize(data, *, base_dir, repo_root, env, resolve):
    configs = config_array(data)
    def absolute(value):
        value = server_path(value)
        if os.name != "nt" and not Path(value).is_absolute():
            value = value.replace("\\", "/")
        if not Path(value).is_absolute() and not value.replace("\\", "/").startswith(("input/", "case_studies/", "output/", "tools/")):
            value = str(base_dir / value)
        return str(resolve(value, base_dir=base_dir, runtime_env=env))

    for cfg in configs:
        for key in PATH_FIELDS:
            if isinstance(cfg.get(key), str) and cfg[key].strip():
                cfg[key] = absolute(cfg[key])
        if isinstance(cfg.get("include_dirs"), list):
            cfg["include_dirs"] = [absolute(p) if isinstance(p, str) and p.strip() else p for p in cfg["include_dirs"]]
        for options in (cfg.get("critic_options", {}), {"context": cfg.get("critic_context", {})}):
            if isinstance(options, dict):
                for opts in options.values():
                    if isinstance(opts, dict):
                        for key in OPTION_PATHS:
                            if isinstance(opts.get(key), str) and opts[key].strip():
                                opts[key] = absolute(opts[key])
        if cfg.get("project") or cfg.get("project_dir"):
            cfg.update(apply_project_defaults(cfg, base_dir=base_dir, repo_root=repo_root, env=env))
    return configs


def config_root(repo_root, env):
    return WorkspacePaths.from_env(repo_root=repo_root, env=env).root / "configs"


def revision(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(configs, name, *, root, expected_revision=None):
    data = config_array(configs)
    if not isinstance(name, str):
        raise ValueError("Provide a configuration name.")
    name = name.removesuffix(".json")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name):
        raise ValueError("Config name must be 1–80 letters, numbers, '.', '_' or '-'.")
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.json"
    if path.is_symlink():
        raise ValueError("Cannot save through a symbolic link.")
    with _LOCK:
        if path.exists() and (not expected_revision or expected_revision != revision(path)):
            raise ValueError("This configuration already exists or changed. Reload it or choose another name with Save as.")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
                handle.write("\n")
            os.replace(temporary, path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
    return {"path": str(path.resolve()), "name": name, "revision": revision(path)}
