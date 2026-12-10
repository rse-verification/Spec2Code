from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import webbrowser
from pathlib import Path

from spec2code.core.pipeline_executor import _llm_output_dir_name
from spec2code.workspace import WorkspacePaths

logger = logging.getLogger(__name__)


def _read_result(path: Path) -> dict:
    try:
        if not path.is_symlink():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def pipeline_report_samples(output_root: Path, *, anchor: tuple[Path, dict] | None = None) -> list[dict]:
    """Read the recorded model/sample matrix, excluding leftover files from earlier runs."""
    pipeline = _read_result(output_root / "output_pipeline.json")
    models = pipeline.get("llms_used")
    if not isinstance(models, list):
        return []

    samples = []
    for model in models:
        if not isinstance(model, str) or not isinstance(entries := pipeline.get(model), dict):
            continue
        model_dir = output_root / _llm_output_dir_name(model)
        if model_dir.is_symlink():
            continue
        for index, result in entries.items():
            if not index.isascii() or not index.isdecimal() or len(index) > 9 or not isinstance(result, dict):
                continue
            sample_dir = model_dir / f"sample_{int(index):03d}"
            if sample_dir.is_symlink():
                continue
            samples.append({"path": str(sample_dir / "output.json"), "model": model, "result": result})

    # A newer, partially written run may coexist with the last completed aggregate.
    if anchor and not any(Path(sample["path"]) == anchor[0] and sample["result"] == anchor[1] for sample in samples):
        return []

    for sample in samples:
        sample_dir = Path(sample["path"]).parent
        history = {}
        attempts = sample["result"].get("generation_attempts")
        if isinstance(attempts, list):
            for index, summary in enumerate(attempts[:-1]):
                iteration = summary.get("generation_iteration", index) if isinstance(summary, dict) else index
                if type(iteration) is not int or iteration < 0:
                    continue
                attempt_dir = sample_dir / f"attempt_{iteration:03d}"
                if not attempt_dir.is_symlink():
                    attempt = _read_result(attempt_dir / "output.json")
                    if attempt:
                        history[str(index)] = attempt
        if history:
            sample["history"] = history
    return samples


def write_last_run_html(*, index_path: Path, output_path: Path, data: dict, asset_version: str | None = None) -> None:
    with index_path.open("r", encoding="utf-8") as f:
        html = f.read()

    payload = json.dumps(data, ensure_ascii=False)
    # HTML script end tags are case-insensitive. Escape '<' in all embedded
    # source/prompt strings without changing the data decoded by JavaScript.
    payload = payload.replace("<", "\\u003c")
    injection = f"<script>window.__PIPELINE_DATA__ = {payload};</script>\n"

    if "</head>" in html:
        html = html.replace("</head>", injection + "</head>", 1)
    else:
        html = injection + html

    if asset_version:
        for name in ("runner.css", "results.js", "theme.js", "analytics.js", "analytics.css"):
            attribute = "href" if name.endswith(".css") else "src"
            html = html.replace(f'{attribute}="{name}"', f'{attribute}="{name}?v={asset_version}"')

    with output_path.open("w", encoding="utf-8") as f:
        f.write(html)


def open_in_browser(url: str) -> bool:
    try:
        opened = webbrowser.open(url)
        if opened:
            return True
    except Exception:
        pass

    candidates = [
        ["wslview", url],
        ["xdg-open", url],
        ["powershell.exe", "-NoProfile", "-Command", f"Start-Process '{url}'"],
        ["cmd.exe", "/c", "start", "", url],
    ]

    for cmd in candidates:
        try:
            subprocess.run(cmd, check=False)
            return True
        except Exception:
            continue

    return False


def render_last_run_report(
    *,
    latest_output_json: Path,
    open_in_browser: bool = False,
    samples: list[dict] | None = None,
) -> None:
    gui_dir = Path(__file__).resolve().parent
    repo_root = Path(__file__).resolve().parents[3]
    output_root = WorkspacePaths.from_env(repo_root=repo_root).output
    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    index_path = gui_dir / "results.html"
    output_path = reports_dir / "last-run.html"

    if not index_path.exists():
        logger.warning("GUI results template not found at %s", index_path)
        return

    try:
        data = samples[-1]["result"] if samples else _read_result(latest_output_json)
        if not data:
            return

        # The live Results page must also find custom outputs outside the shared
        # output root. Write atomically so readers never see a partial snapshot.
        snapshot = {"path": str(latest_output_json.resolve()),
                    "mtime": latest_output_json.stat().st_mtime, "data": data}
        if samples:
            snapshot["samples"] = samples
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=reports_dir, delete=False) as f:
                temporary = Path(f.name)
                json.dump(snapshot, f, ensure_ascii=False)
            os.replace(temporary, reports_dir / "latest-run.json")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

        # Live and offline results share the same template and renderer.
        for name in ("runner.css", "results.js", "theme.js", "analytics.js", "analytics.css"):
            shutil.copy2(gui_dir / name, reports_dir / name)

        write_last_run_html(
            index_path=index_path,
            output_path=output_path,
            data={"result": data, "samples": samples} if samples else data,
            asset_version=str(int(time.time())),
        )

        if open_in_browser:
            url = output_path.resolve().as_uri()
            if globals()["open_in_browser"](url):
                logger.info("Opened GUI: %s", url)
            else:
                logger.info("Open this file manually: %s", output_path)
        else:
            logger.info("Report written to: %s", output_path)

    except Exception as exc:
        logger.exception("Failed to generate or open GUI report: %s", exc)
