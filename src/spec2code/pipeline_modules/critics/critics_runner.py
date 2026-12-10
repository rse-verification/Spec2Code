from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from spec2code.pipeline_modules.critics.critics_interface import Critic, CriticInput, CriticResult
from spec2code.pipeline_modules.critics.critics_registry import CRITIC_BUILDERS, DEFAULT_CRITIC_NAMES
from spec2code.pipeline_modules.critics.outcomes import exception_result, normalize_result, summarize_results


def _fmt_duration(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def build_default_critics(
    *,
    solvers: list,
    timeout: int = 60,
    critic_options: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Critic]:
    return build_critics_from_names(
        names=list(DEFAULT_CRITIC_NAMES),
        solvers=solvers,
        timeout=timeout,
        critic_options=critic_options,
    )


def build_critics_from_names(
    *,
    names: List[str],
    solvers: list,
    timeout: int = 60,
    critic_options: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Critic]:
    out: List[Critic] = []
    opts = dict(critic_options or {})

    for n in names:
        n_opts = dict(opts.get(n, {}))
        builder = CRITIC_BUILDERS.get(n)
        if builder is None:
            raise ValueError(f"Unknown critic name: {n}")
        out.append(builder(n_opts, solvers, timeout))

    return out


def run_critics_on_artifacts(
    *,
    critics,
    raw_c_path,
    spec_c_path: Optional[str] = None,
    compiled_output_path: Optional[str] = None,
    remove_compiled: Optional[bool] = None,
    timeout: int = 60,
    base_context: Optional[Dict[str, Any]] = None,
    include_dirs: Optional[List[str]] = None,
    defines: Optional[List[str]] = None,
    critic_targets: Optional[Dict[str, str]] = None,
    critic_configs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Runs critics with consistent timing + aggregation.

    Targets:
      - "raw"  -> raw_c_path
      - "spec" -> spec_c_path (must be provided)
    """
    ctx_base: Dict[str, Any] = dict(base_context or {})
    if include_dirs:
        ctx_base["include_dirs"] = list(include_dirs)
    if defines:
        ctx_base["defines"] = list(defines)
    if remove_compiled is not None:
        ctx_base["remove_compiled"] = remove_compiled

    if compiled_output_path is None:
        compiled_output_path = f"{raw_c_path}.out"

    ctx_base["compiled_output_path"] = compiled_output_path

    targets = dict(critic_targets or {})
    configs = dict(critic_configs or {})
    if not targets:
        targets = {
            "compile": "raw",
            "cppcheck-misra": "raw",
            "framac-wp": "raw",
            "vernfr": "raw",
        }

    results: List[CriticResult] = []
    compile_succeeded: Optional[bool] = None

    critics_list = list(critics)

    execution_order = {
        "compile": 0,
        "test-execution": 1,
        "no-loops": 2,
        "framac-wp": 3,
        "cppcheck-misra": 4,
        "polyspace-bug-finder": 5,
        "vernfr-control-flow": 6,
        "vernfr-data-flow": 7,
        "binary-size": 8,
        "valgrind": 9,
        "esbmc": 10,
    }
    # Compile produces the executable required by runtime critics. Keep all
    # other critics in their user-facing order for predictable execution logs.
    critics_list.sort(key=lambda c: execution_order.get(getattr(c, "name", ""), len(execution_order)))

    total_critics = len(critics_list)
    if total_critics:
        print(f"[critics] running {total_critics} critic(s)...", flush=True)

    for idx, critic in enumerate(critics_list, start=1):
        name = getattr(critic, "name", "") or "unknown"
        print(f"[critics] {idx}/{total_critics} start: {name}", flush=True)

        try:
            n_cfg = dict(configs.get(name, {}))
            critic_timeout = int(n_cfg.get("timeout", timeout))
            if critic_timeout <= 0:
                raise ValueError("Critic timeout must be positive.")
        except (ValueError, TypeError) as exc:
            results.append(exception_result(name, exc))
            if name == "compile":
                compile_succeeded = False
            continue

        which = targets.get(name, "raw")
        if which == "spec":
            if not spec_c_path:
                r: CriticResult = {
                    "tool": name,
                    "success": False,
                    "outcome": "tool_error",
                    "reason": "missing_target",
                    "score": 0.0,
                    "summary": "Critic target missing.",
                    "metrics": {"message": "spec_c_path is required for this critic"},
                    "findings": [{
                        "tool": name,
                        "severity": "error",
                        "message": "spec_c_path is required for this critic",
                        "location": {"file": raw_c_path},
                        "rule": None,
                    }],
                    "raw_output": "",
                }
                results.append(normalize_result(r, name))
                if name == "compile":
                    compile_succeeded = False
                continue
            c_path = spec_c_path
        else:
            c_path = raw_c_path

        inp: CriticInput = {
            "c_file_path": c_path,
            "timeout": critic_timeout,
            "context": {**dict(ctx_base), **n_cfg},
        }
        if name == "framac-wp":
            inp["context"]["compile_findings"] = next(
                (r["findings"] for r in results
                 if r["tool"] == "compile" and r["outcome"] == "failed_verification"),
                [],
            )

        if name in {"test-execution", "valgrind"} and compile_succeeded is False:
            msg = "Compilation failed; compiled executable is unavailable."
            r = {
                "tool": name,
                "success": False,
                "outcome": "skipped",
                "reason": "dependency_failed",
                "blocked_by": "compile",
                "score": 0.0,
                "summary": "Critic dependency failed.",
                "metrics": {
                    "message": msg,
                    "compiled_output_path": compiled_output_path,
                    "elapsed_time_s": 0.0,
                },
                "findings": [{
                    "tool": name,
                    "severity": "error",
                    "message": msg,
                    "location": {"file": compiled_output_path},
                    "rule": None,
                }],
                "raw_output": "",
                "elapsed_time_s": 0.0,
            }
            results.append(normalize_result(r, name))
            print(f"[critics] {idx}/{total_critics} done: {name} skipped (0s; dependency failed)", flush=True)
            continue

        t0 = time.perf_counter()
        try:
            r = normalize_result(critic.run(inp), name)
        except Exception as exc:
            r = exception_result(name, exc)
        elapsed = time.perf_counter() - t0

        r["metrics"] = dict(r.get("metrics", {}))
        r["metrics"]["elapsed_time_s"] = elapsed
        r["elapsed_time_s"] = elapsed

        results.append(r)
        if name == "compile":
            compile_succeeded = bool(r["success"])
        status = r["outcome"]
        print(f"[critics] {idx}/{total_critics} done: {name} {status} ({_fmt_duration(elapsed)})", flush=True)

    if remove_compiled and compiled_output_path:
        try:
            if os.path.exists(compiled_output_path):
                os.remove(compiled_output_path)
        except OSError:
            pass

    return summarize_results(results)
