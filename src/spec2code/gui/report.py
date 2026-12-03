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

from spec2code.workspace import WorkspacePaths

logger = logging.getLogger(__name__)


def find_latest_sample_output(output_root: str) -> str | None:
    latest_path = None
    latest_mtime = -1.0

    for root, _, files in os.walk(output_root):
        if "output.json" not in files:
            continue

        base = os.path.basename(root)
        if not base.startswith("sample_"):
            continue

        path = os.path.join(root, "output.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue

        if mtime > latest_mtime:
            latest_mtime = mtime
            latest_path = path

    return latest_path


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
        with latest_output_json.open("r", encoding="utf-8") as f:
            data = json.load(f)

        # The live Results page must also find custom outputs outside the shared
        # output root. Write atomically so readers never see a partial snapshot.
        snapshot = {"path": str(latest_output_json.resolve()),
                    "mtime": latest_output_json.stat().st_mtime, "data": data}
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
            data=data,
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
