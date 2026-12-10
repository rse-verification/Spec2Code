from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from spec2code.pipeline_modules import llms
from spec2code.pipeline_modules.critics.critics_registry import (
    DEFAULT_VERNFR_CONTROL_SCRIPT,
    DEFAULT_VERNFR_DATA_SCRIPT,
    GUI_CRITICS_CATALOG,
)
from spec2code.pipeline_modules.critics.critics_runner import build_critics_from_names, run_critics_on_artifacts
from spec2code.gui.settings_store import SettingsStore
from spec2code.gui import configurations
from spec2code.gui.report import pipeline_report_samples
from spec2code.workspace import WorkspacePaths, discover_project, validate_project_id, is_discovery_directory

REPO_ROOT = Path(__file__).resolve().parents[3]
GUI_DIR = Path(__file__).resolve().parent
WORKSPACE = WorkspacePaths.from_env(repo_root=REPO_ROOT)
OUTPUT_ROOT = WORKSPACE.output
INPUT_ROOT_DEFAULT = WORKSPACE.input
CASE_STUDIES_ROOT_DEFAULT = WORKSPACE.case_studies
REPORTS_DIR = OUTPUT_ROOT / "reports"
GUI_TMP_DIR = OUTPUT_ROOT / "gui_tmp"
GUI_TEMPLATES_DIR = REPO_ROOT / "config" / "gui_templates"
MODELS_CACHE_FILE = GUI_TMP_DIR / "models_cache.json"

ALLOWED_RUNTIME_ENV_KEYS = {
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENROUTER_BASE_URL",
    "OPENAI_BASE_URL",
    "AWS_PROFILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "OLLAMA_API_KEY",
    "OLLAMA_BASE_URL",
    "VLLM_API_KEY",
    "VLLM_BASE_URL",
    "SPEC2CODE_INPUT_ROOT",
    "SPEC2CODE_CASE_STUDIES_ROOT",
    "SPEC2CODE_WORKSPACE_ROOT",
}

SETTINGS_STORE = SettingsStore()
_MODELS_CACHE_LOCK = threading.Lock()
_MODELS_CACHE: dict[str, Any] = {
    "by_key": {},
}
MODELS_CACHE_TTL_S = 60.0

_RUN_JOBS_LOCK = threading.Lock()
_RUN_JOBS: dict[str, dict[str, Any]] = {}
_NATIVE_IMPORT_LOCK = threading.Lock()
_NATIVE_IMPORT_PATHS: dict[str, tuple[Path, float]] = {}

TEST_MODELS = [
    "test-llm-shutdown",
]


def _settings_root(raw: str, default: Path) -> Path:
    path = Path(raw or str(default)).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def _current_input_root(runtime_env: dict[str, str] | None = None) -> Path:
    return _current_workspace(runtime_env).input


def _current_case_studies_root(runtime_env: dict[str, str] | None = None) -> Path:
    return _current_workspace(runtime_env).case_studies


def _current_workspace(runtime_env: dict[str, str] | None = None) -> WorkspacePaths:
    env = runtime_env or _effective_runtime_env()
    return WorkspacePaths.from_env(repo_root=REPO_ROOT, env=env)


def _parse_why3_solvers(output: str) -> list[str]:
    mapping = [
        ("Alt-Ergo", ["alt-ergo", "alt_ergo"]),
        ("CVC5", ["cvc5"]),
        ("CVC4", ["cvc4"]),
        ("Z3", ["z3"]),
        ("Vampire", ["vampire"]),
        ("Eprover", ["eprover", "e-prover"]),
        ("Coq", ["coq"]),
    ]
    found: list[str] = []
    seen: set[str] = set()
    text = (output or "").lower()
    for canonical, needles in mapping:
        if any(n in text for n in needles):
            if canonical not in seen:
                seen.add(canonical)
                found.append(canonical)
    return found


def _detect_why3_solvers() -> list[str]:
    commands = [
        ["why3", "config", "--list-provers"],
        ["why3", "--list-provers"],
    ]
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(REPO_ROOT),
                text=True,
                capture_output=True,
                check=False,
                timeout=3,
            )
            parsed = _parse_why3_solvers((proc.stdout or "") + "\n" + (proc.stderr or ""))
            if parsed:
                return parsed
        except Exception:
            continue
    return []


def _build_critics_catalog() -> tuple[list[dict[str, Any]], list[str]]:
    catalog = copy.deepcopy(GUI_CRITICS_CATALOG)
    detected = _detect_why3_solvers()
    default_solvers = ",".join(detected) if detected else "Alt-Ergo"

    for critic in catalog:
        if critic.get("name") != "framac-wp":
            continue
        for opt in critic.get("options", []):
            if opt.get("key") == "solvers":
                opt["default"] = default_solvers
                break
        break

    return catalog, detected


def _find_latest_sample_output(root: Path) -> Path | None:
    latest: Path | None = None
    latest_mtime = -1.0
    for dirpath, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories
                          if not name.startswith((".", "attempt_"))
                          and name not in {"node_modules", "__pycache__", "venv", "archive", "archives", "gui_tmp", "reports"}
                          and not (Path(dirpath) / name).is_symlink()]
        if "output.json" not in files:
            continue
        p = Path(dirpath) / "output.json"
        if not p.parent.name.startswith("sample_") or p.is_symlink():
            continue
        try:
            m = p.stat().st_mtime
            if m <= latest_mtime:
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            if not _is_sample_result(data):
                continue
        except (OSError, ValueError):
            continue
        if m > latest_mtime:
            latest_mtime = m
            latest = p
    return latest


def _is_sample_result(data: Any) -> bool:
    return isinstance(data, dict) and any(key in data for key in ("critics_results", "error", "code"))


def _latest_pipeline_result() -> dict[str, Any] | None:
    """Discover project-local outputs as well as the shared output directory."""
    workspace = _current_workspace()
    roots = [OUTPUT_ROOT, workspace.output, workspace.input, workspace.projects, workspace.case_studies]
    candidates: list[dict[str, Any]] = []
    searched: list[Path] = []
    for root in roots:
        root = root.resolve()
        if any(_is_safe_path_under(root, previous) for previous in searched):
            continue
        searched.append(root)
        path = _find_latest_sample_output(root)
        if path is None:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if _is_sample_result(data):
                candidates.append({"ok": True, "path": path,
                                    "mtime": path.stat().st_mtime, "data": data})
        except (OSError, ValueError):
            continue

    # Reports retain a snapshot for runs whose custom output lies outside the
    # discovery roots. This also survives GUI restarts and temporary configs.
    for directory in dict.fromkeys((REPORTS_DIR, workspace.reports)):
        try:
            snapshot = json.loads((directory / "latest-run.json").read_text(encoding="utf-8"))
            if isinstance(snapshot, dict) and _is_sample_result(snapshot.get("data")):
                mtime = snapshot.get("mtime")
                if isinstance(mtime, (int, float)) and 0 <= mtime < float("inf"):
                    candidate = {"ok": True, "path": Path(str(snapshot.get("path", ""))),
                                 "mtime": mtime, "data": snapshot["data"]}
                    if isinstance(snapshot.get("samples"), list) and snapshot["samples"]:
                        candidate["samples"] = snapshot["samples"]
                    candidates.append(candidate)
        except (OSError, ValueError):
            continue
    latest = max(candidates, key=lambda item: (item["mtime"], "samples" in item), default=None)
    if latest is not None:
        path = latest["path"]
        if "samples" not in latest and path.parent.name.startswith("sample_"):
            samples = pipeline_report_samples(path.parents[2], anchor=(path, latest["data"]))
            if samples:
                latest["samples"] = samples
        latest["path"] = _display_path(path)
    return latest


def _latest_verify_report_path() -> Path:
    return REPORTS_DIR / "latest-verify.json"


def _write_latest_verify_report(payload: dict[str, Any]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    p = _latest_verify_report_path()
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _resolve_runtime_path(
    path: str,
    *,
    base_dir: Path | None = None,
    runtime_env: dict[str, str] | None = None,
) -> Path:
    raw = configurations.server_path(path)
    if not raw:
        return Path("")

    if os.path.isabs(raw):
        return Path(os.path.normpath(raw)).resolve()

    normalized = raw.replace("\\", "/")

    if normalized.startswith("case_studies/"):
        repo_candidate = (REPO_ROOT / raw).resolve()
        if repo_candidate.exists():
            return repo_candidate
        suffix = normalized.split("/", 1)[1]
        return (_current_case_studies_root(runtime_env) / suffix).resolve()

    if normalized.startswith("output/"):
        repo_candidate = (REPO_ROOT / raw).resolve()
        if repo_candidate.exists():
            return repo_candidate
        suffix = normalized.split("/", 1)[1]
        return (OUTPUT_ROOT / suffix).resolve()

    if normalized.startswith("input/"):
        repo_candidate = (REPO_ROOT / raw).resolve()
        if repo_candidate.exists():
            return repo_candidate
        suffix = normalized.split("/", 1)[1]
        return (_current_input_root(runtime_env) / suffix).resolve()

    if base_dir is not None:
        is_gui_tmp_base = False
        try:
            base_dir.resolve().relative_to(GUI_TMP_DIR.resolve())
            is_gui_tmp_base = True
        except Exception:
            is_gui_tmp_base = False

        if is_gui_tmp_base:
            norm_slash = normalized.replace("\\", "/")
            if norm_slash.startswith("../case_studies/") or norm_slash.startswith("./case_studies/"):
                suffix = norm_slash.split("case_studies/", 1)[1]
                return (_current_case_studies_root(runtime_env) / suffix).resolve()
            if norm_slash.startswith("../output/") or norm_slash.startswith("./output/"):
                suffix = norm_slash.split("output/", 1)[1]
                return (OUTPUT_ROOT / suffix).resolve()
            if norm_slash.startswith("../input/") or norm_slash.startswith("./input/"):
                suffix = norm_slash.split("input/", 1)[1]
                return (_current_input_root(runtime_env) / suffix).resolve()

    if base_dir is not None and (
        normalized.startswith("../")
        or normalized.startswith("./")
        or normalized.startswith("..\\")
        or normalized.startswith(".\\")
    ):
        return (base_dir / raw).resolve()

    return (REPO_ROOT / raw).resolve()


def _display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(REPO_ROOT.resolve()).as_posix()
    except Exception:
        pass
    try:
        rel = resolved.relative_to(OUTPUT_ROOT.resolve()).as_posix()
        return f"<SPEC2CODE_OUTPUT_ROOT>/{rel}"
    except Exception:
        pass
    try:
        rel = resolved.relative_to(_current_input_root().resolve()).as_posix()
        return f"<SPEC2CODE_INPUT_ROOT>/{rel}"
    except Exception:
        pass
    try:
        rel = resolved.relative_to(_current_case_studies_root().resolve()).as_posix()
        return f"<SPEC2CODE_CASE_STUDIES_ROOT>/{rel}"
    except Exception:
        return str(resolved)


def _json_response(handler: BaseHTTPRequestHandler, payload: dict[str, Any], status: int = 200) -> None:
    body = json.dumps(payload).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return


def _text_response(handler: BaseHTTPRequestHandler, text: str, status: int = 200) -> None:
    body = text.encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return


def _native_pick_path(*, kind: str, ext: str = "") -> tuple[str | None, str | None, bool]:
    if os.name != "nt":
        return None, "Native picker is only supported on Windows.", False

    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        return None, f"Failed to import tkinter for native picker: {exc}", False

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass

        kind_norm = str(kind or "file").strip().lower()
        if kind_norm == "dir":
            chosen = filedialog.askdirectory(mustexist=True, title="Select folder")
        else:
            exts = [x.strip() for x in str(ext or "").split(",") if x.strip()]
            patterns: list[str] = []
            for e in exts:
                if e.startswith("."):
                    patterns.append(f"*{e}")
                elif e.startswith("*"):
                    patterns.append(e)
                else:
                    patterns.append(f"*.{e}")
            filetypes = []
            if patterns:
                filetypes.append(("Matching files", " ".join(patterns)))
            filetypes.append(("All files", "*.*"))
            chosen = filedialog.askopenfilename(title="Select file", filetypes=filetypes)

        if not chosen:
            return None, None, True
        return os.path.normpath(str(chosen)), None, False
    except Exception as exc:
        return None, f"Native picker failed: {exc}", False
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def _register_native_import_path(path: str) -> str:
    token = uuid.uuid4().hex
    now = time.time()
    with _NATIVE_IMPORT_LOCK:
        expired = [key for key, (_, created) in _NATIVE_IMPORT_PATHS.items() if now - created > 300]
        for key in expired:
            _NATIVE_IMPORT_PATHS.pop(key, None)
        _NATIVE_IMPORT_PATHS[token] = (Path(path).expanduser().resolve(), now)
    return token


def _consume_native_import_path(token: str) -> Path:
    with _NATIVE_IMPORT_LOCK:
        entry = _NATIVE_IMPORT_PATHS.pop(str(token or ""), None)
    if entry is None or time.time() - entry[1] > 300:
        raise ValueError("Folder selection expired. Select the project folder again.")
    return entry[0]


def _stage_uploaded_picker_file(*, filename: str, content_b64: str) -> tuple[str | None, str | None]:
    name = os.path.basename(str(filename or "").strip()) or "picked_file"
    try:
        raw = base64.b64decode(str(content_b64 or ""), validate=True)
    except Exception:
        return None, "Invalid base64 content."

    max_bytes = 10 * 1024 * 1024
    if len(raw) > max_bytes:
        return None, "Uploaded file too large (max 10 MB)."

    GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)
    uploads_dir = GUI_TMP_DIR / "picker_uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    stem, ext = os.path.splitext(name)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem) or "picked_file"
    safe_ext = re.sub(r"[^A-Za-z0-9.]", "", ext)[:16]
    # Keep the basename intact: interfaces and C #include directives depend on it.
    upload_dir = uploads_dir / uuid.uuid4().hex
    upload_dir.mkdir()
    out_path = upload_dir / f"{safe_stem}{safe_ext}"

    try:
        out_path.write_bytes(raw)
    except Exception as exc:
        return None, f"Failed to store uploaded file: {exc}"

    return str(out_path), None


def _list_managed_projects(runtime_env: dict[str, str] | None = None) -> list[dict[str, Any]]:
    workspace = _current_workspace(runtime_env)
    roots = [
        (workspace.projects, "managed"),
        (workspace.case_studies, "case-study"),
        (workspace.input, "input"),
    ]
    projects: dict[str, dict[str, Any]] = {}
    for root, source in roots:
        if not root.is_dir():
            continue
        for path in sorted(item for item in root.iterdir() if item.is_dir() and is_discovery_directory(item)):
            if path.name in projects:
                continue
            try:
                layout = discover_project(path)
                item = layout.as_dict()
                item["source"] = source
            except Exception as exc:
                item = {
                    "id": path.name,
                    "root": str(path.resolve()),
                    "ready": False,
                    "missing": [],
                    "error": str(exc),
                    "source": source,
                }
            projects[path.name] = item
    return [projects[key] for key in sorted(projects)]


def _safe_project_name(value: str, fallback: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        candidate = re.sub(r"[^A-Za-z0-9._-]+", "-", fallback).strip("-._") or "project"
    return validate_project_id(candidate)


def _validate_imported_project(path: Path, project_name: str) -> dict[str, Any]:
    layout = discover_project(path, project_name)
    if not layout.ready:
        raise ValueError(f"Imported project is incomplete: missing {', '.join(layout.missing)}.")
    return layout.as_dict()


def _import_project_folder(
    *,
    source_path: str,
    project_name: str = "",
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    source = Path(source_path).expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"Project folder not found: {source}")
    name = _safe_project_name(project_name, source.name)
    workspace = _current_workspace(runtime_env)
    workspace.ensure()
    destination = workspace.projects / name
    if destination.exists():
        raise FileExistsError(f"Project '{name}' already exists in the managed workspace.")
    try:
        workspace.projects.resolve().relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("Cannot import a folder that contains the managed projects directory.")
    file_count = 0
    total_size = 0
    for root, directories, files in os.walk(source, followlinks=False):
        root_path = Path(root)
        for directory in list(directories):
            if (root_path / directory).is_symlink():
                raise ValueError(f"Symbolic links are not allowed in imported projects: {root_path / directory}")
        for filename in files:
            path = root_path / filename
            if path.is_symlink():
                raise ValueError(f"Symbolic links are not allowed in imported projects: {path}")
            file_count += 1
            total_size += path.stat().st_size
            if file_count > 5000:
                raise ValueError("Project folder contains too many files (maximum 5000).")
            if total_size > 200 * 1024 * 1024:
                raise ValueError("Project folder is too large (maximum 200 MB).")
    with tempfile.TemporaryDirectory(prefix=".project-import-", dir=str(workspace.projects)) as temp_dir:
        staged = Path(temp_dir) / name
        shutil.copytree(source, staged)
        _validate_imported_project(staged, name)
        staged.rename(destination)
    project = discover_project(destination, name).as_dict()
    project["source"] = "managed"
    return project


def _import_project_zip(
    *,
    filename: str,
    content_b64: str,
    project_name: str = "",
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    try:
        raw = base64.b64decode(str(content_b64 or ""), validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 ZIP content.") from exc
    if len(raw) > 50 * 1024 * 1024:
        raise ValueError("Project ZIP is too large (maximum compressed size is 50 MB).")

    archive_name = Path(filename or "project.zip").stem
    name = _safe_project_name(project_name, archive_name)
    workspace = _current_workspace(runtime_env)
    workspace.ensure()
    destination = workspace.projects / name
    if destination.exists():
        raise FileExistsError(f"Project '{name}' already exists in the managed workspace.")

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if len(members) > 5000:
            raise ValueError("Project ZIP contains too many entries (maximum 5000).")
        if sum(member.file_size for member in members) > 200 * 1024 * 1024:
            raise ValueError("Project ZIP is too large after extraction (maximum 200 MB).")
        with tempfile.TemporaryDirectory(prefix=".project-import-", dir=str(workspace.projects)) as temp_dir:
            staging_root = Path(temp_dir)
            for member in members:
                normalized = member.filename.replace("\\", "/")
                parts = [part for part in normalized.split("/") if part not in {"", "."}]
                if not parts or ".." in parts or normalized.startswith("/"):
                    if not parts:
                        continue
                    raise ValueError(f"Unsafe path in project ZIP: {member.filename}")
                file_type = (member.external_attr >> 16) & 0o170000
                if file_type == 0o120000:
                    raise ValueError(f"Symbolic links are not allowed in project ZIPs: {member.filename}")
                target = staging_root.joinpath(*parts)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)

            entries = [entry for entry in staging_root.iterdir()]
            content_root = entries[0] if len(entries) == 1 and entries[0].is_dir() else staging_root
            _validate_imported_project(content_root, name)
            shutil.copytree(content_root, destination)

    project = discover_project(destination, name).as_dict()
    project["source"] = "managed"
    return project


def _import_project_files(
    *, files: Any, project_name: str, selections: Any = None,
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Import browser-selected files together, preserving relative include paths."""
    if not isinstance(files, list) or not files or len(files) > 5000:
        raise ValueError("Select between 1 and 5000 project files.")
    name = validate_project_id(project_name)
    workspace = _current_workspace(runtime_env)
    workspace.ensure()
    destination = workspace.projects / name
    if destination.exists():
        raise FileExistsError(f"Project '{name}' already exists in the managed workspace. Choose another name.")
    with tempfile.TemporaryDirectory(prefix=".project-upload-", dir=str(workspace.projects)) as temp_dir:
        staged = Path(temp_dir) / name
        staged.mkdir()
        total_size = 0
        seen: set[str] = set()
        for item in files:
            if not isinstance(item, dict):
                raise ValueError("Each file must have a relative path and base64 content.")
            path = str(item.get("path", "")).replace("\\", "/")
            parts = path.split("/")
            if not path or any(part in {"", ".", ".."} or ":" in part or "\x00" in part for part in parts):
                raise ValueError(f"Unsafe project file path: {path}")
            if path.casefold() in seen:
                raise ValueError(f"Duplicate project file: {path}")
            seen.add(path.casefold())
            try:
                raw = base64.b64decode(str(item.get("content_b64", "")), validate=True)
            except Exception as exc:
                raise ValueError(f"Invalid base64 content for {path}.") from exc
            total_size += len(raw)
            if total_size > 50 * 1024 * 1024:
                raise ValueError("Selected files are too large (maximum 50 MB).")
            target = staged.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        if selections is not None:
            if not isinstance(selections, dict):
                raise ValueError("File selections must be an object.")
            manifest_path = staged / "spec2code.project.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
            if not isinstance(manifest, dict):
                raise ValueError("Project manifest must be an object.")
            if "headers" in selections and selections["headers"] != manifest.get("headers", "headers"):
                # Old header-relative settings no longer describe the chosen directory.
                manifest.pop("prompt_headers", None)
                manifest.pop("include_dirs", None)
            for key in ("spec", "interface", "headers", "verification_header"):
                if key in selections:
                    manifest[key] = selections[key]
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _validate_imported_project(staged, name)
        staged.rename(destination)
    project = discover_project(destination, name).as_dict()
    project["source"] = "managed"
    return project


def _serve_file(handler: BaseHTTPRequestHandler, file_path: Path, content_type: str) -> None:
    if not file_path.is_file():
        _text_response(handler, "Not found", status=404)
        return

    data = file_path.read_bytes()
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return


def _list_templates() -> list[str]:
    out: set[str] = set()
    roots = [GUI_TEMPLATES_DIR]
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.glob("*.json")):
            try:
                out.add(p.relative_to(REPO_ROOT).as_posix())
            except Exception:
                continue
    return sorted(out)


def _list_models() -> list[str]:
    if str(os.getenv("SPEC2CODE_GUI_INCLUDE_TEST_MODELS", "")).strip() == "1":
        return list(TEST_MODELS)
    return []


def _default_gui_models() -> list[str]:
    return []


def _model_provider_id(name: str) -> str:
    if name in TEST_MODELS:
        return "mock"
    if "/" in name:
        prefix = name.split("/", 1)[0]
        if prefix in {"openai", "openrouter", "anthropic", "ollama", "vllm"}:
            return prefix
    if name.startswith(("bedrock/", "bedrock-profile/", "bedrock:")):
        return "aws_bedrock"

    providers, specs = llms.available_provider_specs()
    spec = specs.get(name, {})
    key_env = str(spec.get("key_env", ""))
    if key_env == "ANTHROPIC_API_KEY":
        return "anthropic"
    if key_env == "OPENAI_API_KEY":
        return "openai"
    if key_env == "OPENROUTER_API_KEY":
        return "openrouter"

    provider_name = str(spec.get("provider", ""))
    provider_spec = providers.get(provider_name, {}) if provider_name else {}
    provider_type = str(provider_spec.get("type", ""))
    if provider_type == "bedrock":
        return "aws_bedrock"
    if provider_type == "ollama" or "ollama" in provider_name.lower():
        return "ollama"
    if "vllm" in provider_name.lower() or "vllm" in name.lower():
        return "vllm"
    if str(provider_spec.get("api_key_env", "")) == "OPENAI_API_KEY":
        return "openai"
    if str(provider_spec.get("api_key_env", "")) == "OPENROUTER_API_KEY":
        return "openrouter"
    return provider_name or "other"


def _group_models(ready_models: list[str], unavailable: dict[str, str]) -> list[dict[str, Any]]:
    labels = {
        "openai": "OpenAI",
        "openrouter": "OpenRouter",
        "anthropic": "Anthropic",
        "aws_bedrock": "AWS Bedrock",
        "ollama": "Ollama",
        "vllm": "vLLM",
        "mock": "Test models",
        "other": "Other",
    }
    grouped: dict[str, list[dict[str, Any]]] = {}
    ready_set = set(ready_models)
    for name in sorted(ready_set | set(unavailable)):
        provider_id = _model_provider_id(name)
        grouped.setdefault(provider_id, []).append({
            "name": name,
            "ready": name in ready_set,
            "reason": unavailable.get(name),
        })

    order = ["openai", "openrouter", "anthropic", "aws_bedrock", "ollama", "vllm", "mock", "other"]
    provider_ids = sorted(grouped, key=lambda item: (order.index(item) if item in order else len(order), item))
    return [
        {"id": provider_id, "label": labels.get(provider_id, provider_id.replace("_", " ").title()), "models": grouped[provider_id]}
        for provider_id in provider_ids
    ]


def _invalidate_models_cache() -> None:
    with _MODELS_CACHE_LOCK:
        _MODELS_CACHE["by_key"] = {}
    try:
        MODELS_CACHE_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _models_cache_key(env: dict[str, str]) -> str:
    def fingerprint(name: str) -> str:
        value = str(env.get(name, ""))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""

    # Cache is memory-only; fingerprints isolate credentials without retaining them.
    relevant_env = {
        "AWS_PROFILE": str(env.get("AWS_PROFILE", "")),
        "AWS_REGION": str(env.get("AWS_REGION", "") or env.get("AWS_DEFAULT_REGION", "")),
        "ANTHROPIC_KEY": fingerprint("ANTHROPIC_API_KEY"),
        "OPENAI_KEY": fingerprint("OPENAI_API_KEY"),
        "OPENROUTER_KEY": fingerprint("OPENROUTER_API_KEY"),
        "OPENROUTER_BASE_URL": str(env.get("OPENROUTER_BASE_URL", "")),
        "OPENAI_BASE_URL": str(env.get("OPENAI_BASE_URL", "")),
        "AWS_ACCESS_KEY": fingerprint("AWS_ACCESS_KEY_ID"),
        "AWS_SECRET_KEY": fingerprint("AWS_SECRET_ACCESS_KEY"),
        "AWS_SESSION_TOKEN": fingerprint("AWS_SESSION_TOKEN"),
        "OLLAMA_BASE_URL": str(env.get("OLLAMA_BASE_URL", "")),
        "OLLAMA_KEY": fingerprint("OLLAMA_API_KEY"),
        "VLLM_BASE_URL": str(env.get("VLLM_BASE_URL", "")),
        "VLLM_KEY": fingerprint("VLLM_API_KEY"),
    }
    fetch_flag = str(os.getenv("SPEC2CODE_GUI_FETCH_BEDROCK", "1"))
    providers, specs = llms.available_provider_specs()
    for spec in providers.values():
        for key, value in spec.items():
            if key.endswith("_env") and isinstance(value, str):
                relevant_env[value] = fingerprint(value)
    config_hash = hashlib.sha256(json.dumps([providers, specs], sort_keys=True).encode()).hexdigest()
    return json.dumps({"env": relevant_env, "fetch_bedrock": fetch_flag, "config": config_hash}, sort_keys=True)


def _compute_models_payload(env: dict[str, str]) -> dict[str, Any]:
    default_models = _default_gui_models()
    discovered_models, notes = _discover_provider_models(env)
    configured, unavailable = _credential_ready_models(env)
    all_models = set(discovered_models) | set(configured)
    bedrock_models, bedrock_note = _list_bedrock_models(env, timeout_s=10)
    all_models.update(bedrock_models)

    for name in list(all_models):
        provider, separator, model_id = name.partition("/")
        reason = llms.generation_model_unavailable_reason(provider, model_id) if separator else None
        if reason:
            all_models.remove(name)
            unavailable[name] = reason

    if bedrock_models:
        notes.append(f"Detected {len(bedrock_models)} Bedrock model(s) from AWS.")
    if bedrock_note:
        notes.append(bedrock_note)

    groups = _group_models(sorted(all_models), unavailable)
    # Keep all supported providers visible even when discovery returned no models.
    # No fabricated model IDs: the empty state explains where to configure them.
    for provider_id, label in (("openai", "OpenAI"), ("openrouter", "OpenRouter"), ("anthropic", "Anthropic"), ("aws_bedrock", "AWS Bedrock"), ("ollama", "Ollama"), ("vllm", "vLLM")):
        if not any(group["id"] == provider_id for group in groups):
            key_name = {"openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(provider_id)
            message = "No models discovered. Check this provider in Settings, then refresh."
            if key_name and not env.get(key_name):
                message = "Add this provider's API key in Settings to discover models."
            elif provider_id in {"ollama", "vllm"}:
                message = "No models discovered. Check that the server is running, has a model loaded and its URL is configured in Settings."
            elif provider_id == "aws_bedrock":
                message = "No models discovered. Check the AWS profile/credentials, region and discovery details."
            groups.append({"id": provider_id, "label": label, "models": [], "message": message})
    provider_order = ["openai", "openrouter", "anthropic", "aws_bedrock", "ollama", "vllm", "mock", "other"]
    groups.sort(key=lambda group: (provider_order.index(group["id"]) if group["id"] in provider_order else len(provider_order), group["id"]))
    return {
        "models": default_models,
        "all_models": sorted(all_models),
        "providers": groups,
        "unavailable_models": unavailable,
        "note": " ".join(notes + ["Listed text-generation models are selectable; listing does not verify inference permissions or quota. Unsupported model types are disabled."]),
    }


def _models_payload_cached(env: dict[str, str], *, force_refresh: bool = False) -> dict[str, Any]:
    key = _models_cache_key(env)
    with _MODELS_CACHE_LOCK:
        by_key = dict(_MODELS_CACHE.get("by_key") or {})

    if not force_refresh:
        entry = by_key.get(key)
        if isinstance(entry, dict) and time.time() - float(entry.get("cached_at", 0.0)) < MODELS_CACHE_TTL_S:
            cached = dict(entry.get("payload") or {})
            note = str(cached.get("note") or "").strip()
            cached["note"] = (note + " ").strip() + "Model list served from cache."
            return cached

    payload = _compute_models_payload(env)
    by_key[key] = {"cached_at": time.time(), "payload": payload}
    with _MODELS_CACHE_LOCK:
        _MODELS_CACHE["by_key"] = by_key
    return dict(payload)


def _sanitize_env_overrides(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict):
        return {}
    out: dict[str, str] = {}
    for key, raw in payload.items():
        if key not in ALLOWED_RUNTIME_ENV_KEYS:
            continue
        val = str(raw).strip()
        if val:
            out[key] = val
    return out


def _validate_selected_models(model_names: list[str], runtime_env: dict[str, str] | None = None) -> str | None:
    payload = _models_payload_cached(runtime_env or _effective_runtime_env())
    available = set(payload.get("all_models") or [])
    unavailable = payload.get("unavailable_models") or {}
    invalid = [name for name in model_names if name not in available]
    if not invalid:
        return None
    details = [f"{name}: {unavailable.get(name, 'not configured or unknown')}" for name in invalid]
    return "Unavailable model selection. " + "; ".join(details)


def _effective_runtime_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("SPEC2CODE_WORKSPACE_ROOT", str(WORKSPACE.root))
    env.setdefault("SPEC2CODE_OUTPUT_ROOT", str(OUTPUT_ROOT))
    env.setdefault("SPEC2CODE_INPUT_ROOT", str(INPUT_ROOT_DEFAULT))
    env.setdefault("SPEC2CODE_CASE_STUDIES_ROOT", str(CASE_STUDIES_ROOT_DEFAULT))
    env = dict(SETTINGS_STORE.env_snapshot(env))
    if extra:
        env.update(extra)
    return env


_SETTINGS_NONSECRET_PATHS = {
    ("providers", "aws_bedrock", "profile"): "aws_profile",
    ("providers", "aws_bedrock", "region"): "aws_region",
    ("providers", "ollama", "base_url"): "ollama_base_url",
    ("providers", "vllm", "base_url"): "vllm_base_url",
}

_SETTINGS_SECRET_PATHS = {
    ("providers", "openai", "api_key"): "openai_api_key",
    ("providers", "openrouter", "api_key"): "openrouter_api_key",
    ("providers", "anthropic", "api_key"): "anthropic_api_key",
    ("providers", "aws_bedrock", "access_key_id"): "aws_access_key_id",
    ("providers", "aws_bedrock", "secret_access_key"): "aws_secret_access_key",
    ("providers", "aws_bedrock", "session_token"): "aws_session_token",
    ("providers", "ollama", "api_key"): "ollama_api_key",
    ("providers", "vllm", "api_key"): "vllm_api_key",
}


def _nested_value(payload: dict[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = payload
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _settings_updates(payload: dict[str, Any]) -> tuple[dict[str, str | None], dict[str, str], list[str]]:
    nonsecrets: dict[str, str | None] = {}
    secrets: dict[str, str] = {}
    clear_secrets: list[str] = []

    for path, setting_name in _SETTINGS_NONSECRET_PATHS.items():
        value = _nested_value(payload, path)
        if value is not None:
            nonsecrets[setting_name] = str(value).strip() or None

    for path, setting_name in _SETTINGS_SECRET_PATHS.items():
        provider_payload = _nested_value(payload, path[:-1])
        if not isinstance(provider_payload, dict):
            continue
        value = provider_payload.get(path[-1])
        if value is not None and str(value):
            secrets[setting_name] = str(value)
        if bool(provider_payload.get(f"clear_{path[-1]}", False)):
            clear_secrets.append(setting_name)

    return nonsecrets, secrets, clear_secrets


def _settings_api_payload() -> dict[str, Any]:
    values = SETTINGS_STORE.read()

    def value(name: str, default: str = "") -> str:
        item = values.get(name, {})
        raw = item.get("value") if isinstance(item, dict) else None
        return str(raw) if raw is not None else default

    def configured(name: str) -> bool:
        item = values.get(name, {})
        return bool(item.get("configured")) if isinstance(item, dict) else False

    def source(name: str) -> str:
        item = values.get(name, {})
        return str(item.get("source", "unset")) if isinstance(item, dict) else "unset"

    return {
        "providers": {
            "openai": {
                "ready": configured("openai_api_key"),
                "configured": configured("openai_api_key"),
                "configured_secrets": {"api_key": configured("openai_api_key")},
                "secret_sources": {"api_key": source("openai_api_key")},
            },
            "openrouter": {
                "ready": configured("openrouter_api_key"),
                "configured": configured("openrouter_api_key"),
                "configured_secrets": {"api_key": configured("openrouter_api_key")},
                "secret_sources": {"api_key": source("openrouter_api_key")},
            },
            "anthropic": {
                "ready": configured("anthropic_api_key"),
                "configured": configured("anthropic_api_key"),
                "configured_secrets": {"api_key": configured("anthropic_api_key")},
                "secret_sources": {"api_key": source("anthropic_api_key")},
            },
            "aws_bedrock": {
                "profile": value("aws_profile"),
                "region": value("aws_region", "eu-west-1"),
                "ready": bool(value("aws_profile")) or (
                    configured("aws_access_key_id") and configured("aws_secret_access_key")
                ),
                "configured": source("aws_profile") != "unset" or configured("aws_access_key_id"),
                "configured_secrets": {
                    "access_key_id": configured("aws_access_key_id"),
                    "secret_access_key": configured("aws_secret_access_key"),
                    "session_token": configured("aws_session_token"),
                },
            },
            "ollama": {
                "ready": True,
                "configured": source("ollama_base_url") != "unset" or configured("ollama_api_key"),
                "base_url": value("ollama_base_url", "http://localhost:11434/v1"),
                "configured_secrets": {"api_key": configured("ollama_api_key")},
            },
            "vllm": {
                "ready": True,
                "configured": source("vllm_base_url") != "unset" or configured("vllm_api_key"),
                "base_url": value("vllm_base_url", "http://localhost:8000/v1"),
                "configured_secrets": {"api_key": configured("vllm_api_key")},
            },
        },
    }


def _redact_error(exc: Exception, env: dict[str, str]) -> str:
    message = str(exc) or exc.__class__.__name__
    for key in ALLOWED_RUNTIME_ENV_KEYS:
        secret = str(env.get(key, ""))
        if secret and ("KEY" in key or "TOKEN" in key):
            message = message.replace(secret, "***")
    return message[:300]


def _model_ids(response: Any, *, text_only: bool = False) -> list[str]:
    # SDK pages iterate across subsequent pages; .data only exposes page one.
    items = response if callable(getattr(response, "has_next_page", None)) else getattr(response, "data", response)
    if isinstance(items, dict):
        items = items.get("data", [])
    try:
        iterator = iter(items)
    except TypeError:
        return []

    def accepts_text(item):
        if not text_only:
            return True
        data = item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else {})
        architecture = data.get("architecture") or {}
        # OpenRouter advertises modalities. An absent descriptor is left to the
        # existing name-based compatibility filter; no model version allowlist.
        return all(not architecture.get(key) or "text" in architecture[key] for key in ("input_modalities", "output_modalities"))

    return sorted({
        str((item.get("id") if isinstance(item, dict) else getattr(item, "id", "")) or "").strip()
        for item in iterator
        if (item.get("id") if isinstance(item, dict) else getattr(item, "id", None))
        and accepts_text(item)
    })


def _discover_provider_models(env: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return only IDs the configured providers enumerate successfully."""
    discovered: list[str] = []
    notes: list[str] = []

    def discover_openai_compatible(provider: str, base_url: str, api_key: str) -> None:
        try:
            client = llms.OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=10.0,
                max_retries=0,
            )
            discovered.extend(f"{provider}/{model_id}" for model_id in _model_ids(client.models.list(), text_only=provider == "openrouter"))
        except Exception as exc:
            notes.append(f"{provider} model discovery failed: {_redact_error(exc, env)}")

    openai_key = str(env.get("OPENAI_API_KEY", "")).strip()
    if openai_key:
        discover_openai_compatible("openai", str(env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"), openai_key)
    else:
        notes.append("OpenAI model discovery skipped: API key is not configured.")

    openrouter_key = str(env.get("OPENROUTER_API_KEY", "")).strip()
    if openrouter_key:
        discover_openai_compatible("openrouter", str(env.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"), openrouter_key)
    else:
        notes.append("OpenRouter model discovery skipped: API key is not configured.")

    anthropic_key = str(env.get("ANTHROPIC_API_KEY", "")).strip()
    if anthropic_key:
        try:
            from anthropic import Anthropic

            client = Anthropic(api_key=anthropic_key, timeout=10.0, max_retries=0)
            discovered.extend(f"anthropic/{model_id}" for model_id in _model_ids(client.models.list(limit=100)))
        except Exception as exc:
            notes.append(f"Anthropic model discovery failed: {_redact_error(exc, env)}")
    else:
        notes.append("Anthropic model discovery skipped: API key is not configured.")

    discover_openai_compatible(
        "ollama",
        llms.ollama_base_url(env.get("OLLAMA_BASE_URL")),
        str(env.get("OLLAMA_API_KEY") or "ollama"),
    )
    discover_openai_compatible(
        "vllm",
        str(env.get("VLLM_BASE_URL") or "http://localhost:8000/v1"),
        str(env.get("VLLM_API_KEY") or "not-required"),
    )
    discovered.extend(_list_models())
    return sorted(set(discovered)), notes


def _test_provider_connection(provider_id: str) -> dict[str, Any]:
    provider_id = str(provider_id or "").strip()
    env = _effective_runtime_env()

    try:
        if provider_id == "aws_bedrock":
            models, note = _list_bedrock_models(env, timeout_s=10)
            if not models:
                raise RuntimeError(note or "No Bedrock models were returned.")
            return {"ok": True, "message": f"Connected. Found {len(models)} Bedrock model(s)."}
        if provider_id in {"openai", "openrouter"}:
            prefix = "OPENAI" if provider_id == "openai" else "OPENROUTER"
            key = env.get(f"{prefix}_API_KEY")
            if not key:
                raise RuntimeError(f"{provider_id} API key is not configured.")
            client = llms.OpenAI(
                api_key=key,
                base_url=env.get(f"{prefix}_BASE_URL") or ("https://api.openai.com/v1" if provider_id == "openai" else "https://openrouter.ai/api/v1"),
                timeout=10.0,
                max_retries=0,
            )
            if provider_id == "openrouter":
                client.get("/key", cast_to=dict)  # /models is public; /key validates the saved key.
            else:
                client.models.list()
        elif provider_id == "anthropic":
            key = env.get("ANTHROPIC_API_KEY")
            if not key:
                raise RuntimeError("Anthropic API key is not configured.")
            from anthropic import Anthropic

            Anthropic(api_key=key, timeout=10.0, max_retries=0).models.list(limit=1)
        elif provider_id in {"ollama", "vllm"}:
            prefix = "OLLAMA" if provider_id == "ollama" else "VLLM"
            default_url = "http://localhost:11434/v1" if provider_id == "ollama" else "http://localhost:8000/v1"
            client = llms.OpenAI(
                api_key=env.get(f"{prefix}_API_KEY") or "not-required",
                base_url=llms.ollama_base_url(env.get("OLLAMA_BASE_URL")) if provider_id == "ollama" else (env.get(f"{prefix}_BASE_URL") or default_url),
                timeout=10.0,
                max_retries=0,
            )
            client.models.list()
        else:
            return {"ok": False, "error": f"Unknown provider: {provider_id}"}
    except Exception as exc:
        return {"ok": False, "error": _redact_error(exc, env)}
    return {"ok": True, "message": "Connection successful."}


def _has_aws_credentials(env: dict[str, str]) -> bool:
    if str(env.get("AWS_PROFILE", "")).strip():
        return True
    key = str(env.get("AWS_ACCESS_KEY_ID", "")).strip()
    secret = str(env.get("AWS_SECRET_ACCESS_KEY", "")).strip()
    return bool(key and secret)


def _provider_ready(provider_spec: dict[str, Any], env: dict[str, str]) -> tuple[bool, str | None]:
    p_type = str(provider_spec.get("type", "")).strip()
    if p_type == "ollama":
        return True, None
    if p_type == "bedrock":
        if not _has_aws_credentials(env):
            return False, "missing AWS credentials/profile"
        return True, None
    if p_type == "openai-compatible":
        api_key = provider_spec.get("api_key")
        if not api_key and provider_spec.get("api_key_env"):
            api_key = env.get(str(provider_spec["api_key_env"]))
        if not api_key:
            api_key = env.get("OPENAI_API_KEY")
        if not api_key:
            return False, "missing API key"
        return True, None
    return True, None


def _credential_ready_models(env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    available: list[str] = []
    unavailable: dict[str, str] = {}
    providers, specs = llms.available_provider_specs()

    for name in sorted(set(_list_models()) | set(specs)):
        if name in TEST_MODELS:
            available.append(name)
            continue
        if name.startswith("bedrock/"):
            continue

        spec = specs.get(name)
        if not isinstance(spec, dict):
            unavailable[name] = "model spec not found"
            continue

        if "provider" in spec:
            provider_name = str(spec["provider"])
            provider_spec = providers.get(provider_name)
            if not isinstance(provider_spec, dict):
                unavailable[name] = f"unknown provider: {provider_name}"
                continue
            ok, reason = _provider_ready(provider_spec, env)
            if not ok:
                unavailable[name] = reason or "provider not ready"
                continue
            available.append(name)
            continue

        model_type = str(spec.get("type", "llm"))
        if model_type == "llm":
            key_env = spec.get("key_env")
            if key_env and not str(env.get(str(key_env), "")).strip():
                unavailable[name] = f"missing {key_env}"
                continue
            available.append(name)
            continue

        if model_type == "bedrock":
            if not _has_aws_credentials(env):
                unavailable[name] = "missing AWS credentials/profile"
                continue
            available.append(name)
            continue

        available.append(name)

    return sorted(set(available)), unavailable


def _extract_bedrock_model_names(payload: dict[str, Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in payload.get("modelSummaries", []) or []:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("modelId") or "").strip()
        if not model_id:
            continue
        if item.get("outputModalities") and "TEXT" not in item["outputModalities"]:
            continue
        if item.get("inputModalities") and "TEXT" not in item["inputModalities"]:
            continue
        if item.get("inferenceTypesSupported") is not None and "ON_DEMAND" not in item["inferenceTypesSupported"]:
            continue
        if (item.get("modelLifecycle") or {}).get("status", "ACTIVE") != "ACTIVE":
            continue
        if llms.generation_model_unavailable_reason("bedrock", model_id):
            continue
        normalized = f"bedrock/{model_id}"
        if normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return sorted(out)


def _extract_bedrock_inference_profile_names(payload: dict[str, Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in payload.get("inferenceProfileSummaries", []) or []:
        if not isinstance(item, dict):
            continue
        if item.get("status", "ACTIVE") != "ACTIVE":
            continue
        if any(llms.generation_model_unavailable_reason("bedrock", str(model.get("modelArn", ""))) for model in item.get("models", []) if isinstance(model, dict)):
            continue
        profile_ref = str(item.get("inferenceProfileArn") or item.get("inferenceProfileId") or "").strip()
        if not profile_ref:
            continue
        if llms.generation_model_unavailable_reason("bedrock", profile_ref):
            continue
        normalized = f"bedrock-profile/{profile_ref}"
        if normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return sorted(out)


def _list_bedrock_models(env: dict[str, str], *, timeout_s: int | None = None) -> tuple[list[str], str | None]:
    fetch_enabled = str(os.getenv("SPEC2CODE_GUI_FETCH_BEDROCK", "1")).strip().lower() not in {"0", "false", "no"}
    if not fetch_enabled:
        return [], None

    try:
        import boto3  # lazy import to keep optional behavior

        region = env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or "eu-west-1"
        profile = env.get("AWS_PROFILE")
        session_kwargs: dict[str, Any] = {"region_name": region}
        if profile:
            session_kwargs["profile_name"] = profile
        else:
            access_key = env.get("AWS_ACCESS_KEY_ID")
            secret_key = env.get("AWS_SECRET_ACCESS_KEY")
            session_token = env.get("AWS_SESSION_TOKEN")
            if access_key and secret_key:
                session_kwargs["aws_access_key_id"] = access_key
                session_kwargs["aws_secret_access_key"] = secret_key
                if session_token:
                    session_kwargs["aws_session_token"] = session_token
        session = boto3.Session(**session_kwargs)
        client_kwargs: dict[str, Any] = {"region_name": region}
        if timeout_s is not None:
            from botocore.config import Config

            client_kwargs["config"] = Config(
                connect_timeout=timeout_s,
                read_timeout=timeout_s,
                retries={"max_attempts": 0},
            )
        client = session.client("bedrock", **client_kwargs)

        profile_payload: dict[str, Any] = {"inferenceProfileSummaries": []}
        notes = []
        try:
            next_token = None
            while True:
                kwargs: dict[str, Any] = {"nextToken": next_token} if next_token else {}
                resp_profiles = client.list_inference_profiles(**kwargs)
                profile_payload["inferenceProfileSummaries"].extend(resp_profiles.get("inferenceProfileSummaries", []) or [])
                next_token = resp_profiles.get("nextToken")
                if not next_token:
                    break
        except Exception as exc:
            notes.append(f"Bedrock profile discovery: {_redact_error(exc, env)}")

        names = _extract_bedrock_inference_profile_names(profile_payload)
        try:
            resp = client.list_foundation_models(byOutputModality="TEXT")
            # Raw IDs are offered only when on-demand invocation is supported.
            names.extend(_extract_bedrock_model_names(resp or {}))
        except Exception as exc:
            notes.append(f"Bedrock foundation model discovery: {_redact_error(exc, env)}")
        if not names:
            notes.append("No invokable Bedrock text models/profiles were listed in this region.")
        return sorted(set(names)), " ".join(notes) or None
    except Exception as exc:
        return [], f"Bedrock discovery failed: {_redact_error(exc, env)}"


def _is_safe_repo_path(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO_ROOT.resolve())
        return True
    except Exception:
        return False


def _is_safe_path_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _is_safe_runtime_path(path: Path, runtime_env: dict[str, str] | None = None) -> bool:
    return any(
        _is_safe_path_under(path, root)
        for root in (
            REPO_ROOT,
            OUTPUT_ROOT,
            _current_input_root(runtime_env),
            _current_case_studies_root(runtime_env),
            _current_workspace(runtime_env).root,
        )
    )


def _list_repo_entries(
    *,
    kind: str,
    query: str = "",
    exts: list[str] | None = None,
    limit: int = 200,
) -> list[str]:
    kind_norm = (kind or "file").strip().lower()
    if kind_norm not in {"file", "dir"}:
        kind_norm = "file"

    query_norm = (query or "").strip().lower()
    exts_norm = [e if e.startswith(".") else f".{e}" for e in (exts or []) if str(e).strip()]

    max_items = max(1, min(int(limit or 200), 1000))
    out: list[str] = []

    roots: list[tuple[Path, str]] = [
        (REPO_ROOT, ""),
        (_current_input_root(), "../spec2code_input/"),
    ]
    skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "output"}

    for base_root, display_prefix in roots:
        if not base_root.exists():
            continue
        for root, dirs, files in os.walk(base_root):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            root_path = Path(root)

            if kind_norm == "dir":
                rel = root_path.relative_to(base_root).as_posix() if root_path != base_root else "."
                if rel != ".":
                    shown = f"{display_prefix}{rel}" if display_prefix else rel
                    if (not query_norm) or (query_norm in shown.lower()):
                        out.append(shown)
                        if len(out) >= max_items:
                            break
                continue

            for name in files:
                p = root_path / name
                rel = p.relative_to(base_root).as_posix()
                shown = f"{display_prefix}{rel}" if display_prefix else rel
                if exts_norm and p.suffix not in exts_norm:
                    continue
                if query_norm and query_norm not in shown.lower():
                    continue
                out.append(shown)
                if len(out) >= max_items:
                    break
            if len(out) >= max_items:
                break
        if len(out) >= max_items:
            break

    out.sort()
    return out[:max_items]


def _template_input_errors(configs: list[dict[str, Any]]) -> list[str]:
    """Check resolved input paths before allocating a GUI pipeline job.

    This deliberately avoids model initialization and solver detection. Full
    configuration validation still runs in the pipeline subprocess.
    """
    errors = []
    for index, cfg in enumerate(configs, start=1):
        def check(raw, label, *, directory=False):
            if not isinstance(raw, str) or not raw.strip():
                return
            path = Path(raw)
            if not (path.is_dir() if directory else path.is_file()):
                errors.append(f"Run {index}: {label} not found: {raw}")

        for key in ("natural_spec_path", "interface_path", "verification_header_path", "test_harness_path"):
            check(cfg.get(key), key)
        check(cfg.get("headers_dir"), "headers_dir", directory=True)
        for path in cfg.get("include_dirs", []) if isinstance(cfg.get("include_dirs"), list) else []:
            check(path, "include directory", directory=True)
        manifest = cfg.get("headers_manifest")
        headers = cfg.get("headers_dir")
        if isinstance(manifest, dict) and isinstance(headers, str) and Path(headers).is_dir():
            for filename in manifest:
                check(str(Path(headers) / filename), "prompt header")
        options = cfg.get("critic_options")
        if isinstance(options, dict):
            for name, opts in options.items():
                if not isinstance(opts, dict):
                    continue
                for key in ("verification_header_template_path", "test_harness_path"):
                    check(opts.get(key), f"{name}.{key}")
    return errors


def _run_pipeline_from_template(
    payload: dict[str, Any],
    *,
    defer_execute: bool = False,
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    runtime_env = dict(runtime_env or _effective_runtime_env())
    template_rel = str(payload.get("template", "")).strip()
    if not template_rel:
        return {"ok": False, "error": "Missing 'template'."}

    template_path = _resolve_runtime_path(template_rel, base_dir=REPO_ROOT, runtime_env=runtime_env)
    if not _is_safe_runtime_path(template_path, runtime_env) or not template_path.is_file():
        return {"ok": False, "error": f"Invalid template path: {template_rel}"}

    raw_models = payload.get("models", [])
    if not isinstance(raw_models, list):
        return {"ok": False, "error": "'models' must be a list."}
    selected_models = [str(x).strip() for x in raw_models if str(x).strip()]

    manual_models_raw = str(payload.get("manual_models", "")).strip()
    if manual_models_raw:
        for x in manual_models_raw.split(","):
            m = x.strip()
            if m:
                selected_models.append(m)

    selected_models = sorted(set(selected_models))
    if not selected_models:
        return {"ok": False, "error": "Select at least one model."}
    model_error = _validate_selected_models(selected_models, runtime_env)
    if model_error:
        return {"ok": False, "error": model_error}

    try:
        n_programs = int(payload.get("n_programs_generated", 1))
        if n_programs < 1:
            raise ValueError
    except Exception:
        return {"ok": False, "error": "'n_programs_generated' must be an integer >= 1."}

    try:
        temperature = float(payload.get("temperature", 0.7))
    except Exception:
        return {"ok": False, "error": "'temperature' must be numeric."}

    try:
        repair_iterations = int(payload.get("repair_iterations", 0))
        if repair_iterations < 0:
            raise ValueError
    except Exception:
        return {"ok": False, "error": "'repair_iterations' must be an integer >= 0."}

    try:
        data = json.loads(template_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse template JSON: {exc}"}

    if not isinstance(data, list) or not data:
        return {"ok": False, "error": "Template config must be a non-empty JSON array."}

    template_base_dir = template_path.parent

    def abs_if_rel(p: str) -> str:
        p = str(p).strip()
        if not p:
            return p
        return os.path.normpath(str(_resolve_runtime_path(p, base_dir=template_base_dir, runtime_env=runtime_env)))

    for cfg in data:
        if not isinstance(cfg, dict):
            return {"ok": False, "error": "Each pipeline config must be a JSON object."}
        cfg["llms_used"] = selected_models
        cfg["n_programs_generated"] = n_programs
        cfg["temperature"] = temperature
        cfg["max_generation_iterations"] = repair_iterations + 1

        # Normalize common path fields against repo root so GUI templates can
        # live outside input/ without relative-path breakage.
        for key in [
            "output_folder",
            "natural_spec_path",
            "interface_path",
            "verification_header_path",
            "test_harness_path",
            "headers_dir",
        ]:
            if key in cfg and isinstance(cfg[key], str):
                cfg[key] = abs_if_rel(cfg[key])
        if isinstance(cfg.get("include_dirs"), list):
            cfg["include_dirs"] = [abs_if_rel(x) if isinstance(x, str) else x for x in cfg["include_dirs"]]

        # Normalize known critic option paths as well, so template-relative
        # paths (e.g. ../case_studies/...) keep working when GUI writes a temp config.
        crit_opts = cfg.get("critic_options")
        if isinstance(crit_opts, dict):
            path_keys = {
                "verification_header_template_path",
                "misra_rules_path",
                "formal_c_path",
                "interface_path",
                "control_script_path",
                "data_script_path",
                "script_path",
                "test_harness_path",
            }
            for _critic_name, opts in crit_opts.items():
                if not isinstance(opts, dict):
                    continue
                for k, v in list(opts.items()):
                    if k in path_keys and isinstance(v, str):
                        opts[k] = abs_if_rel(v)

    missing_inputs = _template_input_errors(data)
    if missing_inputs:
        return {
            "ok": False,
            "error": "Template input files are unavailable. "
                "Select/import an existing case study in Project Mode, or install the files referenced by this template.\n"
                + "\n".join(missing_inputs),
            "missing_inputs": missing_inputs,
        }

    tmp_path: Path
    GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix="spec2code-gui-",
        suffix=".json",
        delete=False,
        mode="w",
        encoding="utf-8",
        dir=str(GUI_TMP_DIR),
    ) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        tmp_path = Path(f.name)

    if defer_execute:
        return {"ok": True, "config_path": str(tmp_path)}

    try:
        return _run_pipeline_with_config_path(tmp_path, runtime_env=runtime_env)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _run_pipeline_with_config_path(
    config_path: Path,
    *,
    env_overrides: dict[str, str] | None = None,
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    env = dict(runtime_env or _effective_runtime_env(env_overrides))
    py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"src{os.pathsep}{py_path}" if py_path else "src"

    cmd = [
        sys.executable,
        "-m",
        "spec2code.cli.run_pipeline",
        "--config",
        str(config_path),
        "--no-open-report",
    ]

    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    report_rel = "reports/last-run.html"
    report_path = REPORTS_DIR / "last-run.html"

    warnings: list[str] = []
    noisy = "Error executing Why3 command"
    stdout_lines = [ln for ln in proc.stdout.splitlines()]
    filtered_stdout: list[str] = []
    for ln in stdout_lines:
        if noisy in ln:
            warnings.append("Why3 not found in PATH; proof-related checks may be limited.")
        else:
            filtered_stdout.append(ln)

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": "\n".join(filtered_stdout),
        "stderr": proc.stderr,
        "warnings": warnings,
        "report": report_rel if report_path.is_file() else None,
    }


def _start_pipeline_job(
    *,
    config_path: Path,
    env_overrides: dict[str, str] | None = None,
    runtime_env: dict[str, str] | None = None,
) -> str:
    run_id = uuid.uuid4().hex
    runtime_env = dict(runtime_env or _effective_runtime_env(env_overrides))
    with _RUN_JOBS_LOCK:
        _RUN_JOBS[run_id] = {
            "status": "running",
            "stdout": "",
            "stderr": "",
            "warnings": [],
            "returncode": None,
            "ok": False,
            "report": None,
            "error": None,
        }

    def _append(stream_key: str, text: str) -> None:
        if not text:
            return
        with _RUN_JOBS_LOCK:
            job = _RUN_JOBS.get(run_id)
            if job is None:
                return
            job[stream_key] = str(job.get(stream_key, "")) + text

    def _worker() -> None:
        env = dict(runtime_env)
        py_path = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"src{os.pathsep}{py_path}" if py_path else "src"
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "spec2code.cli.run_pipeline",
            "--config",
            str(config_path),
            "--no-open-report",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
            )

            def _reader(pipe, key: str) -> None:
                try:
                    if pipe is None:
                        return
                    for line in iter(pipe.readline, ""):
                        _append(key, line)
                finally:
                    try:
                        pipe.close()
                    except Exception:
                        pass

            t_out = threading.Thread(target=_reader, args=(proc.stdout, "stdout"), daemon=True)
            t_err = threading.Thread(target=_reader, args=(proc.stderr, "stderr"), daemon=True)
            t_out.start()
            t_err.start()
            proc.wait()
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)

            with _RUN_JOBS_LOCK:
                job = _RUN_JOBS.get(run_id)
                if job is None:
                    return
                warnings: list[str] = []
                filtered_stdout: list[str] = []
                for ln in str(job.get("stdout", "")).splitlines():
                    if "Error executing Why3 command" in ln:
                        warnings.append("Why3 not found in PATH; proof-related checks may be limited.")
                    else:
                        filtered_stdout.append(ln)
                report_rel = "reports/last-run.html"
                report_path = REPORTS_DIR / "last-run.html"
                job["status"] = "done"
                job["returncode"] = int(proc.returncode)
                job["ok"] = proc.returncode == 0
                job["stdout"] = "\n".join(filtered_stdout)
                job["warnings"] = warnings
                job["report"] = report_rel if report_path.is_file() else None
        except Exception as exc:
            with _RUN_JOBS_LOCK:
                job = _RUN_JOBS.get(run_id)
                if job is not None:
                    job["status"] = "done"
                    job["ok"] = False
                    job["error"] = str(exc)
        finally:
            try:
                config_path.unlink(missing_ok=True)
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True).start()
    return run_id


def _run_job_status(run_id: str) -> dict[str, Any]:
    with _RUN_JOBS_LOCK:
        job = _RUN_JOBS.get(run_id)
        if job is None:
            return {"ok": False, "error": "Unknown run id."}
        return {
            "ok": True,
            "run_id": run_id,
            "status": job.get("status", "done"),
            "done": job.get("status") == "done",
            "stdout": job.get("stdout", ""),
            "stderr": job.get("stderr", ""),
            "warnings": list(job.get("warnings", [])),
            "returncode": job.get("returncode"),
            "report": job.get("report"),
            "error": job.get("error"),
        }


def _run_pipeline_from_custom(
    payload: dict[str, Any],
    *,
    defer_execute: bool = False,
    runtime_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    runtime_env = dict(runtime_env or _effective_runtime_env())
    config_text = str(payload.get("config_json", ""))
    if not config_text.strip():
        return {"ok": False, "error": "Missing 'config_json'."}

    try:
        data = json.loads(config_text)
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON: {exc}"}

    if not isinstance(data, list) or not data:
        return {"ok": False, "error": "Config JSON must be a non-empty array."}

    try:
        base = _resolve_runtime_path(str(payload.get("base_dir") or REPO_ROOT), runtime_env=runtime_env)
        data = configurations.normalize(data, base_dir=base, repo_root=REPO_ROOT, env=runtime_env, resolve=_resolve_runtime_path)
    except (ValueError, TypeError, OSError) as exc:
        return {"ok": False, "error": f"Invalid config paths: {exc}"}

    for index, cfg in enumerate(data, 1):
        missing = [key for key in ("name", "case_study", "selected_prompt_template", "natural_spec_path", "interface_path", "headers_dir", "output_folder") if not isinstance(cfg.get(key), str) or not cfg[key].strip()]
        if missing:
            return {"ok": False, "error": f"Run {index}: complete these configuration fields before running: {', '.join(missing)}."}
    input_errors = _template_input_errors(data)
    if input_errors:
        return {"ok": False, "error": "Configuration input files are unavailable:\n" + "\n".join(input_errors)}

    # Paths are already canonicalized by the same service used for load/save.
    for cfg in data:
        if not isinstance(cfg, dict):
            return {"ok": False, "error": "Each config item must be an object."}
        raw_models = cfg.get("llms_used", [])
        if not isinstance(raw_models, list) or not raw_models:
            return {"ok": False, "error": "Each config must select at least one model."}
        model_names = [str(name).strip() for name in raw_models if str(name).strip()]
        model_error = _validate_selected_models(model_names, runtime_env)
        if model_error:
            return {"ok": False, "error": model_error}

    GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.NamedTemporaryFile(
        prefix="spec2code-gui-custom-",
        suffix=".json",
        delete=False,
        mode="w",
        encoding="utf-8",
        dir=str(GUI_TMP_DIR),
    ) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        tmp_path = Path(f.name)

    if defer_execute:
        return {"ok": True, "config_path": str(tmp_path)}

    try:
        return _run_pipeline_with_config_path(tmp_path, runtime_env=runtime_env)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _split_csv(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    text = str(value or "")
    return [x.strip() for x in text.split(",") if x.strip()]


def _resolve_repo_path(value: Any, *, required: bool = False, label: str = "path") -> tuple[Path | None, str | None]:
    p = str(value or "").strip()
    if not p:
        if required:
            return None, f"Missing required '{label}'."
        return None, None

    path = _resolve_runtime_path(p)

    if not _is_safe_runtime_path(path):
        return None, f"{label} must be inside repository or configured runtime roots: {p}"

    return path, None


def _copy_headers_flat(*, headers_dir: Path, dst_dir: Path) -> tuple[list[str], list[str]]:
    copied: list[str] = []
    created: list[str] = []
    dst_dir.mkdir(parents=True, exist_ok=True)
    for root, _, files in os.walk(headers_dir):
        for name in files:
            src = Path(root) / name
            dst = dst_dir / name
            # No-op when source and destination are the same file.
            if dst.exists():
                try:
                    if os.path.samefile(src, dst):
                        continue
                except OSError:
                    pass
            existed = dst.exists()
            shutil.copy2(src, dst)
            copied.append(str(dst))
            if not existed:
                created.append(str(dst))
    return copied, created


def _extract_c_include_targets(formal_file: Path) -> list[str]:
    try:
        text = formal_file.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    out: list[str] = []
    for m in re.finditer(r"#\s*include\s*[<\"]([^>\"]+\.c)[>\"]", text):
        val = m.group(1).strip()
        if val and val not in out:
            out.append(val)
    return out


def _infer_main_from_interface_text(text: str) -> str | None:
    if not text.strip():
        return None

    block_m = re.search(r"entry_functions\s*:\s*\{(.*?)\}", text, flags=re.IGNORECASE | re.DOTALL)
    if block_m:
        block = block_m.group(1)
        funcs = re.findall(r"\b([A-Za-z_]\w*)\s*\(", block)
        if funcs:
            return funcs[0]

    proto_rx = re.compile(
        r"(?m)^\s*(?:extern\s+)?(?:static\s+)?[A-Za-z_]\w*(?:\s+[*\w]+)*\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*;\s*$"
    )
    m = proto_rx.search(text)
    if m:
        return m.group(1)
    return None


def _infer_main_from_interface_file(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    return _infer_main_from_interface_text(text)


def _resolve_optional_repo_file(value: Any, *, label: str) -> tuple[Path | None, str | None]:
    if value is None or not str(value).strip():
        return None, None
    p, err = _resolve_repo_path(value, required=False, label=label)
    if err:
        return None, err
    assert p is not None
    if not p.is_file():
        return None, f"{label} not found: {p}"
    return p, None


def _run_verify_files(payload: dict[str, Any]) -> dict[str, Any]:
    c_file_path, err = _resolve_repo_path(payload.get("c_file_path"), required=True, label="c_file_path")
    if err:
        return {"ok": False, "error": err}

    assert c_file_path is not None
    if not c_file_path.is_file():
        return {"ok": False, "error": f"c_file_path not found: {c_file_path}"}

    generated_header_path, err = _resolve_repo_path(
        payload.get("generated_header_path"), required=False, label="generated_header_path"
    )
    if err:
        return {"ok": False, "error": err}
    if generated_header_path is not None and not generated_header_path.is_file():
        return {"ok": False, "error": f"generated_header_path not found: {generated_header_path}"}

    critic_options = payload.get("critic_options", {})
    if not isinstance(critic_options, dict):
        return {"ok": False, "error": "critic_options must be an object/dict."}

    normalized_critic_options: dict[str, dict[str, Any]] = {
        str(k): dict(v) for k, v in critic_options.items() if isinstance(v, dict)
    }

    compile_opts = dict(normalized_critic_options.get("compile", {}))
    raw_test_harness_path = payload.get("test_harness_path")
    if raw_test_harness_path is None or not str(raw_test_harness_path).strip():
        raw_test_harness_path = compile_opts.get("test_harness_path")
    test_harness_path, err = _resolve_repo_path(
        raw_test_harness_path,
        required=False,
        label="critic_options[compile][test_harness_path]",
    )
    if err:
        return {"ok": False, "error": err}
    if test_harness_path is not None and not test_harness_path.is_file():
        return {"ok": False, "error": f"test_harness_path not found: {test_harness_path}"}

    raw_test_harness_source_name = payload.get("test_harness_source_name")
    if raw_test_harness_source_name is None or not str(raw_test_harness_source_name).strip():
        raw_test_harness_source_name = compile_opts.get("test_harness_source_name", "")
    test_harness_source_name = str(
        raw_test_harness_source_name or ""
    ).strip()
    if test_harness_path is not None:
        compile_opts["test_harness_path"] = str(test_harness_path)
    if test_harness_source_name:
        compile_opts["test_harness_source_name"] = test_harness_source_name
    if compile_opts:
        normalized_critic_options["compile"] = compile_opts

    include_dirs_raw = payload.get("include_dirs", [])
    include_dirs: list[str] = []
    for d in _split_csv(include_dirs_raw):
        p, perr = _resolve_repo_path(d, required=False, label="include_dirs")
        if perr:
            return {"ok": False, "error": perr}
        assert p is not None
        if not p.is_dir():
            return {"ok": False, "error": f"include_dirs entry not found: {p}"}
        include_dirs.append(str(p))

    generated_files: list[str] = []
    for p_raw in _split_csv(payload.get("generated_files", [])):
        p, perr = _resolve_repo_path(p_raw, required=False, label="generated_files")
        if perr:
            return {"ok": False, "error": perr}
        assert p is not None
        if not p.is_file():
            return {"ok": False, "error": f"generated_files entry not found: {p}"}
        generated_files.append(str(p))

    headers_dir_values = _split_csv(payload.get("headers_dir", ""))
    if not headers_dir_values:
        # Merged UX: include_dirs also serve as header-copy source dirs.
        headers_dir_values = _split_csv(payload.get("include_dirs", []))
    headers_dirs: list[Path] = []
    for h_raw in headers_dir_values:
        h_path, herr = _resolve_repo_path(h_raw, required=False, label="headers_dir")
        if herr:
            return {"ok": False, "error": herr}
        assert h_path is not None
        if not h_path.is_dir():
            return {"ok": False, "error": f"headers_dir not found: {h_path}"}
        headers_dirs.append(h_path)

    critics = _split_csv(payload.get("critics", ["compile"])) or ["compile"]
    requested_critics = list(critics)
    defines = _split_csv(payload.get("defines", []))

    try:
        timeout = int(payload.get("timeout", 60))
        if timeout <= 0:
            raise ValueError
    except Exception:
        return {"ok": False, "error": "timeout must be a positive integer."}

    remove_compiled = bool(payload.get("remove_compiled", True))
    compiled_output = str(payload.get("compiled_output_path", "")).strip() or f"{c_file_path}.out"
    if not os.path.isabs(compiled_output):
        compiled_output = os.path.normpath(str(REPO_ROOT / compiled_output))

    temp_dirs: list[Path] = []
    cleanup_files: list[Path] = []
    cleanup_after_verify = bool(payload.get("cleanup_after_verify", False))

    def _ret(payload: dict[str, Any]) -> dict[str, Any]:
        if cleanup_after_verify:
            for f in cleanup_files:
                try:
                    if f.is_file():
                        f.unlink()
                except Exception:
                    pass
            for td in temp_dirs:
                try:
                    shutil.rmtree(td, ignore_errors=True)
                except Exception:
                    pass
        return payload

    framac_opts = dict(normalized_critic_options.get("framac-wp", {}))
    framac_solvers = framac_opts.get("solvers", "Alt-Ergo")
    solvers = _split_csv(framac_solvers) or ["Alt-Ergo"]
    if "solvers" in framac_opts:
        framac_opts.pop("solvers", None)

    spec_c_path: Path | None = None
    formal_path_raw = framac_opts.get("formal_c_path")
    formal_path: Path | None = None
    if formal_path_raw is not None and str(formal_path_raw).strip():
        formal_path, ferr = _resolve_repo_path(formal_path_raw, required=False, label="critic_options[framac-wp][formal_c_path]")
        if ferr:
            return _ret({"ok": False, "error": ferr})
        assert formal_path is not None
        if not formal_path.is_file():
            return _ret({"ok": False, "error": f"formal_c_path not found: {formal_path}"})

    normalized_critic_options["framac-wp"] = framac_opts

    copied_headers: list[str] = []
    run_c_path = c_file_path

    # If we verify against a formal spec, stage everything in one folder and
    # materialize the expected .c include names from the formal file.
    if formal_path is not None:
        GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix=f"verify-stage-{int(time.time())}-", dir=str(GUI_TMP_DIR)))
        temp_dirs.append(stage_dir)

        staged_c = stage_dir / c_file_path.name
        shutil.copy2(c_file_path, staged_c)
        run_c_path = staged_c

        staged_formal = stage_dir / formal_path.name
        shutil.copy2(formal_path, staged_formal)
        spec_c_path = staged_formal

        # Copy header-dir contents into staging first (all files, flat).
        if headers_dirs:
            try:
                for h_dir in headers_dirs:
                    copied, _created = _copy_headers_flat(headers_dir=h_dir, dst_dir=stage_dir)
                    copied_headers.extend(copied)
            except Exception as exc:
                return _ret({"ok": False, "error": f"Failed to copy headers: {exc}"})

        # Ensure included .c file names referenced by formal spec exist.
        for inc in _extract_c_include_targets(staged_formal):
            target = stage_dir / inc
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.copy2(staged_c, target)
            except Exception as exc:
                return _ret({"ok": False, "error": f"Failed to stage included C target '{inc}': {exc}"})

        if str(stage_dir) not in include_dirs:
            include_dirs.append(str(stage_dir))

    # Avoid mutating source folders: when header copying is requested without a
    # formal-spec staging folder, stage the selected C file first.
    if headers_dirs and formal_path is None:
        GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix=f"verify-stage-{int(time.time())}-", dir=str(GUI_TMP_DIR)))
        temp_dirs.append(stage_dir)
        staged_c = stage_dir / c_file_path.name
        shutil.copy2(run_c_path, staged_c)
        run_c_path = staged_c

    if headers_dirs:
        try:
            for h_dir in headers_dirs:
                copied, created = _copy_headers_flat(headers_dir=h_dir, dst_dir=run_c_path.parent)
                copied_headers.extend(copied)
                cleanup_files.extend(Path(p) for p in created)
        except Exception as exc:
            return _ret({"ok": False, "error": f"Failed to copy headers: {exc}"})
        out_dir = str(run_c_path.parent)
        if out_dir not in include_dirs:
            include_dirs.append(out_dir)

    # Vernfr meta-critic expansion (control/data branches) with interface staging.
    if "vernfr" in critics:
        vern_opts = dict(normalized_critic_options.get("vernfr", {}))
        control_enabled = bool(vern_opts.get("control_flow", True))
        data_enabled = bool(vern_opts.get("data_flow", True))
        if not control_enabled and not data_enabled:
            return _ret({"ok": False, "error": "vernfr selected but both control_flow and data_flow are disabled."})

        interface_path, ierr = _resolve_optional_repo_file(
            vern_opts.get("interface_path"),
            label="critic_options[vernfr][interface_path]",
        )
        if ierr:
            return _ret({"ok": False, "error": ierr})
        if interface_path is None:
            return _ret({"ok": False, "error": "vernfr requires critic_options[vernfr][interface_path]."})

        control_script: Path | None = None
        data_script: Path | None = None
        if control_enabled:
            control_script, cerr = _resolve_optional_repo_file(
                vern_opts.get("control_script_path", DEFAULT_VERNFR_CONTROL_SCRIPT),
                label="critic_options[vernfr][control_script_path]",
            )
            if cerr:
                return _ret({"ok": False, "error": cerr})

        if data_enabled:
            data_script, derr = _resolve_optional_repo_file(
                vern_opts.get("data_script_path", DEFAULT_VERNFR_DATA_SCRIPT),
                label="critic_options[vernfr][data_script_path]",
            )
            if derr:
                return _ret({"ok": False, "error": derr})

        vern_modname = str(vern_opts.get("modname", "")).strip() or run_c_path.stem
        vern_main = str(vern_opts.get("main", "")).strip()
        if not vern_main:
            vern_main = _infer_main_from_interface_file(interface_path) or "main"
        vern_timeout = int(vern_opts.get("timeout", timeout))

        GUI_TMP_DIR.mkdir(parents=True, exist_ok=True)
        vern_stage = Path(tempfile.mkdtemp(prefix=f"verify-vernfr-{int(time.time())}-", dir=str(GUI_TMP_DIR)))
        temp_dirs.append(vern_stage)

        staged_c = vern_stage / f"{vern_modname}.c"
        shutil.copy2(run_c_path, staged_c)

        staged_is_primary = vern_stage / f"{vern_modname}.is"
        shutil.copy2(interface_path, staged_is_primary)

        # Also materialize interface aliases for robustness when source name
        # and module name differ (e.g. sgmm_full.is vs sgmm.c).
        source_is_name = interface_path.name
        source_is_target = vern_stage / source_is_name
        if source_is_target != staged_is_primary:
            shutil.copy2(interface_path, source_is_target)

        c_stem_is_target = vern_stage / f"{run_c_path.stem}.is"
        if c_stem_is_target != staged_is_primary and c_stem_is_target != source_is_target:
            shutil.copy2(interface_path, c_stem_is_target)

        if not staged_is_primary.is_file():
            return _ret({"ok": False, "error": f"Failed to stage vernfr interface file: {staged_is_primary}"})

        header_candidates: list[Path] = []
        if generated_header_path is not None:
            header_candidates.append(generated_header_path)
        inferred_h = run_c_path.with_suffix(".h")
        if inferred_h.is_file():
            header_candidates.append(inferred_h)
        for h_dir in headers_dirs:
            candidate = h_dir / f"{vern_modname}.h"
            if candidate.is_file():
                header_candidates.append(candidate)
        parent_h = run_c_path.parent / f"{vern_modname}.h"
        if parent_h.is_file():
            header_candidates.append(parent_h)

        if not header_candidates:
            return _ret({
                "ok": False,
                "error": f"vernfr requires a header '{vern_modname}.h' (provide generated_header_path or headers_dir).",
            })

        shutil.copy2(header_candidates[0], vern_stage / f"{vern_modname}.h")

        # Bring header folder content into vernfr stage for include resolution.
        for h_dir in headers_dirs:
            copied, _created = _copy_headers_flat(headers_dir=h_dir, dst_dir=vern_stage)
            copied_headers.extend(copied)

        expanded: list[str] = []
        for c in critics:
            if c != "vernfr":
                expanded.append(c)
                continue
            if control_enabled:
                expanded.append("vernfr-control-flow")
            if data_enabled:
                expanded.append("vernfr-data-flow")
        critics = expanded

        common_ctx = {
            "timeout": vern_timeout,
            "folder": str(vern_stage),
            "modname": vern_modname,
            "main": vern_main,
        }

        if control_enabled:
            if control_script is None:
                return _ret({"ok": False, "error": "vernfr control_flow enabled but control_script_path is missing."})
            cf_opts = dict(normalized_critic_options.get("vernfr-control-flow", {}))
            cf_opts.update(common_ctx)
            cf_opts["script_path"] = str(control_script)
            normalized_critic_options["vernfr-control-flow"] = cf_opts

        if data_enabled:
            if data_script is None:
                return _ret({"ok": False, "error": "vernfr data_flow enabled but data_script_path is missing."})
            df_opts = dict(normalized_critic_options.get("vernfr-data-flow", {}))
            df_opts.update(common_ctx)
            df_opts["script_path"] = str(data_script)
            normalized_critic_options["vernfr-data-flow"] = df_opts

        normalized_critic_options.pop("vernfr", None)

    critic_context = payload.get("critic_context", {})
    if not isinstance(critic_context, dict):
        return _ret({"ok": False, "error": "critic_context must be an object/dict."})

    if generated_header_path is not None:
        critic_context = dict(critic_context)
        critic_context["generated_header_path"] = str(generated_header_path)
    if generated_files:
        critic_context = dict(critic_context)
        critic_context["generated_files"] = generated_files
    try:
        critic_instances = build_critics_from_names(
            names=critics,
            solvers=solvers,
            timeout=timeout,
            critic_options=normalized_critic_options,
        )
    except Exception as exc:
        return _ret({"ok": False, "error": f"Failed to build critics: {exc}"})

    try:
        result = run_critics_on_artifacts(
            critics=critic_instances,
            raw_c_path=str(run_c_path),
            spec_c_path=str(spec_c_path) if spec_c_path is not None else None,
            compiled_output_path=compiled_output,
            remove_compiled=remove_compiled,
            timeout=timeout,
            base_context=critic_context,
            include_dirs=include_dirs,
            defines=defines,
            critic_targets={"framac-wp": "spec"} if spec_c_path is not None else {},
            critic_configs=normalized_critic_options,
        )
    except Exception as exc:
        return _ret({"ok": False, "error": f"Verification failed: {exc}"})

    response = {
        "ok": True,
        "inputs": {
            "c_file_path": str(c_file_path),
            "run_c_path": str(run_c_path),
            "headers_dir": headers_dir_values,
            "copied_headers": copied_headers,
            "staging_dirs": [str(p) for p in temp_dirs],
            "formal_c_path": str(spec_c_path) if spec_c_path is not None else None,
            "test_harness_path": str(test_harness_path) if test_harness_path is not None else None,
            "test_harness_source_name": test_harness_source_name or None,
            "critics": critics,
            "requested_critics": requested_critics,
            "timeout": timeout,
            "solvers": solvers,
            "include_dirs": include_dirs,
            "defines": defines,
            "cleanup_after_verify": cleanup_after_verify,
        },
        "result": result,
    }

    try:
        _write_latest_verify_report({
            "ok": True,
            "created_at": time.time(),
            "data": response,
        })
    except Exception:
        pass

    return _ret(response)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in {"/", "/runner", "/runner.html"}:
            _serve_file(self, GUI_DIR / "runner.html", "text/html; charset=utf-8")
            return
        if path in {"/results", "/results.html"}:
            _serve_file(self, GUI_DIR / "results.html", "text/html; charset=utf-8")
            return
        if path in {"/verify", "/verify.html"}:
            _serve_file(self, GUI_DIR / "verify.html", "text/html; charset=utf-8")
            return
        if path in {"/settings", "/settings.html"}:
            _serve_file(self, GUI_DIR / "settings.html", "text/html; charset=utf-8")
            return
        if path == "/runner.js":
            _serve_file(self, GUI_DIR / "runner.js", "application/javascript; charset=utf-8")
            return
        if path == "/results.js":
            _serve_file(self, GUI_DIR / "results.js", "application/javascript; charset=utf-8")
            return
        if path in {"/analytics.js", "/analytics.css"}:
            content_type = "application/javascript" if path.endswith(".js") else "text/css"
            _serve_file(self, GUI_DIR / path.lstrip("/"), f"{content_type}; charset=utf-8")
            return
        if path == "/verify.js":
            _serve_file(self, GUI_DIR / "verify.js", "application/javascript; charset=utf-8")
            return
        if path == "/settings.js":
            _serve_file(self, GUI_DIR / "settings.js", "application/javascript; charset=utf-8")
            return
        if path == "/theme.js":
            _serve_file(self, GUI_DIR / "theme.js", "application/javascript; charset=utf-8")
            return
        if path == "/critics-ui.js":
            _serve_file(self, GUI_DIR / "critics-ui.js", "application/javascript; charset=utf-8")
            return
        if path == "/runner.css":
            _serve_file(self, GUI_DIR / "runner.css", "text/css; charset=utf-8")
            return
        if path == "/api/models":
            env = _effective_runtime_env()
            force_refresh = str((qs.get("force") or [""])[0] or "").strip() in {"1", "true", "True"}
            _json_response(self, _models_payload_cached(env, force_refresh=force_refresh))
            return
        if path in {"/file-picker.js", "/project-import.js"}:
            _serve_file(self, GUI_DIR / path.lstrip("/"), "application/javascript; charset=utf-8")
            return
        if path == "/api/settings":
            _json_response(self, {"ok": True, "settings": _settings_api_payload()})
            return
        if path == "/api/artifact":
            raw_path = str((qs.get("path") or [""])[0] or "").strip()
            if not raw_path:
                _text_response(self, "Missing artifact path.", status=400)
                return
            artifact_path = Path(raw_path).expanduser().resolve()
            if not _is_safe_path_under(artifact_path, OUTPUT_ROOT):
                _text_response(self, "Forbidden", status=403)
                return
            content_type = "text/plain; charset=utf-8"
            if artifact_path.suffix == ".json":
                content_type = "application/json; charset=utf-8"
            _serve_file(self, artifact_path, content_type)
            return
        if path == "/api/run-status":
            run_id = str((qs.get("run_id") or [""])[0] or "").strip()
            if not run_id:
                _json_response(self, {"ok": False, "error": "Missing run_id."}, status=400)
                return
            payload = _run_job_status(run_id)
            status = 200 if payload.get("ok") else 404
            _json_response(self, payload, status=status)
            return
        if path == "/api/templates":
            _json_response(self, {"templates": _list_templates()})
            return
        if path == "/api/configurations":
            root = configurations.config_root(REPO_ROOT, _effective_runtime_env())
            saved = [{"path": str(p.resolve()), "name": p.stem, "kind": "saved"} for p in sorted(root.glob("*.json")) if p.is_file() and not p.is_symlink()] if root.is_dir() else []
            templates = [{"path": p, "name": Path(p).stem, "kind": "template"} for p in _list_templates()]
            _json_response(self, {"ok": True, "configurations": saved + templates, "base_dir": str(REPO_ROOT)})
            return
        if path == "/api/projects":
            workspace = _current_workspace()
            _json_response(
                self,
                {
                    "ok": True,
                    "workspace_root": str(workspace.root),
                    "projects_root": str(workspace.projects),
                    "projects": _list_managed_projects(),
                },
            )
            return
        if path in {"/api/critics", "/api/critics/"}:
            catalog, detected = _build_critics_catalog()
            _json_response(self, {"critics": catalog, "detected_solvers": detected})
            return
        if path == "/api/files":
            kind = str((qs.get("kind") or ["file"])[0] or "file")
            q = str((qs.get("q") or [""])[0] or "")
            ext_raw = str((qs.get("ext") or [""])[0] or "")
            exts = [x.strip() for x in ext_raw.split(",") if x.strip()]
            try:
                limit = int((qs.get("limit") or ["200"])[0] or "200")
            except Exception:
                limit = 200
            entries = _list_repo_entries(kind=kind, query=q, exts=exts, limit=limit)
            _json_response(self, {"ok": True, "kind": kind, "entries": entries})
            return
        if path == "/api/latest-result":
            result = _latest_pipeline_result()
            if result is None:
                _json_response(self, {"ok": False, "error": "No sample output found yet."}, status=404)
                return
            _json_response(self, result)
            return

        if path == "/api/latest-verify":
            p = _latest_verify_report_path()
            if not p.is_file():
                _json_response(self, {"ok": False, "error": "No verify output found yet."}, status=404)
                return
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
                mtime = p.stat().st_mtime
            except Exception as exc:
                _json_response(self, {"ok": False, "error": f"Failed to read latest verify output: {exc}"}, status=500)
                return
            data = payload.get("data", payload)
            _json_response(self, {"ok": True, "path": _display_path(p), "mtime": mtime, "data": data})
            return

        if path.startswith("/reports/"):
            rel = path[len("/reports/") :]
            file_path = REPORTS_DIR / rel
            if not _is_safe_path_under(file_path, REPORTS_DIR):
                _text_response(self, "Forbidden", status=403)
                return
            ctype = "text/html; charset=utf-8"
            if file_path.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif file_path.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif file_path.suffix == ".json":
                ctype = "application/json; charset=utf-8"
            _serve_file(self, file_path, ctype)
            return

        _text_response(self, "Not found", status=404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in {
            "/api/run",
            "/api/run-custom",
            "/api/run-start",
            "/api/run-custom-start",
            "/api/verify-files",
            "/api/settings",
            "/api/settings/test",
            "/api/native-pick",
            "/api/upload-picker-file",
            "/api/projects/import",
            "/api/configurations/load",
            "/api/configurations/save",
        }:
            _text_response(self, "Not found", status=404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            _json_response(self, {"ok": False, "error": "Invalid Content-Length."}, status=400)
            return

        max_request_bytes = 70 * 1024 * 1024 if path == "/api/projects/import" else 15 * 1024 * 1024
        if content_length > max_request_bytes:
            _json_response(self, {"ok": False, "error": "Request body is too large."}, status=413)
            return

        raw = self.rfile.read(content_length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            _json_response(self, {"ok": False, "error": "Invalid JSON body."}, status=400)
            return

        if not isinstance(payload, dict):
            _json_response(self, {"ok": False, "error": "Body must be a JSON object."}, status=400)
            return

        if path == "/api/settings":
            try:
                nonsecrets, secrets, clear_secrets = _settings_updates(payload)
                SETTINGS_STORE.update(
                    nonsecrets=nonsecrets,
                    secrets=secrets,
                    clear_secrets=set(clear_secrets),
                )
                _invalidate_models_cache()
            except (KeyError, TypeError, ValueError) as exc:
                _json_response(self, {"ok": False, "error": str(exc)}, status=400)
                return
            _json_response(
                self,
                {
                    "ok": True,
                    "message": "Settings saved. Model availability has been refreshed.",
                    "settings": _settings_api_payload(),
                },
                status=200,
            )
            return

        if path in {"/api/configurations/load", "/api/configurations/save"}:
            try:
                env = _effective_runtime_env()
                root = configurations.config_root(REPO_ROOT, env)
                source_path = None
                auto_base_resolved = False
                base = payload.get("base_dir")
                if path.endswith("/load") and payload.get("path"):
                    source_path = _resolve_runtime_path(str(payload["path"]), base_dir=REPO_ROOT, runtime_env=env)
                    if not _is_safe_runtime_path(source_path, env) or not source_path.is_file() or source_path.suffix.lower() != ".json":
                        raise ValueError("Choose a JSON config inside the repository or configured workspace/input roots.")
                    data = json.loads(source_path.read_text(encoding="utf-8"))
                    base = source_path.parent
                else:
                    data = configurations.config_array(payload.get("configurations"))
                    if not base and configurations.has_relative_paths(data):
                        matches, complete = configurations.uploaded_matches(data, payload.get("filename"), repo_root=REPO_ROOT, env=env)
                        if len(matches) == 1 and complete:
                            source_path = Path(matches[0]["path"])
                            base = source_path.parent
                            auto_base_resolved = True
                        else:
                            _json_response(self, {"ok": False, "needs_base_dir": True, "base_candidates": matches,
                                "error": "Choose the matching config directory, or paste its Windows/Linux folder path. If the files are not shared with the server, import the containing folder/ZIP using Use project files, then load the config again."}, status=400)
                            return
                    base = _resolve_runtime_path(str(base), runtime_env=env) if base else REPO_ROOT
                    if not base.is_dir():
                        raise ValueError(f"Config directory is not accessible on the server: {base}. Import the folder/ZIP if it is not shared.")
                configs = configurations.normalize(data, base_dir=Path(base), repo_root=REPO_ROOT, env=env, resolve=_resolve_runtime_path)
                metadata = {"path": str(source_path) if source_path else None, "revision": configurations.revision(source_path) if source_path else None}
                if path.endswith("/save"):
                    metadata = configurations.save(configs, payload.get("name", ""), root=root, expected_revision=payload.get("revision"))
                _json_response(self, {"ok": True, "configurations": configs, "base_dir": str(base), "auto_base_resolved": auto_base_resolved, **metadata})
            except (OSError, ValueError, TypeError) as exc:
                _json_response(self, {"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/settings/test":
            provider_id = str(payload.get("provider", "") or "").strip()
            result = _test_provider_connection(provider_id)
            _json_response(self, result, status=200 if result.get("ok") else 400)
            return

        if path == "/api/native-pick":
            kind = str(payload.get("kind", "file") or "file")
            ext = str(payload.get("ext", "") or "")
            chosen, err, cancelled = _native_pick_path(kind=kind, ext=ext)
            if err:
                _json_response(self, {"ok": False, "error": err}, status=500)
                return
            if chosen and str(payload.get("purpose", "")) == "project-import":
                token = _register_native_import_path(chosen)
                _json_response(self, {"ok": True, "cancelled": cancelled, "import_token": token}, status=200)
                return
            _json_response(self, {"ok": True, "cancelled": cancelled, "path": chosen or ""}, status=200)
            return

        if path == "/api/upload-picker-file":
            filename = str(payload.get("filename", "") or "").strip()
            content_b64 = str(payload.get("content_b64", "") or "").strip()
            if not filename or not content_b64:
                _json_response(self, {"ok": False, "error": "filename and content_b64 are required."}, status=400)
                return
            staged_path, err = _stage_uploaded_picker_file(filename=filename, content_b64=content_b64)
            if err:
                _json_response(self, {"ok": False, "error": err}, status=400)
                return
            assert staged_path is not None
            _json_response(self, {"ok": True, "path": staged_path}, status=200)
            return

        if path == "/api/projects/import":
            try:
                runtime_env = _effective_runtime_env()
                project_name = str(payload.get("project_name", "") or "").strip()
                import_token = str(payload.get("import_token", "") or "").strip()
                if "files" in payload:
                    project = _import_project_files(
                        files=payload["files"], project_name=project_name,
                        selections=payload.get("selections"), runtime_env=runtime_env,
                    )
                elif import_token:
                    project = _import_project_folder(
                        source_path=str(_consume_native_import_path(import_token)),
                        project_name=project_name,
                        runtime_env=runtime_env,
                    )
                else:
                    filename = str(payload.get("filename", "") or "").strip()
                    content_b64 = str(payload.get("content_b64", "") or "").strip()
                    if not filename or not content_b64:
                        raise ValueError("Provide a source folder or ZIP file.")
                    project = _import_project_zip(
                        filename=filename,
                        content_b64=content_b64,
                        project_name=project_name,
                        runtime_env=runtime_env,
                    )
            except (FileExistsError, FileNotFoundError, ValueError, zipfile.BadZipFile) as exc:
                _json_response(self, {"ok": False, "error": str(exc)}, status=400)
                return
            except Exception as exc:
                _json_response(self, {"ok": False, "error": f"Failed to import project: {exc}"}, status=500)
                return
            _json_response(self, {"ok": True, "project": project}, status=200)
            return

        if path == "/api/run-start":
            runtime_env = _effective_runtime_env()
            prep = _run_pipeline_from_template(payload, defer_execute=True, runtime_env=runtime_env)
            if not prep.get("ok"):
                _json_response(self, prep, status=400)
                return
            run_id = _start_pipeline_job(config_path=Path(str(prep["config_path"])), runtime_env=runtime_env)
            _json_response(self, {"ok": True, "run_id": run_id}, status=200)
            return

        if path == "/api/run-custom-start":
            runtime_env = _effective_runtime_env()
            prep = _run_pipeline_from_custom(payload, defer_execute=True, runtime_env=runtime_env)
            if not prep.get("ok"):
                _json_response(self, prep, status=400)
                return
            run_id = _start_pipeline_job(config_path=Path(str(prep["config_path"])), runtime_env=runtime_env)
            _json_response(self, {"ok": True, "run_id": run_id}, status=200)
            return

        if path == "/api/run":
            result = _run_pipeline_from_template(payload)
        elif path == "/api/run-custom":
            result = _run_pipeline_from_custom(payload)
        else:
            result = _run_verify_files(payload)
        status = HTTPStatus.OK if result.get("ok", False) else HTTPStatus.BAD_REQUEST
        _json_response(self, result, status=int(status))

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="spec2code GUI runner server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), _Handler)
    _current_input_root().mkdir(parents=True, exist_ok=True)
    display_host = "localhost" if args.host in {"0.0.0.0", "::"} else args.host
    print(f"spec2code GUI runner available at http://{display_host}:{args.port}/runner")
    print(f"spec2code GUI results available at http://{display_host}:{args.port}/results")
    print(f"spec2code GUI verify available at http://{display_host}:{args.port}/verify")
    print(f"spec2code GUI settings available at http://{display_host}:{args.port}/settings")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
