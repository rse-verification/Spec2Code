from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from spec2code.pipeline_modules.subprocess_creator import run_command
from spec2code.pipeline_modules.critics.critics_interface import CriticInput, CriticResult, Finding
from spec2code.pipeline_modules.critics.framac_diagnostics import candidate_input_findings
from spec2code.pipeline_modules.critics.outcomes import standardized, command_failure_outcome


BUNDLED_VERNFR_SCRIPTS = {
    name: Path(__file__).resolve().parents[4] / "tools/nfrcheck/scripts" / f"{name}-check.sh"
    for name in ("control-flow", "data-flow")
}


class VernfrCritic:
    """
    Runs VernFr checks via a bash script.

    Success criteria:
      - If run_command exposes exit code: exit_code == 0
      - Otherwise: no obvious error patterns in (stdout+stderr)
    """

    name = "vernfr"

    def __init__(self, default_script_path: Optional[str] = None, timeout: int = 60):
        self.default_script_path = default_script_path
        self.timeout = int(timeout)

    @standardized
    def run(self, inp: CriticInput) -> CriticResult:
        c_file_path = inp["c_file_path"]
        timeout = int(inp.get("timeout", self.timeout))
        ctx: Dict[str, Any] = dict(inp.get("context", {}))

        if not os.path.exists(c_file_path):
            msg = f"File does not exist: {c_file_path}"
            return _fail(self.name, msg, c_file_path, metrics={"message": msg})

        folder = str(ctx.get("folder") or os.path.dirname(c_file_path) or ".")
        modname = str(ctx.get("modname") or _infer_modname(c_file_path))

        interface_path = str(ctx.get("interface_path") or "").strip()
        interface_text = str(ctx.get("interface_text") or "")
        if not interface_text and interface_path and os.path.isfile(interface_path):
            try:
                with open(interface_path, "r", encoding="utf-8") as f:
                    interface_text = f.read()
            except Exception:
                interface_text = ""

        main = str(ctx.get("main") or "").strip()
        if not main:
            main = str(ctx.get("inferred_main_function") or
                       _infer_main_from_interface_text(interface_text) or
                       "main")

        script_path = str(ctx.get("script_path") or self.default_script_path or "")
        if not script_path:
            msg = "Missing context['script_path'] (path to your bash runner)."
            return _fail(self.name, msg, c_file_path, metrics={"message": msg})

        if not os.path.exists(script_path):
            msg = f"Script not found: {script_path}"
            return _fail(self.name, msg, c_file_path, metrics={"message": msg, "script_path": script_path}, outcome="skipped")

        if not os.path.isdir(folder):
            msg = f"Folder does not exist: {folder}"
            return _fail(self.name, msg, c_file_path, metrics={"message": msg, "folder": folder})

        cleanup_files: List[str] = []
        staged_interface = os.path.join(folder, f"{modname}.is")
        if interface_path and os.path.isfile(interface_path) and not os.path.isfile(staged_interface):
            try:
                shutil.copy2(interface_path, staged_interface)
                cleanup_files.append(staged_interface)
            except Exception as exc:
                msg = f"Failed to stage interface file: {exc}"
                return _fail(self.name, msg, c_file_path, metrics={"message": msg, "interface_path": interface_path})

        # Build command
        cmd_parts: List[str] = [
            "bash",
            script_path,
            "--folder",
            folder,
            "--modname",
            modname,
        ]
        if Path(script_path).resolve() not in BUNDLED_VERNFR_SCRIPTS.values():
            # Project-local adapters may still require the legacy argument.
            cmd_parts += ["--main", main]

        extra_args = list(ctx.get("extra_args", [])) + list(inp.get("extra_args", []))
        cmd_parts += [str(a) for a in extra_args]

        cmd = shlex.join(cmd_parts)

        try:
            # If you can, update run_command to return (stdout, stderr, completed, exit_code)
            res = run_command(cmd, timeout)
        finally:
            for p in cleanup_files:
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                except Exception:
                    pass

        exit_code: Optional[int] = None
        timing: Dict[str, float] = {}
        if isinstance(res, tuple) and len(res) >= 5:
            stdout_str, stderr_str, completed, exit_code, timing = res[0], res[1], res[2], res[3], dict(res[4] or {})
        elif isinstance(res, tuple) and len(res) == 4:
            stdout_str, stderr_str, completed, exit_code = res
        else:
            stdout_str, stderr_str, completed = res  # type: ignore[misc]

        raw = _join_output(stdout_str, stderr_str)

        if not completed:
            msg = "Tool timeout"
            return _fail(
                self.name,
                msg,
                c_file_path,
                metrics={"message": msg, "command": cmd, "timeout": timeout},
                raw_output=raw,
                outcome="timed_out",
            )

        if _tool_error(raw):
            interface_crash = bool(re.search(r"ispec[_\w.]*parser|Parser_lib|MenhirBasics|SpecError", raw, re.I))
            message = (
                "VerNFR could not parse the interface specification. Check the .is syntax (entry declarations must be comma-separated)."
                if interface_crash else "VerNFR/Frama-C could not complete the check; inspect the tool output."
            )
            result = _fail(self.name, message, interface_path or c_file_path, {
                "command": cmd, "exit_code": exit_code, "interface_path": interface_path or staged_interface,
                "timeout": timeout, "process_real_s": timing.get("real"),
                "process_user_s": timing.get("user"), "process_sys_s": timing.get("sys"),
            }, raw_output=raw, outcome=command_failure_outcome(exit_code, raw))
            result["reason"] = "interface_parse_error" if interface_crash else "tool_crash"
            result["findings"][0]["rule"] = "interface_parse_error" if interface_crash else "vernfr_tool_error"
            result["findings"][0]["location"] = {"file": interface_path or staged_interface} if interface_crash else None
            if exit_code == 1 and not interface_crash and result["outcome"] == "tool_error":
                findings = candidate_input_findings(self.name, raw, c_file_path, ctx)
                if findings:
                    result.update(outcome="failed_verification", reason="candidate_input_error",
                                  summary=findings[0]["message"], findings=findings)
            return result

        # Prefer exit code if available
        if exit_code is not None and exit_code != 0:
            findings = _extract_findings(self.name, raw, c_file_path)
            summary = findings[0]["message"] if findings else f"VernFr failed (exit code {exit_code})."
            return {
                "tool": self.name,
                "outcome": command_failure_outcome(exit_code, raw, default=("failed_verification" if _has_error(raw) and not _tool_error(raw) else "tool_error")),
                "success": False,
                "score": 0.0,
                "summary": summary,
                "metrics": {
                    "command": cmd,
                    "folder": folder,
                    "modname": modname,
                    "main": main,
                    "timeout": timeout,
                    "exit_code": exit_code,
                    "process_real_s": timing.get("real"),
                    "process_user_s": timing.get("user"),
                    "process_sys_s": timing.get("sys"),
                },
                "findings": findings,
                "raw_output": raw.strip(),
            }

        # Fallback heuristic when we do not have exit code:
        # treat any error-ish line anywhere in output as failure.
        error_like = _has_error(raw)
        if error_like:
            findings = _extract_findings(self.name, raw, c_file_path)
            summary = findings[0]["message"] if findings else "VernFr checks failed."
            return {
                "tool": self.name,
                "outcome": "tool_error" if _tool_error(raw) else "failed_verification",
                "success": False,
                "score": 0.0,
                "summary": summary,
                "metrics": {
                    "command": cmd,
                    "folder": folder,
                    "modname": modname,
                    "main": main,
                    "timeout": timeout,
                    "exit_code": exit_code,
                    "process_real_s": timing.get("real"),
                    "process_user_s": timing.get("user"),
                    "process_sys_s": timing.get("sys"),
                },
                "findings": findings,
                "raw_output": raw.strip(),
            }

        return {
            "tool": self.name,
            "success": True,
            "score": 1.0,
            "summary": "VernFr checks passed.",
            "metrics": {
                "command": cmd,
                "folder": folder,
                "modname": modname,
                "main": main,
                "timeout": timeout,
                "exit_code": exit_code,
                "process_real_s": timing.get("real"),
                "process_user_s": timing.get("user"),
                "process_sys_s": timing.get("sys"),
            },
            "findings": _extract_warnings(self.name, raw, c_file_path),
            "raw_output": raw.strip(),
        }


# -----------------------
# helpers
# -----------------------

def _infer_modname(c_file_path: str) -> str:
    base = os.path.basename(c_file_path)
    if base.endswith(".c"):
        return base[:-2]
    return os.path.splitext(base)[0]


def _infer_main_from_interface_text(interface_text: str) -> Optional[str]:
    txt = str(interface_text or "")
    if not txt.strip():
        return None

    m = re.search(r"entry_functions\s*:\s*\{(?P<body>.*?)\}", txt, flags=re.IGNORECASE | re.DOTALL)
    search_body = m.group("body") if m else txt

    m_fn = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", search_body)
    if m_fn:
        return m_fn.group(1)
    return None


def _join_output(stdout_str: Optional[str], stderr_str: Optional[str]) -> str:
    a = (stdout_str or "").rstrip()
    b = (stderr_str or "").rstrip()
    if a and b:
        return a + "\n" + b + "\n"
    return (a or b) + ("\n" if (a or b) else "")


def _fail(tool: str, msg: str, c_file_path: str, metrics: Dict[str, Any], raw_output: str = "", outcome: str = "tool_error") -> CriticResult:
    return {
        "tool": tool,
        "outcome": outcome,
        "success": False,
        "score": 0.0,
        "summary": msg,
        "metrics": metrics,
        "findings": [{
            "tool": tool,
            "severity": "error",
            "message": msg,
            "location": {"file": c_file_path},
            "rule": None,
        }],
        "raw_output": raw_output,
    }


def _tool_error(raw: str) -> bool:
    return any(
        re.search(
            r"fatal error|traceback|exception|internal error|command not found|unexpected error|"
            r"full backtrace|MenhirBasics\.Error|please report as ['\"]crash|"
            r"^unknown option:|^error: (?:file not found|missing required parameters)|"
            r"plug-in nfr aborted: invalid user input",
            line.strip(), re.I,
        )
        for line in raw.splitlines() if not _is_warning(line)
    )


def _has_error(raw: str) -> bool:
    for line in raw.splitlines():
        if _looks_like_error(line):
            return True
    return False


def _extract_findings(tool: str, raw: str, c_file_path: str) -> List[Finding]:
    findings: List[Finding] = []

    current_rule: Optional[str] = None
    for line in raw.splitlines():
        m = re.search(r"Checking rule\s+([A-Za-z0-9_-]+)", line)
        if m:
            current_rule = m.group(1)
            continue

        if _looks_like_error(line):
            findings.append({
                "tool": tool,
                "severity": "error",
                "message": line.strip(),
                "location": {"file": c_file_path},
                "rule": current_rule,
            })

    if not findings:
        snippet = raw.strip().splitlines()[-1] if raw.strip() else "VernFr failed."
        findings.append({
            "tool": tool,
            "severity": "error",
            "message": snippet,
            "location": {"file": c_file_path},
            "rule": None,
        })

    return findings


def _is_warning(line: str) -> bool:
    return bool(re.match(r"^\s*(?:\[[^\]]+\]\s*)?(?:.*?:\d+(?:-\d+)?:\s*)?warning:", line, re.I))


def _extract_warnings(tool: str, raw: str, c_file_path: str) -> List[Finding]:
    findings: List[Finding] = []
    rule = None
    for line in raw.splitlines():
        match = re.match(r"\s*Checking rule\s+([\w-]+)", line)
        if match:
            rule = match.group(1)
        elif _is_warning(line):
            location = {"file": c_file_path}
            match = re.search(r"\(at (.+):(\d+)(?:-\d+)?\)\s*$", line)
            if not match:
                match = re.match(r"\s*\[[^\]]+\]\s+(.+):(\d+)(?:-\d+)?:\s+warning:", line, re.I)
            if match:
                location = {"file": match.group(1), "line": int(match.group(2))}
            findings.append({
                "tool": tool, "severity": "warning", "message": line.strip(),
                "location": location, "rule": rule,
            })
    return findings


def _looks_like_error(line: str) -> bool:
    s = line.strip().lower()
    if not s or _is_warning(line) or s.startswith("[kernel] parsing "):
        return False
    return (
        "error:" in s
        or "unexpected error" in s
        or "backtrace" in s
        or "please report as 'crash'" in s
        or "please report as \"crash\"" in s
        or "fatal" in s
        or "assert" in s
        or "invalid" in s
        or "exception" in s
        or "failed" in s
        or "file not found" in s
        or "no such file" in s
    )
