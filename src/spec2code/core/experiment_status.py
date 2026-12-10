"""Durable, human-readable projections of an experiment's run state."""

import csv
import html
import io
import json
import logging
import os
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from difflib import unified_diff
from pathlib import Path
from urllib.parse import quote


TERMINAL = {"accepted", "exhausted", "blocked", "interrupted"}
STATES = ("queued", "running", "accepted", "exhausted", "blocked", "interrupted")
FIELDS = (
    "case", "model", "sample", "status", "attempts", "phase", "elapsed_s",
    "initial_accepted", "accepted_at", "model_s", "critic_s", "stop_reason",
    "config", "evidence", "log", "report",
)
LINK_LABELS = {
    "config": "Config", "evidence": "Output JSON", "log": "Execution log", "report": "Open Spec2Code report",
    "attempt_evidence": "Attempt JSON",
}
_LOGGER = logging.getLogger(__name__)


def atomic_text(path: Path, text: str) -> None:
    handle = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path: Path, value) -> None:
    atomic_text(path, json.dumps(value, indent=2) + "\n")


def utc(timestamp):
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def progress(state: dict, *, root: Path | None = None) -> tuple[dict, list[dict], list[dict]]:
    rows = []
    pairs = {}
    updated = state["updated"]
    for item in state["trajectories"]:
        elapsed = (item.get("ended") or updated) - item["started"] if item.get("started") else 0
        row = {**item, "elapsed_s": round(max(0, elapsed), 1)}
        if root is not None and item.get("output") and item["status"] in TERMINAL:
            report = Path(item["output"]) / "reports" / "last-run.html"
            if (root / report).is_file():
                row["report"] = report.as_posix()
        rows.append(row)
        pair = pairs.setdefault((item["case"], item["model"]), {
            "case": item["case"], "model": item["model"], "scheduled": 0, "finished": 0,
            "initial_passes": 0, "passes_after_repair": 0, "blocked": 0, "interrupted": 0,
            "model_s_recorded": 0, "critic_s_recorded": 0,
        })
        pair["scheduled"] += 1
        pair["finished"] += item["status"] in TERMINAL
        pair["initial_passes"] += item.get("initial_accepted") is True
        pair["passes_after_repair"] += (item.get("accepted_at") or 0) > 0
        pair["blocked"] += item["status"] == "blocked"
        pair["interrupted"] += item["status"] == "interrupted"
        pair["model_s_recorded"] += item.get("model_s") or 0
        pair["critic_s_recorded"] += item.get("critic_s") or 0
    for pair in pairs.values():
        for field in ("model_s_recorded", "critic_s_recorded"):
            pair[field] = round(pair[field], 3)
    counts = Counter(row["status"] for row in rows)
    runs = state["sessions"]
    start = runs[0]["started"] if runs else None
    active = sum((session.get("ended") or updated) - session["started"] for session in runs)
    overview = {
        "run": state["run_id"], "mode": state["mode"],
        "scheduled": len(rows), "finished": sum(counts[name] for name in TERMINAL),
        **{name: counts[name] for name in STATES},
        "initial_requests_started": sum(row["attempts"] > 0 for row in rows),
        "repair_requests_started": sum(max(0, row["attempts"] - 1) for row in rows),
        "started_utc": utc(start), "last_update_utc": utc(updated),
        "elapsed_s": round((state.get("finished_at") or updated) - start, 1) if start else 0,
        "active_s": round(active, 1),
    }
    return overview, list(pairs.values()), rows


def _csv(fields, rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _table(fields, rows):
    headings = "".join(f"<th>{html.escape(field.replace('_', ' '))}</th>" for field in fields)
    body = []
    for row in rows:
        cells = []
        for field in fields:
            value = row.get(field)
            text = html.escape("" if value is None else str(value))
            if field in LINK_LABELS and value:
                text = f'<a href="{quote(value)}">{LINK_LABELS[field]}</a>'
            cells.append(f"<td>{text}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return f"<table><thead><tr>{headings}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _duration(seconds):
    hours, seconds = divmod(int(seconds), 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours}h {minutes:02}m {seconds:02}s"


def _queue_view(rows: list[dict], pairs: list[dict], max_attempts: int, deployment: dict) -> str:
    groups = {"Running": [], "Upcoming": [], "Finished": []}
    for pair in pairs:
        case, model = pair["case"], pair["model"]
        samples = [row for row in rows if (row["case"], row["model"]) == (case, model)]
        counts = Counter(sample["status"] for sample in samples)
        position = "Running" if counts["running"] else "Upcoming" if counts["queued"] else "Finished"
        groups[position].append({
            "case": case, "model": model, "programs": len(samples),
            "finished": pair["finished"], "queued": counts["queued"],
            "initial_passes": pair["initial_passes"], "accepted_after_repair": pair["passes_after_repair"],
            "not_accepted": counts["exhausted"], "blocked": counts["blocked"],
            "interrupted": counts["interrupted"], "requests_started": sum(sample["attempts"] for sample in samples),
            "worker_time": _duration(sum(sample["elapsed_s"] for sample in samples)),
        })

    return (
        f"<p><strong>{html.escape(deployment['model'])}</strong> · {html.escape(deployment['region'])}</p>"
        f"<p>{len(rows)} programs · up to {max_attempts - 1} repairs per program "
        f"· at most {len(rows) * max_attempts} model requests</p>"
        "<p>Use the same run directory to resume. Completed samples are kept. "
        "An interrupted sample is marked for review and is not automatically sent again.</p>"
        + "".join(f"<h2>{status} configurations</h2>{_table(tuple(items[0]), items)}"
                  for status, items in groups.items() if items)
    )


def _pilot_iterations(root: Path, rows: list[dict]) -> str:
    sections = []
    for row in rows:
        if not row["attempts"]:
            continue
        sample = (root / row["evidence"]).parent
        history = []
        diffs = []
        previous = None
        previous_outcomes = {}
        for path in sorted(sample.glob("attempt_[0-9][0-9][0-9]/output.json")):
            try:
                # The worker may publish while the pipeline is writing this file.
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            index = int(path.parent.name.removeprefix("attempt_"))
            label = "Initial (0)" if index == 0 else f"Repair {index}"
            critics = data.get("critics_results", [])
            outcomes = {
                critic["tool"]: critic.get("outcome") or (
                    "passed" if critic.get("success") else "failed"
                )
                for critic in critics
            }
            changes = [
                f"{tool}: {previous_outcomes.get(tool, 'not run')} → {outcomes.get(tool, 'not run')}"
                for tool in dict.fromkeys((*previous_outcomes, *outcomes))
                if previous_outcomes.get(tool) != outcomes.get(tool)
            ]
            verdict = data.get("critics_outcome") or ("passed" if data.get("critics_success") else "not accepted")
            history.append({
                "iteration": label,
                "verdict": data.get("error") or verdict.replace("_", " "),
                "critics": "; ".join(f"{key}: {value.replace('_', ' ')}" for key, value in outcomes.items()),
                "change": ("; ".join(changes).replace("_", " ") or "No critic verdict changed") if previous else "Baseline",
                "findings": sum(len(critic.get("findings") or []) for critic in critics) if critics else None,
                "model_s": round(data["llm_invocation_elapsed_s"], 2) if "llm_invocation_elapsed_s" in data else None,
                "elapsed_s": round(data["total_elapsed_time_attempt"], 2) if "total_elapsed_time_attempt" in data else None,
                "attempt_evidence": path.relative_to(root).as_posix(),
            })
            if previous:
                source_changes = []
                for key, name in (("code", "C source"), ("generated_header", "Header")):
                    old, new = previous.get(key), data.get(key)
                    if not isinstance(old, str) or not isinstance(new, str):
                        continue
                    delta = "\n".join(unified_diff(
                        old.splitlines(), new.splitlines(), fromfile=f"Previous {name}",
                        tofile=f"Current {name}", lineterm="",
                    ))
                    if delta:
                        source_changes.append(delta)
                if source_changes:
                    diff_text = html.escape("\n".join(source_changes))
                    diffs.append(f"<details><summary>{label}: C/header diff</summary><pre>{diff_text}</pre></details>")
            previous = data
            previous_outcomes = outcomes
        name = html.escape(f"{row['case']} · {row['model']} · sample {row['sample']}")
        if history:
            table = _table(tuple(history[0]), history)
            note = "<p>No repair attempts recorded for this trajectory.</p>" if len(history) == 1 and row["status"] in TERMINAL else ""
            sections.append(f"<h3>{name}</h3>{table}{note}{''.join(diffs)}")
        else:
            sections.append(f"<h3>{name}</h3><p>No completed iteration evidence yet.</p>")
    return "<h2>Pilot iterations</h2>" + ("".join(sections) or "<p>No pilot iterations recorded yet.</p>")


def publish(root: Path, state: dict) -> None:
    atomic_json(root / "state.json", state)
    overview, pairs, rows = progress(state, root=root)
    _publish_view(root / "progress.csv", _csv(FIELDS, rows))
    run = html.escape(overview["run"])
    current = [row for row in rows if row["status"] == "running"]
    phase = f"<h2>Currently running</h2>{_table(FIELDS, current)}" if current else ""
    iterations = _pilot_iterations(root, rows) if state["mode"] == "pilot" else ""
    configurations = (
        _queue_view(rows, pairs, state["max_attempts"], state["deployment"]) if state["mode"] == "queue"
        else f"<h2>Model × case</h2>{_table(tuple(pairs[0]) if pairs else (), pairs)}"
    )
    _publish_view(root / "status.html", f"""<!doctype html>
<html lang="en"><meta charset="utf-8">
<title>{run} — Spec2Code experiment</title>
<script>
setInterval(() => {{ if (!document.querySelector("details[open]")) location.reload(); }}, 10000);
</script>
<style>
body{{font:16px system-ui;margin:2rem;color:#17233c;background:#f7f9fc}}
table{{border-collapse:collapse;background:white;font-size:.88rem;margin-bottom:1.5rem}}
th,td{{border:1px solid #ccd4e0;padding:.4rem .55rem;text-align:left}}th{{background:#e8eef8}}
.scroll{{overflow-x:auto}} h1,h2{{margin:1rem 0 .4rem}} a{{color:#1654ab}}
pre{{overflow:auto;max-height:24rem;background:white;padding:.75rem}} summary{{cursor:pointer}}
</style>
<h1>{run}</h1>
<p><strong>{overview['finished']} / {overview['scheduled']} trajectories finished</strong>
 · {overview['running']} running · {overview['queued']} queued</p>
<p>Elapsed {_duration(overview['elapsed_s'])} · Active {_duration(overview['active_s'])}
 · Last update {overview['last_update_utc']}</p><p><a href="progress.csv">Download CSV</a></p>
<div class="scroll">{phase}
{configurations}
<h2>Overview</h2>{_table(("metric", "value"), ({"metric": key, "value": val} for key, val in overview.items()))}
<h2>Trajectories</h2>{_table(FIELDS, rows)}{iterations}</div></html>""")


def _publish_view(path: Path, text: str) -> None:
    try:
        atomic_text(path, text)
    except PermissionError:
        _LOGGER.warning("Could not update %s; close any program holding it open.", path)


def export_workbook(root: Path) -> Path:
    try:
        from openpyxl import Workbook
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Workbook export requires openpyxl (install requirements.txt).") from exc

    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    overview, pairs, rows = progress(state, root=root)
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, fields, records in (
        ("Overview", ("metric", "value"), [{"metric": key, "value": val} for key, val in overview.items()]),
        ("Model x case", tuple(pairs[0]) if pairs else (), pairs),
        ("Trajectories", FIELDS, rows),
    ):
        sheet = workbook.create_sheet(title)
        sheet.append(list(fields))
        for record in records:
            sheet.append([record.get(key) for key in fields])
            for index, key in enumerate(fields, 1):
                cell = sheet.cell(sheet.max_row, index)
                # Always render text as text, including diagnostics written by tools.
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                if key in LINK_LABELS and cell.value:
                    cell.hyperlink = "../" + quote(cell.value)
                    if key == "report":
                        cell.value = LINK_LABELS[key]
                    cell.style = "Hyperlink"
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for index, key in enumerate(fields, 1):
            sheet.column_dimensions[get_column_letter(index)].width = 38 if key in {"model", "phase", "stop_reason", "value"} else 20
    folder = root / "reports"
    folder.mkdir(exist_ok=True)
    stamp = datetime.fromtimestamp(time.time(), timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    path = folder / f"progress-{stamp}.xlsx"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        workbook.save(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
