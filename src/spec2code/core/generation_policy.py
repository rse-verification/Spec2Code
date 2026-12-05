"""Resolve the optional generation policy and render its prompt instructions."""

import re
from typing import Any


_RESTRICTED = {
    "functions": "entry-only",
    "loops": "forbid",
    "annotations": "none",
    "assertions": "none",
    "include_headers": True,
    "include_verification_header": False,
}
_MODULAR = {**_RESTRICTED, "functions": "static-helpers"}
_VERIFIED = {**_MODULAR, "annotations": "helpers", "assertions": "acsl"}
PRESETS = {
    "restricted": _RESTRICTED,
    "modular-c": _MODULAR,
    "modular-verified": _VERIFIED,
    "loop-verified": {**_VERIFIED, "loops": "invariants"},
    "custom": _RESTRICTED,
}
_FUNCTIONS = {
    "entry-only": "Define only the entry functions required by the interface; do not define helpers.",
    "static-helpers": "Static helper functions are allowed. Do not add any public API.",
}
_LOOPS = {
    "forbid": "Do not use loops.",
    "allow": "Loops are allowed.",
    "invariants": "Every loop must have an ACSL loop invariant, loop assigns and a loop variant.",
}
_ANNOTATIONS = {
    "none": "Do not write ACSL contracts, invariants or other annotations except explicitly allowed assertions.",
    "helpers": "Give each static helper a precise ACSL contract on its definition, including assigns, ensures and any necessary requires. Do not add contracts to public entry functions.",
}
_ASSERTIONS = {
    "none": "Do not emit runtime or ACSL assertions.",
    "runtime": "Runtime assert is allowed; do not emit ACSL assertions.",
    "acsl": "ACSL assertions are allowed; do not emit runtime assert.",
    "both": "Runtime assert and ACSL assertions are allowed.",
}
_CHOICES = {
    "functions": _FUNCTIONS, "loops": _LOOPS,
    "annotations": _ANNOTATIONS, "assertions": _ASSERTIONS,
}


def resolve_policy(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("generation_policy must be an object.")
    preset = value.get("preset", "custom")
    if not isinstance(preset, str) or preset not in PRESETS:
        raise ValueError(f"Unknown generation_policy preset: {preset!r}.")
    policy = {"preset": preset, **PRESETS[preset]}
    for key, setting in value.items():
        if key not in policy:
            raise ValueError(f"Unknown generation_policy option: {key}.")
        if key in _CHOICES and (not isinstance(setting, str) or setting not in _CHOICES[key]):
            raise ValueError(f"Invalid generation_policy.{key}: {setting!r}.")
        if key.startswith("include_") and type(setting) is not bool:
            raise ValueError(f"generation_policy.{key} must be a boolean.")
        if preset != "custom" and setting != policy[key]:
            raise ValueError("Use the custom generation_policy preset to change individual options.")
        policy[key] = setting
    return policy


def uses_acsl(policy: dict[str, Any]) -> bool:
    return (
        policy["annotations"] == "helpers" or policy["loops"] == "invariants"
        or policy["assertions"] in {"acsl", "both"}
    )


def prompt_instructions(policy: dict[str, Any]) -> str:
    instructions = [
        "4) Generation policy (mandatory):",
        *[f"   - {choices[policy[key]]}" for key, choices in _CHOICES.items()],
    ]
    if policy["annotations"] == "helpers":
        instructions.append("   - Put each helper contract in one /*@ ... */ block immediately before the static definition.")
    if policy["assertions"] in {"runtime", "both"}:
        instructions.append("   - For runtime assert, <assert.h> is allowed even if absent from the manifest. Keep assertion expressions free of side effects.")
    if not policy["include_headers"]:
        instructions.append("   - Header bodies are omitted; use only symbols identified by the supplied interface and header descriptions.")
    instructions.extend([
        "5) Never change or reproduce supplied entry-point contracts. Do not write ACSL in the generated header.",
        "   Do not use admits, axioms, axiomatic blocks, lemmas, assumptions or specification stubs.",
    ])
    return "\n".join(instructions)


# Scan comments before injecting trusted project inputs. This is a conservative
# syntax guard, not an ACSL parser or a substitute for checking WP evidence.
_C_TOKENS = re.compile(r''' "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' | // [^\n]* | /\* .*? \*/ ''', re.X | re.S)
_STATIC_DEFINITION = re.compile(r"\s*static\b[^;{}]*\([^;{}]*\)\s*\{")
_CLAUSE_TOKEN = re.compile(r"\\(?:forall|exists|let)\b|\bloop\s+(?:invariant|assigns|variant)\b|[\[\]();]|[a-zA-Z_]\w*")


def _clauses(body: str) -> list[str]:
    """Identify clause heads, ignoring semicolons within quantified expressions."""
    clauses = []
    depth = binders = 0
    head = True
    for token in _CLAUSE_TOKEN.findall(body):
        if head:
            clauses.append(" ".join(token.split()))
            head = False
        if token in {"(", "["}:
            depth += 1
        elif token in {")", "]"}:
            depth -= 1
        elif depth == 0:
            if token.startswith("\\"):
                binders += 1
            elif token == ";":
                if binders:
                    binders -= 1
                else:
                    head = True
    return clauses


def annotation_violation(policy: dict[str, Any], source: str, header: str) -> str | None:
    for artifact, text in (("C source", source), ("header", header)):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"(?:\\|\?\?/)\n", "", text)
        for token in _C_TOKENS.finditer(text):
            comment = token.group()
            if not comment.startswith(("/*@", "//@")):
                continue
            body = comment[3:-2].strip() if comment.startswith("/*") else comment[3:].strip()
            if artifact == "header" or not uses_acsl(policy):
                return f"Generated ACSL is not allowed in the {artifact}."
            # Limit annotation forms; Frama-C remains responsible for parsing
            # clauses, legal attachment, and proving the resulting obligations.
            if "#" not in body and not re.search(r"\b(?:admit|check)\s+(?:requires|ensures|assert|invariant|loop)\b", body):
                clauses = set(_clauses(body))
                if clauses == {"assert"} and policy["assertions"] in {"acsl", "both"}:
                    continue
                if clauses and clauses <= {"loop invariant", "loop assigns", "loop variant"} and policy["loops"] == "invariants":
                    continue
                if clauses and clauses <= {"requires", "ensures", "assigns"}:
                    if policy["annotations"] == "helpers" and _STATIC_DEFINITION.match(text, token.end()):
                        continue
            return f"Generated ACSL does not match the selected policy in the {artifact}: {body[:80]}"
    return None
