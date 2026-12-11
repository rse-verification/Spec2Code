import os
import re
import shlex
from typing import Any, Dict, List, Optional

from spec2code.pipeline_modules.subprocess_creator import run_command
from spec2code.pipeline_modules.critics.critics_interface import CriticInput, CriticResult, Finding
from spec2code.pipeline_modules.critics.outcomes import standardized, command_failure_outcome


class FramaCWPCritic:
    """
    Frama-C WP critic.

    ACSL Importer disabled.
    """
    name = "framac-wp"

    def __init__(
        self,
        solvers: List[str],
        wp_timeout: int,
        smoke_tests: bool = False,
        timeout: int = 60,
        model: Optional[Any] = "real",
        rte: bool = True,
        inline_calls: Optional[Any] = None,
        cache: Optional[str] = None,
    ):
        self.solvers = list(dict.fromkeys(solvers or []))
        self.wp_timeout = wp_timeout
        self.smoke_tests = smoke_tests
        self.timeout = timeout
        self.model = model
        self.cache = str(cache).strip() if cache is not None else None
        if self.cache and self.cache not in {"none", "update", "cleanup", "replay", "rebuild", "offline"}:
            raise ValueError("Unsupported Frama-C WP cache mode")
        self.rte = rte
        self.inline_calls = (
            None
            if inline_calls is None or not str(inline_calls).strip()
            else str(inline_calls).strip()
        )

    @standardized
    def run(self, inp: CriticInput) -> CriticResult:
        c_file_path = inp["c_file_path"]
        if not os.path.isfile(c_file_path):
            return self._bad_input(c_file_path, "C/verification input file does not exist.")
        timeout = inp.get("timeout", self.timeout)

        ctx = inp.get("context") or {}
        interface_text = ctx.get("interface_text")

        solvers = self.solvers or ["Alt-Ergo"]
        solvers_string = ",".join(solvers)

        parts: List[str] = ["frama-c"]

        native_extra: Dict[str, Any] = {}

        inline_targets = self._extract_inline_targets(interface_text)
        if inline_targets:
            native_extra["inline_targets"] = inline_targets

        # No -then or inlining; run WP directly on the selected file.
        parts += [shlex.quote(c_file_path), "-wp"]
        if self.inline_calls is not None:
            parts += ["-inline-calls", shlex.quote(self.inline_calls)]
        if self.rte:
            parts += ["-wp-rte"]
        if ctx.get("framac_wp_no_qed"):
            parts += ["-wp-no-qed"]
        if ctx.get("framac_wp_no_split_switch"):
            parts += ["-wp-no-split-switch"]
        parts += [
            "-wp-status",
            f"-wp-prover {shlex.quote(solvers_string)}",
            f"-wp-timeout {int(self.wp_timeout)}",
        ]
        if self.smoke_tests:
            parts += ["-wp-smoke-tests"]
        if self.model:
            parts += [f"-wp-model {self.model}"]
        if self.cache:
            parts += ["-wp-cache", self.cache]

        frama_c_command = " ".join(parts).strip()

        workdir = os.path.dirname(c_file_path) or None
        # Keep the complete status report for parsing and Results evidence,
        # without streaming the proof formulas into the live execution log.
        res = run_command(frama_c_command, timeout, cwd=workdir, stream=False)
        timing: Dict[str, float] = {}
        _exit_code = None
        if isinstance(res, tuple) and len(res) >= 5:
            stdout_str, stderr_str, completed, _exit_code, timing = res[0], res[1], res[2], res[3], dict(res[4] or {})
        elif isinstance(res, tuple) and len(res) == 4:
            stdout_str, stderr_str, completed, _exit_code = res
        else:
            stdout_str, stderr_str, completed = res  # type: ignore[misc]
        raw_output = (stdout_str or "") + "\n" + (stderr_str or "")

        # no ACSL preprocessing

        if not completed:
            return self._log_result(self._result(
                success=False,
                outcome="timed_out",
                proved=0,
                total=0,
                summary="Timeout",
                raw_output=raw_output,
                findings=[
                    {
                        "tool": self.name,
                        "severity": "error",
                        "message": "Frama-C timed out.",
                        "location": {"file": c_file_path},
                        "rule": None,
                    }
                ],
                native={
                    "completed": False,
                    "stdout": stdout_str,
                    "stderr": stderr_str,
                    "command": frama_c_command,
                    "cwd": workdir,
                    "use_acsl_import": False,
                    "acsl_import_path": None,
                    "c_file_path": c_file_path,
                    "rte": self.rte,
                    "solvers": list(solvers),
                    "wp_timeout": self.wp_timeout,
                    "cache": self.cache,
                    "inline_calls": self.inline_calls,
                    "timeout": timeout,
                    "process_real_s": timing.get("real"),
                    "process_user_s": timing.get("user"),
                    "process_sys_s": timing.get("sys"),
                    **native_extra,
                },
            ))

        return self._log_result(self._analyze_output(
            raw_output,
            c_file_path,
            frama_c_command,
            context=ctx,
            native_extra={
                "exit_code": _exit_code,
                "completed": completed,
                "cwd": workdir,
                "use_acsl_import": False,
                "acsl_import_path": None,
                "c_file_path": c_file_path,
                "rte": self.rte,
                "solvers": list(solvers),
                "wp_timeout": self.wp_timeout,
                "cache": self.cache,
                "inline_calls": self.inline_calls,
                "timeout": timeout,
                "process_real_s": timing.get("real"),
                "process_user_s": timing.get("user"),
                "process_sys_s": timing.get("sys"),
                **native_extra,
            },
        ))

    # -------------------------
    # Internal helpers
    # -------------------------

    def _log_result(self, result: CriticResult) -> CriticResult:
        metrics = result.get("metrics", {})
        total = metrics.get("total_goals", 0)
        counts = f"{metrics.get('proved_goals', 0)} of {total} goals proved. " if total else ""
        summary = str(result.get("summary") or "Verification completed.").splitlines()[0]
        if len(summary) > 300:
            summary = summary[:297] + "..."
        print(f"[framac-wp] {counts}{summary}", flush=True)
        return result

    def _bad_input(self, c_file_path: str, msg: str) -> CriticResult:
        return self._result(
            success=False,
            outcome="tool_error",
            proved=0,
            total=0,
            summary="Invalid critic input.",
            raw_output="",
            findings=[
                {
                    "tool": self.name,
                    "severity": "error",
                    "message": msg,
                    "location": {"file": c_file_path},
                    "rule": None,
                }
            ],
            native={"bad_input": True},
        )

    def _analyze_output(
        self,
        output: str,
        c_file_path: str,
        command: str,
        *,
        native_extra: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> CriticResult:
        native_base: Dict[str, Any] = {"command": command}
        if native_extra:
            native_base.update(native_extra)
        # A successful-looking summary cannot override a failed/missing process exit status.
        syntax_error = "syntax error" in output.lower()
        if "exit_code" in native_base and native_base["exit_code"] != 0:
            outcome = command_failure_outcome(native_base["exit_code"], output)
            if native_base["exit_code"] == 1 and outcome == "tool_error":
                findings = self._candidate_input_errors(output, c_file_path, context or {})
                if findings:
                    return self._result(
                        success=False, outcome="failed_verification", proved=0, total=0,
                        summary=findings[0]["message"], raw_output=output, findings=findings, native=native_base,
                    )
            if not syntax_error or outcome == "skipped":
                proved, total = self._extract_verified_goals(output)
                return self._result(
                    success=False, outcome=outcome, proved=proved, total=total,
                    summary=f"Frama-C process did not complete successfully (exit={native_base['exit_code']}).",
                    raw_output=output, findings=[], native=native_base,
                )
        if syntax_error or "invalid user input" in output.lower():
            cleaned = re.sub(r"\[kernel\].*?\n", "", output)
            return self._result(
                success=False,
                outcome="failed_verification" if syntax_error else "tool_error",
                proved=0,
                total=0,
                summary=f"Syntax error detected:\n{cleaned}",
                raw_output=output,
                findings=[
                    {
                        "tool": self.name,
                        "severity": "error",
                        "message": "Syntax error / invalid input.",
                        "location": {"file": c_file_path},
                        "rule": None,
                    }
                ],
                native=native_base,
            )

        if "fatal error" in output.lower():
            return self._result(
                success=False,
                outcome="tool_error",
                proved=0,
                total=0,
                summary=f"Fatal error detected:\n{output}",
                raw_output=output,
                findings=[
                    {
                        "tool": self.name,
                        "severity": "error",
                        "message": "Fatal error.",
                        "location": {"file": c_file_path},
                        "rule": None,
                    }
                ],
                native=native_base,
            )

        proved, total = self._extract_verified_goals(output)

        if self._has_timeouts(output):
            timeout_details, timeout_findings = self._extract_timeout_details(output, c_file_path)
            timeout_findings.extend(self._extract_unproved_details(output, c_file_path))
            result = self._result(
                success=False,
                outcome="timed_out",
                proved=proved,
                total=total,
                summary=timeout_details,
                raw_output=output,
                findings=timeout_findings,
                native={"timed_out_goals": True, **native_base},
            )
            result["reason"] = "proof_goal_timeout"
            return result

        if not re.search(r"Proved goals:\s*\d+\s*/\s*\d+", output) or not 0 <= proved <= total:
            return self._result(False, 0, 0, "Frama-C produced no valid proof summary.", output, [], native_base, outcome="tool_error")
        if total == 0:
            result = self._result(False, 0, 0, "No proof obligations were evaluated.", output, [], native_base, outcome="skipped")
            result["reason"] = "no_proof_obligations"
            return result
        findings = self._extract_unproved_details(output, c_file_path)
        if "Statement specifications not yet supported (skipped)." in output:
            findings.append({
                "tool": self.name,
                "severity": "error",
                "message": "Frama-C skipped unsupported statement specifications.",
                "location": {"file": c_file_path},
                "rule": None,
            })
        success = proved == total and not findings
        summary = "Verification succeeded." if success else "Verification failed."
        if not success and not findings:
            findings.append({
                "tool": self.name,
                "severity": "error",
                "message": "Not all goals proved; Frama-C did not report individual unproved goal identifiers. Inspect the raw proof output.",
                "location": {"file": c_file_path},
                "rule": None,
            })

        return self._result(
            success=success,
            proved=proved,
            total=total,
            summary=summary,
            raw_output=output,
            findings=findings,
            native=native_base,
        )

    def _candidate_input_errors(self, output: str, c_file_path: str, context: Dict[str, Any]) -> List[Finding]:
        if not re.search(r"(?m)^\[kernel\] Frama-C aborted: invalid user input\.\s*$", output):
            return []

        workdir = os.path.dirname(os.path.abspath(c_file_path))
        generated_paths = {
            os.path.normcase(os.path.realpath(context[key]))
            for key in ("generated_c_path", "generated_header_path")
            if context.get(key)
        }
        compiler_errors = [
            finding.get("message", "") for finding in context.get("compile_findings", [])
            if finding.get("severity") == "error"
        ]
        findings: List[Finding] = []
        for match in re.finditer(
            r"(?m)^\[kernel\][ \t]+(.+?):(\d+)(?::\d+)?:[ \t]+User Error:\s+"
            r"(Cannot resolve variable [A-Za-z_]\w*|Global [A-Za-z_]\w* was already defined at [^\r\n]+)",
            output,
        ):
            file, line, message = match.groups()
            diagnostic_path = os.path.normcase(os.path.realpath(os.path.join(workdir, file)))
            if diagnostic_path in generated_paths:
                findings.append({
                    "tool": self.name, "severity": "error",
                    "message": f"Frama-C: {message}",
                    "location": {"file": file, "line": int(line)},
                    "rule": "candidate_c_declaration",
                })
        for match in re.finditer(
            r"(?m)^\[kernel:annot-error\]\s+(.+?):(\d+)(?::\d+)?:\s+Failure:\s+"
            r"unbound logic variable ([A-Za-z_]\w*)\b", output
        ):
            file, line, symbol = match.groups()
            diagnostic_path = os.path.normcase(os.path.realpath(os.path.join(workdir, file)))
            # A supplied contract can also contain a typo; attribute its error to
            # the candidate only when compilation independently reports the same symbol.
            if diagnostic_path not in generated_paths and not any(
                re.search(rf"error:\s+['‘`]{re.escape(symbol)}['’`]\s+undeclared\b", message)
                for message in compiler_errors
            ):
                continue
            findings.append({
                "tool": self.name, "severity": "error",
                "message": f"Frama-C could not bind '{symbol}' referenced by ACSL.",
                "location": {"file": file, "line": int(line)},
                "rule": "unbound_logic_variable",
            })
        return findings

    def _extract_unproved_details(self, output: str, c_file_path: str) -> List[Finding]:
        """Keep individual failed/unknown obligations, including failed smoke tests."""
        findings: List[Finding] = []
        seen = set()
        for match in re.finditer(
            r"(?m)^\s*\[wp\]\s*\[(Failed|Unknown|Unproved)\]\s*"
            r"(?:\(([^)]+)\)\s*)?(\S+)", output
        ):
            status, detail, goal = match.groups()
            if goal in seen:
                continue
            seen.add(goal)
            smoke = "smoke" in goal
            label = re.search(r"_ensures_(.+)$", goal)
            rule = label.group(1) if label else goal
            message = (
                f"Smoke-test failure: {goal}. Possible unreachable code or inconsistent proof assumptions."
                if smoke else
                f"Proof goal {status.lower()}: {goal}. Not proved; this alone is not a counterexample."
            )
            location: Dict[str, Any] = {"file": c_file_path}
            following = output[match.end():].splitlines()[:2]
            for line in following:
                source = re.search(r"\[wp\]\s+(.+?):(\d+):", line)
                if source:
                    location = {"file": source.group(1), "line": int(source.group(2))}
                    break
            findings.append({
                "tool": self.name, "severity": "error", "rule": rule,
                "message": message, "location": location,
            })
        return findings

    def _has_timeouts(self, output: str) -> bool:
        m = re.search(r"(?m)^\s*Timeout:\s*(\d+)\b", output)
        if m:
            try:
                return int(m.group(1)) > 0
            except Exception:
                return True
        if re.search(r"(?m)^\s*Timeout\b", output):
            return True
        return "[Timeout]" in output

    def _extract_verified_goals(self, output: str) -> tuple[int, int]:
        try:
            proved_str = output.split("Proved goals:")[1].split("/")[0].strip()
            total_str = output.split("Proved goals:")[1].split("/")[1].strip().split("\n")[0].strip()
            return int(proved_str), int(total_str)
        except Exception:
            return 0, 0

    def _extract_timeout_details(self, output: str, c_file_path: str) -> tuple[str, List[Finding]]:
        timeout_lines: List[str] = []
        findings: List[Finding] = []

        # Modern WP prints individual IDs on '[wp] [Timeout]' lines. The long
        # -wp-status section alone may not repeat source locations for those IDs.
        goal_ids = list(dict.fromkeys(re.findall(r"(?m)^\s*\[wp\]\s*\[Timeout\]\s+(\S+)", output)))
        if goal_ids:
            try:
                with open(c_file_path, encoding="utf-8") as source:
                    contract_lines = source.read().splitlines()
            except OSError:
                contract_lines = []
            for goal_id in goal_ids:
                label = re.search(r"_ensures_(.+)$", goal_id)
                rule = label.group(1) if label else goal_id
                location: Dict[str, Any] = {"file": c_file_path}
                for index, line in enumerate(contract_lines, start=1):
                    if re.search(rf"\bensures\s+{re.escape(rule)}\s*:", line):
                        location["line"] = index
                        break
                findings.append({
                    "tool": self.name, "severity": "warning", "rule": rule,
                    "message": f"Proof goal timed out: {rule}. This is unproved, not evidence that the property is false.",
                    "location": location,
                })
            return f"Verification timed out on {len(goal_ids)} proof goal(s): " + ", ".join(f["rule"] for f in findings), findings

        for line in output.split("\n"):
            if "Goal" in line and "(file " in line:
                line_s = line.strip()
                timeout_lines.append(line_s)

                loc: Dict[str, Any] = {"file": c_file_path}
                m = re.search(r"line\s+(\d+)", line)
                if m:
                    loc["line"] = int(m.group(1))

                findings.append(
                    {
                        "tool": self.name,
                        "severity": "error",
                        "message": f"Timeout on: {line_s}",
                        "location": loc,
                        "rule": None,
                    }
                )

        if timeout_lines:
            summary = "Verification timed out. The following goals caused timeouts:\n" + "\n".join(timeout_lines)
        else:
            summary = "Verification timed out."
            findings.append({"tool": self.name, "severity": "warning", "message": "Proof timeout reported without individual goal identifiers.", "location": {"file": c_file_path}, "rule": "wp_timeout"})

        return summary, findings

    def _extract_inline_targets(self, interface_text: Any) -> List[str]:
        if not isinstance(interface_text, str) or not interface_text.strip():
            return []

        entry_block = None
        m = re.search(r"entry_functions\s*:\s*\{(.*?)\}", interface_text, re.DOTALL)
        if m:
            entry_block = m.group(1)

        def extract_names(text: str) -> List[str]:
            out: List[str] = []
            for line in text.splitlines():
                s = line.strip().rstrip(",;")
                if not s:
                    continue
                tokens = re.findall(r"([A-Za-z_]\w*)\s*\(", s)
                if tokens:
                    out.append(tokens[-1])
            return out

        if entry_block:
            names = extract_names(entry_block)
            if names:
                return names

        prototype_rx = re.compile(
            r"(?m)^\s*(?:extern\s+)?(?:static\s+)?[A-Za-z_]\w*(?:\s+[*\w]+)*\s+[A-Za-z_]\w*\s*\([^;]*\)\s*;\s*$"
        )
        matches = [m.group(0).strip() for m in prototype_rx.finditer(interface_text)]
        names: List[str] = []
        for sig in matches:
            tokens = re.findall(r"([A-Za-z_]\w*)\s*\(", sig)
            if tokens:
                names.append(tokens[-1])
        return names


    def _result(
        self,
        success: bool,
        proved: int,
        total: int,
        summary: str,
        raw_output: str,
        findings: List[Finding],
        native: Optional[Dict[str, Any]] = None,
        outcome: Optional[str] = None,
    ) -> CriticResult:
        score = 1.0 if success else (float(proved) / float(total) if total > 0 else 0.0)

        metrics: Dict[str, Any] = {
            "proved_goals": proved,
            "total_goals": total,
            "goals_ratio": f"{proved} / {total}",
        }
        if native is not None:
            metrics["native"] = native

        return {
            "tool": self.name,
            "outcome": outcome or ("passed" if success else "failed_verification"),
            "success": success,
            "score": score,
            "summary": summary,
            "metrics": metrics,
            "findings": findings,
            "raw_output": raw_output,
        }
