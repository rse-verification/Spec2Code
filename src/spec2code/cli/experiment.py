"""Prepare, check, execute, and report a frozen experiment."""

import argparse
import json
import sys
from pathlib import Path

from spec2code.core.experiment_batch import MODELS, REPO_ROOT, SOLVERS, prepare, run, verify_frozen
from spec2code.core.experiment_models import check_bedrock_queue, check_readiness
from spec2code.core.experiment_status import export_workbook, progress


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare", help="Resolve the matrix offline without calling models.")
    preparation.add_argument("root", type=Path)
    preparation.add_argument("--cases-dir", type=Path, required=True)
    preparation.add_argument("--providers", type=Path, default=REPO_ROOT / "config/experiment_providers.yaml")
    preparation.add_argument("--mode", choices=("pilot", "cohort", "queue"), required=True)
    preparation.add_argument("--repairs", type=int, help="Queue repair limit; default: five repairs.")
    preparation.add_argument("--revision", required=True, help="Pinned Spec2Code Git commit or image ID.")
    for name in ("status", "workbook"):
        commands.add_parser(name).add_argument("root", type=Path)
    check = commands.add_parser("check", help="Check tools and the requested model catalogs without inference.")
    check.add_argument("root", type=Path)
    execute = commands.add_parser("run", help="Start or resume queued trajectories.")
    execute.add_argument("root", type=Path)
    execute.add_argument("--approve-inference", action="store_true", required=True)
    execute.add_argument("--readiness", type=Path, help="Reviewed cohort readiness record: see VDI guide.")
    for command in (check, execute):
        command.add_argument("--model", choices=MODELS, help="Only check or run this model; default: all scheduled models.")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "prepare":
            prepare(root, args.cases_dir, args.providers, mode=args.mode, revision=args.revision, repairs=args.repairs)
            print(root / "status.html")
        elif args.command == "status":
            overview, _, _ = progress(json.loads((root / "state.json").read_text(encoding="utf-8")))
            print(json.dumps(overview, indent=2))
        elif args.command == "workbook":
            print(export_workbook(root))
        else:
            verify_frozen(root)
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            if manifest["mode"] == "queue":
                if args.model not in (None, "gpt-oss"):
                    raise ValueError("This queue only schedules GPT-OSS-120B.")
                target = json.loads((root / "frozen/bedrock.json").read_text(encoding="utf-8"))
                models = [f"{target['model']} ({target['region']})"]
                versions, errors = check_bedrock_queue(target["model"], target["region"], SOLVERS)
            else:
                text = (root / "frozen/providers.yaml").read_text(encoding="utf-8")
                models = [args.model] if args.model else list(MODELS)
                versions, errors = check_readiness(text, MODELS, SOLVERS, model=args.model)
            print(json.dumps({"models": models, "versions": versions, "blockers": errors}, indent=2))
            if errors:
                return 1
            if args.command == "run":
                audit = {"tool-versions.json": versions}
                if manifest["mode"] == "cohort":
                    if not args.readiness:
                        raise ValueError("Cohort execution requires the reviewed --readiness JSON.")
                    readiness = json.loads(args.readiness.read_text(encoding="utf-8"))
                    for field in ("pilot_run", "reference_evidence", "context_evidence", "deployment_revisions"):
                        if not readiness.get(field):
                            raise ValueError(f"Missing readiness field: {field}.")
                    revisions = readiness["deployment_revisions"]
                    if not isinstance(revisions, dict):
                        raise ValueError("deployment_revisions must map model aliases to reviewed IDs.")
                    audit["reference-evidence.json"] = {"reference_evidence": readiness["reference_evidence"]}
                    for alias in models:
                        if not revisions.get(alias):
                            raise ValueError(f"Missing deployment revision for model: {alias}.")
                        audit[f"readiness-{alias}.json"] = {
                            "pilot_run": readiness["pilot_run"],
                            "context_evidence": readiness["context_evidence"],
                            "deployment_revision": revisions[alias],
                        }
                run(root, audit=audit, model=args.model)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Experiment: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
