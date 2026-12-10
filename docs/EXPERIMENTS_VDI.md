# Run the four-case experiment on a VDI

The controlled cohort uses **Cruise Control, SGMM, SFLD and BRAK**. It excludes
STEE. `prepare --mode cohort` makes 24 model/case cells with ten independent
initial programs per cell: **240 trajectories**, at most **720 repairs**,
and at most **960 generation calls**. `prepare --mode pilot` schedules one
Cruise Control candidate per model, with no repairs, in a separate run folder.

The six exact models and HTTP request settings are in
[`config/experiment_providers.yaml`](../config/experiment_providers.yaml).
The runner does not substitute other models or retry generation requests with
different parameters. Run the pilot to validate exact provider compatibility;
a catalog match alone does not establish access to generation, the context
limit, tokenizer revision, or the effective provider settings.

## 1. Provision the Linux runtime

Use a persistent Linux VDI or a Linux container on the VDI. On a Windows VDI,
use an approved WSL2 Linux environment or Docker running Linux containers.
The orchestration/verification host does not need a GPU if it can reach
the GPU host serving the vLLM models. Use persistent storage; a disposable
VDI profile is insufficient. Prefer a local Linux filesystem that supports
file locks and atomic renames for the active run.

On an Ubuntu/Debian VDI with native Linux tooling:

```sh
sudo apt-get update
sudo apt-get install -y git gcc clang cppcheck python3-venv opam \
  build-essential pkg-config m4 bubblewrap unzip zlib1g-dev libgmp-dev \
  libexpat1-dev libgtksourceview-3.0-dev

git clone --branch fix/critic-outcomes https://github.com/rse-verification/Spec2Code.git
cd Spec2Code
# Check out the agreed experiment commit before preparing a run.
git rev-parse HEAD
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
opam init -y
opam switch create spec2code-exp ocaml-base-compiler.5.4.1
eval "$(opam env --switch=spec2code-exp --set-switch)"
opam install -y --deps-only ./spec2code.opam
```

Install the selected Z3, CVC5 and Yices builds in the VDI image or on the
runner's `PATH`. Yices needs both `yices` and `yices-smt2`. If a distribution
package lacks Cppcheck's MISRA addon, use a build with the addon installed.
Keep the approved downloads and versions with your image/host record.

```sh
why3 config detect
why3 config list-provers
frama-c -plugins
```

Confirm that the prover list includes Alt-Ergo, CVC5, Yices and Z3 and that
Frama-C lists VerNFR. Spec2Code pins the plug-in and bundles the control-flow
and data-flow scripts from the same
[VerNFR revision](https://github.com/rse-verification/VerNFR/tree/3dc0f48a6d672d5eb1fe18cc6b1d7b49af3aa22e/scripts).
If the VDI already has an older VerNFR install, rerun the `opam install`
command above after updating Spec2Code, or rebuild the container image.
The later `check` command also checks these, the MISRA
addon, and provider catalogs. If using the repository container instead,
start from `docker compose build`; provision any missing solver (including
Yices) in the image and run the same checks inside it. Mount the input tree
read-only and the results disk read/write. Use the same container paths when
preparing, launching and resuming a run.

## 2. Mount inputs and configure credentials

Copy the `case-study-configs` directory containing the four selected JSON
files and their referenced input folders and scripts. Keep the relative
layout so paths such as `../cruise_control/final` still resolve. Copy the
Cruise Control `local` adapters and `final/tests` as well. Keep this bundle
read-only once reviewed. Results go to a different persistent directory.

Inject the following secrets in the runner environment or through an approved
service environment file with restricted permissions. Do not copy secrets into
experiment manifests or the provider registry.

| Environment variable | Purpose |
|---|---|
| `OPENAI_API_KEY` | GPT-6.2 Astra |
| `ANTHROPIC_API_KEY` | Claude Fable 5.2 |
| `GEMINI_API_KEY` | Gemini 4 Carbon |
| `VLLM_BASE_URL` | Endpoint exposing all three exact checkpoints, including `/v1` |
| `VLLM_API_KEY` | Only if the inference host requires authentication |

On the vLLM host, use exact checkpoint and tokenizer revisions, advertised model
names matching the registry, BF16 for the two small models, and native
mixed MXFP4 with the appropriate chat template for GPT-OSS. Record the deployed
context limits and exact revisions. An OpenAI-compatible gateway can route the
three names to separate GPU workers as long as it preserves model identity,
request settings, usage, and the per-model limits.

## 3. Prepare the preview and pilot

Execute from the repo root, after activating the OPAM environment:

```sh
export PYTHONPATH="$PWD/src"
export CASES_DIR=/mnt/experiment-inputs/case-study-configs
export EXP_DIR=/mnt/experiment-results
export REVISION="$(git rev-parse HEAD)"

.venv/bin/python -m spec2code.cli.experiment prepare \
  "$EXP_DIR/pilot-01" --cases-dir "$CASES_DIR" --mode pilot --revision "$REVISION"
.venv/bin/python -m spec2code.cli.experiment prepare \
  "$EXP_DIR/cohort-01" --cases-dir "$CASES_DIR" --mode cohort --revision "$REVISION"
.venv/bin/python -m spec2code.cli.experiment status "$EXP_DIR/cohort-01"
.venv/bin/python -m spec2code.cli.experiment workbook "$EXP_DIR/cohort-01"
.venv/bin/python -m spec2code.cli.experiment check "$EXP_DIR/pilot-01"
```

`prepare` does not generate anything. The cohort preview should show 240 queued
rows and the pilot six. The manifest hashes effective configs, model settings,
rendered prompts, and referenced input files. The worker refuses to start if a
hashed file changed. Inputs are hashed where mounted; retain that read-only
input snapshot with the run. Both experiment modes use the bundled VerNFR
scripts for every case, even if a source case config points to a local wrapper.
Prepare a fresh run directory after upgrading VerNFR. `check` calls catalogs only. It also checks
installed tools, but does not execute the references or check prompt lengths.

Before pressing ahead with the cohort, run the four reference implementations
through their frozen test harnesses and case critic settings; retain each
command, exit status, diagnostic, and proof count. Record reference MISRA
findings or unproved goals rather than treating historical results as fresh
validation. Measure the rendered initial prompts and check a conservative
maximum repair prompt (original prompt, response and diagnostics) against
each deployment's tokenizer and context limit. If treatment or inputs change
after review, prepare a new run directory. Then run the separate pilot:

```sh
.venv/bin/python -m spec2code.cli.experiment run "$EXP_DIR/pilot-01" --approve-inference
.venv/bin/python -m spec2code.cli.experiment workbook "$EXP_DIR/pilot-01"
```

Inspect the six pilot histories for response formatting, effective request
parameters, token usage where exposed, critic commands, and evaluator failures.
A candidate need not pass all critics for the pilot to validate plumbing. Keep
pilot samples out of the cohort. Record the review in a JSON file outside the
run directory:

```json
{
  "pilot_run": "pilot-01 (reviewed status/evidence location)",
  "reference_evidence": "path or ID of the four-case reference review",
  "context_evidence": "path or ID of initial and maximum repair sizing review",
  "deployment_revisions": {
    "astra": "observed deployment identifier",
    "fable": "observed deployment identifier",
    "carbon": "observed deployment identifier",
    "qwen": "model and tokenizer revisions",
    "llama": "model and tokenizer revisions",
    "gpt-oss": "model and tokenizer revisions"
  }
}
```

The launcher records that reviewed metadata; it cannot certify entries
against the GPU host or infer reference acceptance from the presence of a file.

### Run models one at a time

Use the same prepared run directory and add `--model` to `check` and `run`.
Only that model's provider is contacted; the remaining trajectories stay
queued and the workbook still covers the full panel. For example:

```sh
.venv/bin/python -m spec2code.cli.experiment check "$EXP_DIR/pilot-01" --model astra
.venv/bin/python -m spec2code.cli.experiment run "$EXP_DIR/pilot-01" \
  --model astra --approve-inference
```

The other aliases are `fable`, `carbon`, `qwen`, `llama`, and `gpt-oss`. For a
cohort slice, also pass `--readiness`; the shared reference review must be the
same, and the readiness record only needs the deployment revision and review
applicable to the selected model. A cohort slice has 40 initial trajectories
and up to 120 repairs. Sequential slices are part of the same cohort.

## 4. Launch and resume independently of the desktop

Run the command below under the VDI's persistent service or job mechanism.
For example, on a Linux systemd VDI with user lingering enabled, set an approved
`EnvironmentFile` in the transient service, and pass the pinned tool path and
working directory. Do not put keys in command-line arguments.

```sh
systemd-run --user --unit=spec2code-cohort-01 --working-directory="$PWD" \
  --property=EnvironmentFile=/path/to/approved/spec2code.env \
  --setenv=PATH="$PATH" --setenv=PYTHONPATH="$PWD/src" \
  "$PWD/.venv/bin/python" -m spec2code.cli.experiment run "$EXP_DIR/cohort-01" \
  --approve-inference --readiness /mnt/experiment-results/readiness.json
journalctl --user -u spec2code-cohort-01 -f
```

Have the VDI administrator confirm the service survives desktop logout. On a
Windows VDI, use an approved detached Linux container or Windows task that
keeps the WSL worker alive rather than relying on an interactive WSL window.
To resume, rerun the same `run` command with the same input paths, config,
environment and readiness record. The worker takes an exclusive lock, skips
terminal trajectories, and runs queued ones serially. If the machine stopped
mid-trajectory and no final evidence was saved, the trajectory is recorded as
**interrupted**; it is not retried automatically. Recover any late provider
response manually before deciding whether another separately recorded run is
necessary.

## 5. Open the dashboard and spreadsheet

- Open `<run>/status.html` from the VDI or a trusted read-only share. It
  refreshes every ten seconds and shows counts, elapsed wall time, active
  worker time, last update, and the running attempt/critic. If the update
  time stops advancing during a running trajectory, check the worker logs.
- Pilot dashboards also show completed iterations, critic verdict changes,
  timing, and expandable C/header diffs when repairs were recorded.
- `<run>/progress.csv` updates alongside the page and opens in Excel.
- `python -m spec2code.cli.experiment workbook <run>` takes a timestamped
  snapshot under `<run>/reports/`. It has **Overview**, **Model x case**,
  and **Trajectories** tabs. Keep the workbook under the run folder for its
  relative evidence links to work. To refresh Excel, export and open a new copy.
- Each trajectory links to its effective input config, execution log, and
  final result JSON. **Open Spec2Code report** opens the trajectory's saved
  Results page when the report is available. Each attempt retains the prompt,
  response, artifacts, and the six critic outcomes where available. Request counters describe attempts the
  runner started, not billing receipts or confirmed provider consumption.

For reporting, use attempt 0 for initial acceptance/resources; use prefixes
of the same histories for the one-, two-, and three-repair analyses. Retain
blocked and interrupted rows in the scheduled denominator. The status workbook
does not replace the initial-only benchmark or infer missing usage/cost.
## Single-model Bedrock queue

For a separate GPT-OSS-120B batch, prepare a run with `--mode queue --repairs 5`
instead of `--mode cohort`. It freezes the four configured cases in order, at
ten programs per case, and uses `bedrock/openai.gpt-oss-120b-1:0` in `eu-west-1`.
Five repairs means at most six attempts per program, including the initial
generation. `prepare` is offline; `check` checks the toolchain and AWS model
access without sending a prompt.

Open `<run>/status.html` for the live running, upcoming and finished case
summaries, and per-sample evidence links. Once the inputs and Bedrock endpoint
are approved, run `run <run> --approve-inference`. Use the same command and the
same directory to resume. The worker keeps completed samples and continues
queued ones; any sample interrupted mid-run is marked for review and is not
reissued automatically. Use `workbook <run>` for an Excel snapshot.
