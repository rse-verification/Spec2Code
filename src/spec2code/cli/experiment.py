"""Prepare, check, execute, and report a frozen four-case experiment."""

import argparse
import json
import sys
from pathlib import Path

from spec2code.core.experiment_batch import MODELS, REPO_ROOT, SOLVERS, prepare, run, verify_frozen
from spec2code.core.experiment_models import check_readiness
from spec2code.core.experiment_status import export_workbook, progress


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare", help="Resolve the matrix offline without calling models.")
    preparation.add_argument("root", type=Path)
    preparation.add_argument("--cases-dir", type=Path, required=True)
    preparation.add_argument("--providers", type=Path, default=REPO_ROOT / "config/experiment_providers.yaml")
    preparation.add_argument("--mode", choices=("pilot", "cohort"), required=True)
    preparation.add_argument("--revision", required=True, help="Pinned Spec2Code Git commit or image ID.")
    for name in ("check", "status", "workbook"):
        commands.add_parser(name).add_argument("root", type=Path)
    execute = commands.add_parser("run", help="Start or resume queued trajectories.")
    execute.add_argument("root", type=Path)
    execute.add_argument("--approve-inference", action="store_true", required=True)
    execute.add_argument("--readiness", type=Path, help="Reviewed cohort readiness record: see VDI guide.")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "prepare":
            prepare(root, args.cases_dir, args.providers, mode=args.mode, revision=args.revision)
            print(root / "status.html")
        elif args.command == "status":
            overview, _, _ = progress(json.loads((root / "state.json").read_text(encoding="utf-8")))
            print(json.dumps(overview, indent=2))
        elif args.command == "workbook":
            print(export_workbook(root))
        else:
            verify_frozen(root)
            text = (root / "frozen/providers.yaml").read_text(encoding="utf-8")
            versions, errors = check_readiness(text, MODELS, SOLVERS)
            print(json.dumps({"versions": versions, "blockers": errors}, indent=2))
            if errors:
                return 1
            if args.command == "run":
                manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
                audit = {"tool-versions.json": versions}
                if manifest["mode"] == "cohort":
                    if not args.readiness:
                        raise ValueError("Cohort execution requires the reviewed --readiness JSON.")
                    readiness = json.loads(args.readiness.read_text(encoding="utf-8"))
                    for field in ("pilot_run", "reference_evidence", "context_evidence", "deployment_revisions"):
                        if not readiness.get(field):
                            raise ValueError(f"Missing readiness field: {field}.")
                    audit["readiness.json"] = readiness
                run(root, audit=audit)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Experiment: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
