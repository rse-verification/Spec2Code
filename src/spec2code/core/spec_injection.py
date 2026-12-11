from __future__ import annotations

import re
from typing import Iterator, List

_PROTOTYPE_RX = re.compile(
    r"(?m)^\s*(?:extern\s+)?(?:static\s+)?[A-Za-z_]\w*(?:\s+[*\w]+)*\s+[A-Za-z_]\w*\s*\([^;]*\)\s*;\s*$"
)


_C_COMMENTS_AND_LITERALS = re.compile(r"""/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
_MODULE_ITEMS = re.compile(
    r"(?m)^[ \t]*#[ \t]*(?P<directive>[A-Za-z_]\w*)[ \t]*(?P<macro>[A-Za-z_]\w*)?"
    r"(?:[^\n]*\\\n)*[^\n]*"
    r"|^[ \t]*static[ \t]+[A-Za-z_]\w*(?:[ \t]+[A-Za-z_]\w*)*[ \t*]+"
    r"(?P<state>[A-Za-z_]\w*)(?:[ \t]*\[[^\]\n]*\])*[ \t]*(?:=[^;]*)?;"
    r"|[{}]"
)


def _mask_comments_and_literals(text: str) -> str:
    # Preserve offsets so declarations can be removed from the original text.
    return _C_COMMENTS_AND_LITERALS.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), text)


def _module_definitions(
    text: str, *, include_conditional: bool
) -> Iterator[tuple[tuple[str, str], tuple[int, int]]]:
    """Find macros and simple file-scope static objects in module state headers."""
    brace_depth = 0
    conditional_depth = 0
    for item in _MODULE_ITEMS.finditer(_mask_comments_and_literals(text)):
        directive = item["directive"]
        if directive in {"if", "ifdef", "ifndef"}:
            conditional_depth += 1
        elif directive == "endif":
            conditional_depth -= 1
        elif item[0] == "{":
            brace_depth += 1
        elif item[0] == "}":
            brace_depth -= 1
        elif brace_depth == 0 and (include_conditional or conditional_depth == 0):
            if directive == "define" and item["macro"]:
                yield ("macro", item["macro"]), item.span()
            elif item["state"]:
                yield ("state", item["state"]), item.span()


def _remove_header_include(lines: List[str], header_name: str) -> List[str]:
    include = re.compile(rf'^\s*#\s*include\s*["<](?:[^">]*/)?{re.escape(header_name)}[">]')
    return [line for line in lines if not include.match(line)]


def _inject_module_state_constants(c_code: str, header_name: str, header_content: str) -> str:
    if not header_content.strip():
        return c_code

    original_lines = c_code.splitlines()
    lines = _remove_header_include(original_lines, header_name)
    code = "\n".join(lines)
    header = "\n".join(header_content.splitlines()).rstrip()
    if header not in code:
        existing = {key for key, _ in _module_definitions(code, include_conditional=False)}
        matches = list(_module_definitions(header, include_conditional=True))
        for key, (start, end) in reversed(matches):
            if key in existing:
                header = header[:start] + header[end:]
    else:
        header = ""

    header = header.strip("\n")
    if not _mask_comments_and_literals(header).strip() or header in code:
        return c_code if lines == original_lines else code + "\n"

    insert_at = 0
    for i, line in enumerate(lines):
        if line.strip().startswith("#include"):
            insert_at = i + 1
        elif insert_at > 0:
            break

    injected = []
    injected.extend(lines[:insert_at])
    if insert_at > 0 and (injected and injected[-1].strip()):
        injected.append("")
    injected.append(header)
    injected.append("")
    injected.extend(lines[insert_at:])
    return "\n".join(injected).strip("\n") + "\n"


def extract_signature_from_interface(*, interface_text: str) -> str:
    if not isinstance(interface_text, str) or not interface_text.strip():
        raise ValueError("Interface text is empty; cannot extract function signature.")

    matches = [m.group(0).strip() for m in _PROTOTYPE_RX.finditer(interface_text)]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one function prototype in interface; found {len(matches)}.")
    return matches[0]


def _signature_to_definition_regex(signature: str) -> re.Pattern:
    sig = (signature or "").strip()
    if not sig.endswith(";"):
        raise ValueError("Extracted signature must end with ';'")
    sig = sig[:-1].strip()

    esc = re.escape(sig).replace(r"\ ", r"\s+")
    return re.compile(rf"(?m)^(?P<def>(?:static\s+)?{esc})\s*\{{")


def inject_formal_spec_before_definition(*, c_code: str, interface_text: str, formal_spec: str) -> str:
    if not isinstance(c_code, str) or not c_code.strip():
        raise ValueError("Empty C code from LLM.")
    if not isinstance(formal_spec, str) or not formal_spec.strip():
        raise ValueError("Empty formal spec.")

    signature = extract_signature_from_interface(interface_text=interface_text)
    rx = _signature_to_definition_regex(signature)
    matches = list(rx.finditer(c_code))
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one function definition match for extracted signature; found {len(matches)}."
        )

    m = matches[0]
    insert_at = m.start("def")
    return c_code[:insert_at] + formal_spec.strip() + "\n" + c_code[insert_at:]
