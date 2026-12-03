from __future__ import annotations

import os
import shlex
from typing import Any, Dict, List

from spec2code.pipeline_modules.critics.critics_interface import CriticInput, CriticResult
from spec2code.pipeline_modules.critics.outcomes import command_failure_outcome, standardized
from spec2code.pipeline_modules.subprocess_creator import run_command


class TestExecutionCritic:
    """Execute the harness binary produced by the compile critic."""

    name = "test-execution"

    @standardized
    def run(self, inp: CriticInput) -> CriticResult:
        timeout = int(inp.get("timeout", 60))
        ctx: Dict[str, Any] = dict(inp.get("context", {}))
        executable = str(ctx.get("compiled_output_path", "") or "").strip()
        args = _normalize_args(ctx.get("executable_args", []))

        if not executable or not os.path.isfile(executable):
            message = "Compiled test executable is unavailable."
            return _failure("tool_error", message, reason="missing_executable")

        command = " ".join([shlex.quote(executable), *(shlex.quote(arg) for arg in args)])
        result = run_command(command, timeout, cwd=os.path.dirname(executable) or None)
        timing: Dict[str, float] = {}
        if isinstance(result, tuple) and len(result) >= 5:
            stdout, stderr, completed, exit_code, timing = result[0], result[1], result[2], result[3], dict(result[4] or {})
        elif isinstance(result, tuple) and len(result) == 4:
            stdout, stderr, completed, exit_code = result
        else:
            stdout, stderr, completed = result  # type: ignore[misc]
            exit_code = None

        raw_output = (stdout or "") + ("\n" if stdout and stderr else "") + (stderr or "")
        metrics = {
            "command": command,
            "exit_code": exit_code,
            "executable_args": args,
            "output_bytes": len(raw_output.encode("utf-8")),
            "process_real_s": timing.get("real"),
            "process_user_s": timing.get("user"),
            "process_sys_s": timing.get("sys"),
        }

        if not completed:
            return _failure(
                "timed_out",
                "Test execution timed out.",
                reason="process_timeout",
                raw_output=raw_output,
                metrics=metrics,
            )
        if exit_code not in (0, None):
            outcome = command_failure_outcome(exit_code, raw_output, default="failed_verification")
            return _failure(
                outcome,
                f"Test execution failed with exit code {exit_code}.",
                reason="test_failure" if outcome == "failed_verification" else "command_failure",
                raw_output=raw_output,
                metrics=metrics,
            )
        if not raw_output.strip():
            return _failure(
                "tool_error",
                "Test execution produced no evidence.",
                reason="missing_evidence",
                metrics=metrics,
            )

        return {
            "tool": TestExecutionCritic.name,
            "success": True,
            "outcome": "passed",
            "score": 1.0,
            "summary": "Test execution passed.",
            "metrics": metrics,
            "findings": [],
            "raw_output": raw_output,
        }


def _normalize_args(value: Any) -> List[str]:
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    raise ValueError("executable_args must be a string or list.")


def _failure(outcome, message, *, reason, raw_output="", metrics=None) -> CriticResult:
    return {
        "tool": TestExecutionCritic.name,
        "success": False,
        "outcome": outcome,
        "reason": reason,
        "score": 0.0,
        "summary": message,
        "metrics": dict(metrics or {}),
        "findings": [{
            "tool": TestExecutionCritic.name,
            "severity": "error",
            "message": message,
            "location": None,
            "rule": None,
        }],
        "raw_output": raw_output,
    }
