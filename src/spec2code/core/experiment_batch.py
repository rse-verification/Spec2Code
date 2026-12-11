"""Prepare and execute frozen experiments one durable trajectory at a time."""

import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from spec2code.core.experiment_status import TERMINAL, atomic_json, atomic_text, publish
from spec2code.core.pipeline_executor import _llm_output_dir_name
from spec2code.pipeline_modules.config_loader import load_and_prepare_configs
from spec2code.pipeline_modules.critics.critics_vernfr import BUNDLED_VERNFR_SCRIPTS


CASES = ("cruise-control", "sgmm", "sfld", "brak")
MODELS = {
    "astra": "gpt-6.2-astra",
    "fable": "claude-fable-5-2",
    "carbon": "gemini-4-carbon",
    "qwen": "Qwen/Qwen3.5-0.8B",
    "llama": "meta-llama/Llama-3.2-1B-Instruct",
    "gpt-oss": "openai/gpt-oss-120b",
}
BEDROCK_GPT_OSS = "bedrock/openai.gpt-oss-120b-1:0"
BEDROCK_QUEUE_REGION = "eu-west-1"
CRITICS = ("compile", "test-execution", "framac-wp", "cppcheck-misra", "vernfr-control-flow", "vernfr-data-flow")
SOLVERS = ("alt-ergo", "cvc5", "yices", "z3")
REPO_ROOT = Path(__file__).resolve().parents[3]
_REQUEST = re.compile(r"^(?:\[\d\d:\d\d:\d\d\] )? *\[program \d+/\d+\] attempt (\d+)/\d+ \| prompt ->")
_CRITIC = re.compile(r"^\[critics\] \d+/\d+ start: ([\w-]+)")
_AWS_SSO_EXPIRED = "botocore.exceptions.TokenRetrievalError: Error when retrieving token from sso: Token has expired"


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _case_config(source: Path, case: str, root: Path) -> dict:
    original, = _read_json(source)
    loaded, = load_and_prepare_configs(str(source), solvers=list(SOLVERS))
    if set(loaded.critics) != set(CRITICS):
        raise ValueError(f"{case}: expected the six protocol critics.")
    cfg = {
        **original, "natural_spec_path": loaded.natural_spec_path, "interface_path": loaded.interface_path,
        "headers_dir": loaded.headers_dir, "include_dirs": loaded.include_dirs,
        "critics": list(CRITICS), "output_folder": str(root), "timeout_s": 600,
        "temperature": 0.7, "selected_prompt_template": "zero-shot",
        "n_programs_generated": 1, "max_generation_iterations": 4,
        "critic_options": loaded.critic_options,
        "generation_policy": {
            "preset": "custom", "functions": "static-helpers", "loops": "allow",
            "include_verification_header": case in {"sgmm", "sfld"},
        },
    }
    # Prepared critic options already contain resolved compatibility settings.
    for key in ("test_harness_path", "verification_header_path"):
        cfg.pop(key, None)
    if case == "cruise-control":
        cfg["headers_manifest"]["cruise_control_contracts.h"] = "Supplied entry-point ACSL contracts."
    for name, timeout in zip(CRITICS, (60, 60, 600, 600, 180, 180)):
        cfg["critic_options"].setdefault(name, {})["timeout"] = timeout
    compile_opts = cfg["critic_options"]["compile"]
    if not compile_opts.get("test_harness_path"):
        raise ValueError(f"{case}: the native test harness is missing.")
    wp = cfg["critic_options"]["framac-wp"]
    if not wp.get("verification_header_template_path"):
        raise ValueError(f"{case}: the verification header is missing.")
    wp.pop("inline-calls", None)
    wp.pop("inline_calls", None)
    wp.pop("framac_wp_no_let", None)
    wp.update(wp_timeout=10, model="real", cache="none", rte=True, smoke_tests=True, solvers=list(SOLVERS))
    misra = cfg["critic_options"]["cppcheck-misra"]
    misra.setdefault("misra_rules_path", str(REPO_ROOT / "src/spec2code/pipeline_modules/critics/misra_rules_2012.txt"))
    misra["cppcheck_platform"] = "unix64"
    for kind, script in BUNDLED_VERNFR_SCRIPTS.items():
        cfg["critic_options"][f"vernfr-{kind}"] = {
            "script_path": str(script), "interface_path": loaded.interface_path, "timeout": 180,
        }
    return cfg


def _files_under(path: Path):
    if path.is_file():
        return [path.resolve()]
    if not path.is_dir():
        raise FileNotFoundError(path)
    return [
        item.resolve() for item in path.rglob("*")
        if item.is_file() and not {".git", "__pycache__"}.intersection(item.relative_to(path).parts)
    ]


def _assets(cfg: dict):
    paths = [cfg["natural_spec_path"], cfg["interface_path"], cfg["headers_dir"], *cfg["include_dirs"]]
    case_dir = Path(cfg["natural_spec_path"]).parent
    for path in (case_dir / "tests", case_dir / (Path(cfg["interface_path"]).stem + ".c")):
        if path.exists():
            paths.append(path)
    for options in cfg["critic_options"].values():
        for key in ("test_harness_path", "verification_header_template_path", "misra_rules_path", "script_path", "interface_path"):
            if options.get(key):
                paths.append(options[key])
    return {path for candidate in paths for path in _files_under(Path(candidate))}


def prepare(root: Path, cases_dir: Path, providers: Path, *, mode: str, revision: str, repairs: int | None = None) -> None:
    root = root.resolve()
    if root.exists():
        raise FileExistsError(f"Choose a new run directory: {root}")
    provider_text = providers.read_text(encoding="utf-8")
    # Validate aliases before reserving a destination.
    from spec2code.core.experiment_models import validate_registry

    validate_registry(provider_text, MODELS)
    if repairs is not None and (mode != "queue" or not 0 <= repairs <= 998):
        raise ValueError("--repairs must be between 0 and 998 and requires queue mode.")
    cases = CASES[:1] if mode == "pilot" else CASES
    samples = 1 if mode == "pilot" else 10
    max_attempts = {"pilot": 1, "cohort": 4, "queue": 1 + (5 if repairs is None else repairs)}[mode]
    models = {"gpt-oss": BEDROCK_GPT_OSS} if mode == "queue" else MODELS
    chosen = {
        case: _case_config(cases_dir.resolve() / f"{case}.json", case, root)
        for case in cases
    }
    source_assets = {path for cfg in chosen.values() for path in _assets(cfg)}
    root.mkdir(parents=True)
    (root / "frozen").mkdir()
    atomic_text(root / "frozen/providers.yaml", provider_text)
    trajectories = []
    for case, cfg in chosen.items():
        for model in models:
            target = models[model] if mode == "queue" else model
            for sample in range(samples):
                key = Path(case, model, f"sample-{sample:03d}")
                pathname = Path(f"configs/{key}.json")
                output = Path("results") / key
                evidence = output / _llm_output_dir_name(target) / "sample_000"
                (root / pathname).parent.mkdir(parents=True, exist_ok=True)
                config = {
                    **cfg, "name": key.as_posix(), "llms_used": [target],
                    "output_folder": str(root / output),
                    "max_generation_iterations": max_attempts,
                }
                atomic_json(root / pathname, [config])
                trajectories.append({
                    "case": case, "model": model, "sample": sample,
                    "status": "queued", "attempts": 0, "phase": "",
                    "config": pathname.as_posix(), "output": output.as_posix(),
                    "evidence": (evidence / "output.json").as_posix(),
                    "log": (output / "execution.log").as_posix(),
                })
        prepared, = load_and_prepare_configs(str(root / trajectories[-1]["config"]), solvers=list(SOLVERS))
        atomic_text(root / "frozen" / f"{case}-prompt.txt", prepared.filled_prompt)
    frozen = _files_under(root / "configs") + _files_under(root / "frozen")
    code = [
        path for path in _files_under(REPO_ROOT / "src/spec2code") if path.name != "last-run.html"
    ] + _files_under(REPO_ROOT / "tools/nfrcheck/scripts")
    code.extend((REPO_ROOT / "prompts/zero-shot.txt", REPO_ROOT / "spec2code.opam"))
    hashes = {str(path): _sha(path) for path in sorted(source_assets | set(frozen) | set(code))}
    deployment = {"model": BEDROCK_GPT_OSS, "region": BEDROCK_QUEUE_REGION} if mode == "queue" else None
    if deployment:
        path = root / "frozen/bedrock.json"
        atomic_json(path, deployment)
        hashes[str(path)] = _sha(path)
    atomic_json(root / "manifest.json", {
        "schema": 1, "mode": mode, "revision": revision, "cases": list(cases), "models": models,
        "samples_per_pair": samples, "max_attempts": max_attempts, "sha256": hashes,
    })
    publish(root, {
        "run_id": root.name, "mode": mode, "updated": time.time(),
        "sessions": [], "trajectories": trajectories, "max_attempts": max_attempts, "deployment": deployment,
    })


def verify_frozen(root: Path) -> None:
    manifest = _read_json(root / "manifest.json")
    for name, expected in manifest["sha256"].items():
        if not Path(name).is_file() or _sha(Path(name)) != expected:
            raise ValueError(f"Frozen file is missing or changed: {name}")


def _apply_log(item: dict, line: str) -> bool:
    request = _REQUEST.search(line)
    if request:
        item.update(attempts=int(request.group(1)), phase="Model request")
        return True
    critic = _CRITIC.search(line)
    if critic:
        item["phase"] = critic.group(1)
        return True
    return False


def _final_result(root: Path, item: dict) -> bool:
    path = root / item["evidence"]
    if not path.is_file():
        return False
    try:
        final = _read_json(path)
    except (OSError, ValueError):
        return False
    attempts = final.get("generation_attempts")
    if not isinstance(attempts, list) or not attempts:
        return False
    stop = final.get("generation_stop_reason", "")
    accepted = final.get("critics_success") is True
    if accepted:
        status = "accepted"
    elif stop in {"critic_infrastructure_failure", "no_critics_selected"}:
        status = "blocked"
    else:
        status = "exhausted"
    model_times = [attempt["llm_invocation_elapsed_s"] for attempt in attempts if "llm_invocation_elapsed_s" in attempt]
    critic_times = [
        result["elapsed_time_s"] for attempt in attempts for result in attempt.get("critics_results", [])
        if "elapsed_time_s" in result
    ]
    item.update(
        status=status, phase="", attempts=len(attempts), stop_reason=stop,
        initial_accepted=attempts[0].get("critics_success"),
        accepted_at=len(attempts) - 1 if accepted else None,
        model_s=round(sum(model_times), 3) if model_times else None,
        critic_s=round(sum(critic_times), 3) if critic_times else None,
    )
    return True


def _recover(root: Path, state: dict) -> None:
    last_update = state["updated"]
    for session in state["sessions"]:
        session.setdefault("ended", last_update)
    for item in state["trajectories"]:
        if item["status"] != "running":
            continue
        path = root / item["log"]
        if path.is_file():
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    _apply_log(item, line)
        if not _final_result(root, item):
            item.update(status="interrupted", phase="", stop_reason="pipeline_interrupted; request outcome may be unknown")
        item["ended"] = last_update


def _save(root: Path, state: dict) -> None:
    state["updated"] = time.time()
    publish(root, state)


def _run_trajectory(root: Path, item: dict, state: dict, lock_fd: int) -> None:
    output = root / item["output"]
    output.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ, "SPEC2CODE_LLM_CONFIG": str(root / "frozen/providers.yaml"),
        "SPEC2CODE_OUTPUT_ROOT": str(output), "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": os.pathsep.join(filter(None, [str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH")])),
    }
    if state["mode"] == "queue":
        env["AWS_REGION"] = _read_json(root / "frozen/bedrock.json")["region"]
        env["AWS_MAX_ATTEMPTS"] = "1"
    cmd = [sys.executable, "-m", "spec2code.cli.run_pipeline", "--no-open-report", "--config", str(root / item["config"])]
    with (root / item["log"]).open("x", encoding="utf-8", buffering=1) as log:
        try:
            child = subprocess.Popen(
                cmd, cwd=REPO_ROOT, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", pass_fds=(lock_fd,),
            )
        except OSError as exc:
            log.write(f"Pipeline could not start: {exc}\n")
            item.update(status="blocked", phase="", stop_reason="pipeline_spawn_failed")
            return
        lines: queue.SimpleQueue = queue.SimpleQueue()

        def capture():
            try:
                with child.stdout as stream:
                    for line in stream:
                        lines.put(line)
            finally:
                lines.put(None)

        reader = threading.Thread(target=capture, daemon=True)
        reader.start()
        expired_sso = False
        try:
            heartbeat = time.monotonic()
            while True:
                try:
                    line = lines.get(timeout=10)
                except queue.Empty:
                    _save(root, state)
                    heartbeat = time.monotonic()
                    continue
                if line is None:
                    break
                log.write(line)
                if state["mode"] == "queue" and line.startswith(_AWS_SSO_EXPIRED):
                    expired_sso = True
                if _apply_log(item, line) or time.monotonic() - heartbeat >= 10:
                    _save(root, state)
                    heartbeat = time.monotonic()
            returncode = child.wait()
        except BaseException:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            raise
        finally:
            reader.join()
    if not _final_result(root, item):
        stop_reason = "aws_sso_expired" if expired_sso else f"pipeline_exit_{returncode}; inspect execution log"
        item.update(status="blocked", phase="", stop_reason=stop_reason)


def run(root: Path, *, audit: dict, model: str | None = None) -> None:
    if os.name != "posix":
        raise RuntimeError("Run the worker on Linux (or inside WSL2).")
    import fcntl

    root = root.resolve()
    with (root / ".worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("A worker or its pipeline process still owns this run.") from exc
        verify_frozen(root)
        for filename, value in audit.items():
            path = root / filename
            if not path.exists():
                atomic_json(path, value)
            elif _read_json(path) != value:
                raise ValueError(f"Run metadata changed: {filename}. Use a new run directory.")
        state = _read_json(root / "state.json")
        _recover(root, state)
        if all(item["status"] in TERMINAL for item in state["trajectories"]):
            state.setdefault("finished_at", time.time())
            _save(root, state)
            return
        queued = [
            item for item in state["trajectories"]
            if item["status"] == "queued" and (model is None or item["model"] == model)
        ]
        if not queued:
            _save(root, state)
            return
        session = {"started": time.time(), "model": model}
        state["sessions"].append(session)
        _save(root, state)
        try:
            for item in queued:
                item.update(status="running", phase="Starting pipeline", started=time.time())
                _save(root, state)
                _run_trajectory(root, item, state, lock.fileno())
                item["ended"] = time.time()
                _save(root, state)
                if item.get("stop_reason") == "aws_sso_expired":
                    raise RuntimeError("AWS SSO expired. Renew the login and resume; unstarted programs are still queued.")
        finally:
            _recover(root, {**state, "sessions": []})
            session["ended"] = time.time()
            if all(item["status"] in TERMINAL for item in state["trajectories"]):
                state["finished_at"] = session["ended"]
            _save(root, state)
