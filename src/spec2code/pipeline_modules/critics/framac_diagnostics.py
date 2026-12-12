"""Attribute Frama-C parser failures to the generated artifacts when supported by evidence."""

import re
from pathlib import Path
from typing import Any

from spec2code.core.spec_injection import _mask_comments_and_literals, _module_definitions
from spec2code.pipeline_modules.critics.critics_interface import Finding


_C_DIAGNOSTIC = re.compile(
    r"(?m)^\[kernel\][ \t]+(.+?):(\d+)(?::\d+)?:[ \t]+User Error:\s+"
    r"(Cannot resolve variable [A-Za-z_]\w*|Global [A-Za-z_]\w* was already defined at [^\r\n]+"
    r"|implicit cast: cast from [^\r\n]+)"
)
_ACSL_DIAGNOSTIC = re.compile(
    r"(?m)^\[kernel:annot-error\]\s+(.+?):(\d+)(?::\d+)?:\s+Failure:\s+"
    r"unbound logic variable ([A-Za-z_]\w*)\b"
)
_INCLUDE = re.compile(r'(?m)^[ \t]*#[ \t]*include[ \t]*["<]([^">\n]+)[">]')


def _early_contract_include(paths: set[Path], contract: Path, symbol: str) -> dict[str, str | int] | None:
    for path in sorted(paths):
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        masked = _mask_comments_and_literals(source)
        definition = next(
            (start for key, (start, _) in _module_definitions(source, include_conditional=False)
             if key == ("state", symbol)),
            None,
        )
        if definition is None:
            continue
        for include in _INCLUDE.finditer(source, 0, definition):
            if "#" in masked[include.start():include.end()] and (path.parent / include[1]).resolve() == contract:
                return {"file": str(path), "line": source.count("\n", 0, include.start()) + 1}
    return None


def candidate_input_findings(tool: str, output: str, c_file_path: str, context: dict[str, Any]) -> list[Finding]:
    if not re.search(r"(?m)^\[kernel\] Frama-C aborted: invalid user input\.\s*$", output):
        return []

    workdir = Path(c_file_path).resolve().parent
    generated = {
        Path(context[key]).resolve()
        for key in ("generated_c_path", "generated_header_path")
        if context.get(key)
    }
    compiler_errors = [
        finding.get("message", "") for finding in context.get("compile_findings", [])
        if finding.get("severity") == "error"
    ]
    findings: list[Finding] = []
    for file, line, message in _C_DIAGNOSTIC.findall(output):
        if (workdir / file).resolve() in generated:
            findings.append({
                "tool": tool, "severity": "error",
                "message": f"Frama-C: {message}",
                "location": {"file": file, "line": int(line)},
                "rule": "candidate_c_declaration",
            })
    for file, line, symbol in _ACSL_DIAGNOSTIC.findall(output):
        diagnostic = (workdir / file).resolve()
        location = {"file": file, "line": int(line)}
        message = f"Frama-C could not bind '{symbol}' referenced by ACSL."
        if diagnostic not in generated and not any(
            re.search(rf"error:\s+['‘`]{re.escape(symbol)}['’`]\s+undeclared\b", error)
            for error in compiler_errors
        ):
            # A supplied contract can contain a typo. An early include in generated
            # code is repairable only when that code also declares the symbol later.
            include_location = _early_contract_include(generated, diagnostic, symbol)
            if include_location is None:
                continue
            location = include_location
            message = (
                f"Generated code includes '{diagnostic.name}' before declaring '{symbol}', "
                f"which the contract references at line {line}."
            )
        findings.append({
            "tool": tool, "severity": "error", "message": message,
            "location": location, "rule": "unbound_logic_variable",
        })
    return findings
