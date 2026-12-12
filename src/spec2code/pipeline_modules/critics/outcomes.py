"""Shared verdict contract for built-in critics and legacy critic plugins."""
from __future__ import annotations

import math
import re
import subprocess
from functools import wraps
from typing import Any

from spec2code.pipeline_modules.critics.critics_interface import CriticOutcome, CriticResult

OUTCOMES = ("passed", "failed_verification", "tool_error", "timed_out", "skipped")


def is_repairable(result: dict[str, Any]) -> bool:
    if result.get("outcome") == "failed_verification":
        return True
    if result.get("outcome") != "timed_out" or result.get("tool") != "framac-wp":
        return False
    metrics = result.get("metrics", {})
    if not isinstance(metrics, dict):
        return False
    native = metrics.get("native", {})
    if not isinstance(native, dict):
        return False
    if result.get("reason") == "proof_process_timeout":
        return (native.get("completed") is False
                and native.get("exit_code") is None
                and native.get("started_goals") is True)
    if result.get("reason") != "proof_goal_timeout":
        return False
    proved, total = metrics.get("proved_goals"), metrics.get("total_goals")
    # A per-goal timeout requires a completed WP invocation that reported unproved goals.
    return (native.get("completed") is True
            and type(native.get("exit_code")) is int and native["exit_code"] == 0
            and native.get("timed_out_goals") is True
            and type(proved) is int and type(total) is int and 0 <= proved < total)


def failure_result(tool: str, outcome: CriticOutcome, message: str, *, reason: str = "", raw_output: str = "", **extra) -> CriticResult:
    return {
        "tool": tool, "outcome": outcome, "success": False,
        "repairable": outcome == "failed_verification", "score": 0.0,
        "summary": message, "reason": reason, "metrics": {},
        "findings": [{"tool": tool, "severity": "error", "message": message, "location": None, "rule": None}],
        "raw_output": raw_output, **extra,
    }


def normalize_result(result: Any, tool: str) -> CriticResult:
    if not isinstance(result, dict):
        return failure_result(tool, "tool_error", "Critic returned a non-object result.", reason="invalid_result")
    outcome = result.get("outcome")
    if outcome is None and isinstance(result.get("success"), bool):
        outcome = "passed" if result["success"] else "failed_verification"
    score = result.get("score", 0.0)
    if (
        outcome not in OUTCOMES
        or not isinstance(score, (int, float)) or isinstance(score, bool)
        or not math.isfinite(score) or not 0 <= score <= 1
        or not isinstance(result.get("metrics", {}), dict)
        or not isinstance(result.get("findings", []), list)
        or not all(isinstance(finding, dict) for finding in result.get("findings", []))
        or not isinstance(result.get("summary", ""), str)
        or not isinstance(result.get("raw_output", ""), str)
        or (outcome == "passed" and result.get("success") is False)
    ):
        return failure_result(tool, "tool_error", "Critic returned an invalid or contradictory verdict.", reason="invalid_result", raw_output=str(result.get("raw_output", "")))
    normalized = {
        "summary": "", "metrics": {}, "findings": [], "raw_output": "",
        **result, "tool": tool, "outcome": outcome,
        "success": outcome == "passed",
        "score": 0.0 if outcome in {"tool_error", "skipped"} else float(score),
    }
    normalized["repairable"] = is_repairable(normalized)
    return normalized


def exception_result(tool: str, exc: Exception) -> CriticResult:
    if isinstance(exc, subprocess.TimeoutExpired):
        return failure_result(tool, "timed_out", str(exc), reason="process_timeout")
    if isinstance(exc, FileNotFoundError):
        return failure_result(tool, "skipped", str(exc), reason="unavailable")
    return failure_result(tool, "tool_error", f"{type(exc).__name__}: {exc}", reason="exception")


def standardized(run):
    """Contain per-critic exceptions; never catch cancellation/SystemExit."""
    @wraps(run)
    def wrapped(self, inp):
        try:
            return normalize_result(run(self, inp), self.name)
        except Exception as exc:
            return exception_result(self.name, exc)
    return wrapped


def command_failure_outcome(exit_code, output: str = "", *, default: CriticOutcome = "tool_error") -> CriticOutcome:
    if exit_code in (126, 127, 9009) or re.search(r"command not found|not recognized as an internal or external command", output, re.I):
        return "skipped"
    if re.search(r"unrecognized (?:command.line )?option|unknown (?:option|argument)|invalid option|internal compiler error", output, re.I):
        return "tool_error"
    return default


def summarize_results(results: list[CriticResult]) -> dict[str, Any]:
    counts = {outcome: sum(r["outcome"] == outcome for r in results) for outcome in OUTCOMES}
    repairable_tools = {r["tool"] for r in results if is_repairable(r)}
    blockers = [
        r["tool"] for r in results if r["outcome"] in {"tool_error", "timed_out", "skipped"}
        and not is_repairable(r)
        and not (r.get("reason") == "dependency_failed" and r.get("blocked_by") in repairable_tools)
    ]
    # An empty selection has no verification evidence, rather than vacuous success.
    outcome = next((kind for kind in ("tool_error", "timed_out", "failed_verification", "skipped") if counts[kind]), "passed" if results else "skipped")
    return {
        "critics_success": bool(results) and counts["passed"] == len(results),
        "critics_outcome": outcome,
        "critics_outcome_counts": counts,
        "critics_repairable": bool(repairable_tools) and not blockers,
        "critics_blocking": blockers,
        "critics_score": min((r["score"] for r in results), default=0.0),
        "critics_results": results,
    }
