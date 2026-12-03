# spec2code: LLM-to-C Pipeline for Safety-Critical Code Generation

## Start Here

- [Install and run](docs/INSTALLING_AND_RUNNING.md)
- [Managed workspaces](docs/WORKSPACES.md)
- [Testing and GitHub Actions](docs/TESTING.md)
- [Critic outcomes and CLI exit status](docs/CRITIC_OUTCOMES.md)
- [Add a critic](docs/ADDING_CRITICS.md)
- [Critic extensibility plan](docs/CRITIC_EXTENSIBILITY_PLAN.md)
- [Browse all docs](docs/README.md)

`spec2code` generates C implementations from structured requirements and evaluates them using compile checks, formal verification, and non-functional critics.

![spec2code GUI report](<img/Screenshot 2026-03-11 at 10.23.59 AM.png>)

## Research Basis

This repository is based on the methodology from:

- **Generating Safety-Critical Automotive C-programs using LLMs with Formal Verification** (NeSy 2025)
- OpenReview: `https://openreview.net/forum?id=xcLrUIeGo3`

**This codebase includes a shutdown-algorithm use case based on** [**An Empirical Study of the Code Generation of Safety-Critical Software Using LLMs (Applied Sciences 2024)**](https://www.mdpi.com/2076-3417/14/3/1046).

Suggested citation (paper):

```bibtex
@inproceedings{sevenhuijsen2025safetycritical,
  title={Generating Safety-Critical Automotive C-programs using LLMs with Formal Verification},
  author={Sevenhuijsen, Merlijn and Patil, Minal Suresh and Nyberg, Mattias and Ung, Gustav},
  year={2025},
  url={https://openreview.net/forum?id=xcLrUIeGo3}
}
```

Reference paper for the shutdown-algorithm use case:

```bibtex
@article{liu2024empirical,
  title={An Empirical Study of the Code Generation of Safety-Critical Software Using LLMs},
  author={Liu, Mingxing and Wang, Junfeng and Lin, Tao and Ma, Quan and Fang, Zhiyang and Wu, Yanqun},
  journal={Applied Sciences},
  volume={14},
  number={3},
  pages={1046},
  year={2024},
  doi={10.3390/app14031046},
  url={https://www.mdpi.com/2076-3417/14/3/1046}
}
```

## License and Usage Restriction

- This project is released under a **non-commercial license**.
- Commercial use is **not allowed** without written permission.
- See `LICENSE` for full terms.

## Documentation

- Install and run: [docs/INSTALLING_AND_RUNNING.md](docs/INSTALLING_AND_RUNNING.md)
- Add a critic: [docs/ADDING_CRITICS.md](docs/ADDING_CRITICS.md)
- Docs index: [docs/README.md](docs/README.md)

## How the Code Works

High-level pipeline flow:

1. CLI entrypoint parses args: `src/spec2code/cli/run_pipeline.py`
2. Orchestrator builds runtime and executes configs: `src/spec2code/core/runner.py`
3. Config parser validates JSON experiment files: `src/spec2code/pipeline_modules/config_loader.py`
4. Prompt inputs are assembled from specs/interfaces/headers.
5. LLMs are called through provider abstraction: `src/spec2code/pipeline_modules/llms.py`
6. Artifacts are parsed/written and critics are run: `src/spec2code/core/artifacts.py`
7. Per-sample and run-level JSON outputs are stored in the configured output folder.
8. HTML report is generated at `<SPEC2CODE_OUTPUT_ROOT>/reports/last-run.html`.

```mermaid
flowchart TD
    A[CLI: run_pipeline.py] --> B[Runner: core/runner.py]
    B --> C[Solver init + config loading]
    C --> D[Runtime build: models + critics]
    D --> E[Pipeline executor]
    E --> F[LLM call via provider layer]
    F --> G[Artifact parser + writer]
    G --> H[Critics execution]
    H --> I[output.json and output_pipeline.json]
    I --> J[GUI report: <SPEC2CODE_OUTPUT_ROOT>/reports/last-run.html]
```

For a deeper component walkthrough, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Docker-First Setup (Recommended)

Full setup/run instructions are maintained in [docs/INSTALLING_AND_RUNNING.md](docs/INSTALLING_AND_RUNNING.md).

This project is designed to run cleanly inside Docker.

### 1) Install Docker

- macOS / Windows: Docker Desktop
- Linux: Docker Engine + Docker CLI

Official install docs:

- `https://docs.docker.com/get-docker/`

### 2) Build the image

From repository root:

```bash
docker build -f dockerfile -t spec2code:local .
```

For the simplest persistent setup, build and start with Compose instead:

```bash
docker compose up --build
```

This creates one ignored `spec2code-workspace/` directory and exposes the GUI
at `http://127.0.0.1:8080/runner`. Load a configuration or import a ZIP/folder through **Use project files**; no
individual input, header, case-study, or output mounts are required. See
[Managed workspaces](docs/WORKSPACES.md).

The default image includes compile (GCC), Cppcheck/MISRA, Frama-C/WP, and VerNFR critics. Valgrind, ESBMC, and Polyspace Bug Finder are optional.

Apple Silicon (M1/M2/M3) notes:

- Native build (recommended):

```bash
docker build --platform linux/arm64 -f dockerfile -t spec2code:local .
```

- If you explicitly need x86_64 behavior/tools:

```bash
docker build --platform linux/amd64 -f dockerfile -t spec2code:local .
```

Optional (only if you need Bedrock CLI commands in-container):

```bash
docker build -f dockerfile --build-arg INSTALL_AWSCLI=1 -t spec2code:local .
```

Optional (enable Valgrind and ESBMC critics):

```bash
docker build -f dockerfile --build-arg INSTALL_VALGRIND=1 --build-arg INSTALL_ESBMC=1 -t spec2code:local .
```

Tool versions are Docker build arguments. Defaults are `DEBIAN_VERSION=trixie`,
`OCAML_VERSION=5.4.1`,
`OPAM_VERSION=2.5.2`, `Z3_VERSION=4.16.0`, `CVC5_VERSION=1.2.0`, and
`CPPCHECK_VERSION=2.21.0`, and `ESBMC_VERSION=7.6`:

The OPAM manifest additionally pins Alt-Ergo to 2.6.4 and VerNFR to an exact
revision. The image starts the GUI as UID/GID 10001, uses `tini` for signal
forwarding and child reaping, and checks `/runner` for health. Mutable state
belongs in `/data`; bind-mounted workspace directories must be writable by that
user. To open a shell rather than start the GUI, append `bash` as below.

```bash
docker build -f dockerfile \
  --build-arg DEBIAN_VERSION=trixie \
  --build-arg OCAML_VERSION=5.4.1 \
  --build-arg OPAM_VERSION=2.5.2 \
  --build-arg CPPCHECK_VERSION=2.21.0 \
  --build-arg Z3_VERSION=4.16.0 \
  --build-arg CVC5_VERSION=1.2.0 \
  --build-arg ESBMC_VERSION=7.6 \
  -t spec2code:local .
```

### 3) Run container with project mounted

```bash
docker run --rm -it -v "$(pwd)":/workspace spec2code:local bash
```

If you built `linux/amd64` on Apple Silicon, run with matching platform:

```bash
docker run --rm -it --platform linux/amd64 -v "$(pwd)":/workspace spec2code:local bash
```

### 4) Run pipeline inside container

```bash
cd /workspace
PYTHONPATH=src python3 -m spec2code.cli.run_pipeline --config config/gui_templates/shutdown-algorithm-template.json
```

The shutdown template uses `test-llm-shutdown` (mock model), so it needs no cloud credentials or local Ollama once its referenced case-study files are installed. Templates do not include or download missing input files.

## Run With Existing Container

If a container is already running:

```bash
docker exec -it <container_name_or_id> bash
cd /workspace
PYTHONPATH=src python3 -m spec2code.cli.run_pipeline --config config/gui_templates/shutdown-algorithm-template.json
```

## GUI Runner

You can launch a local web UI to load, edit, save and run configurations:

```bash
PYTHONPATH=src python -m spec2code.gui.run_server --host 127.0.0.1 --port 8080
```

If running from inside Docker, publish the port and bind to all interfaces:

```bash
docker run --rm -it -p 127.0.0.1:8080:8080 -v "$(pwd)":/workspace spec2code:local bash
cd /workspace
PYTHONPATH=src python -m spec2code.gui.run_server --host 0.0.0.0 --port 8080
```

Then open:

- `http://127.0.0.1:8080/runner`
- `http://127.0.0.1:8080/results`
- `http://127.0.0.1:8080/settings`

The UI provides:

- `/runner` page: one configuration editor with load/save, JSON download, project input import and batch support
- `/results` page: Overview, Critics, Code, Prompt, Response and Execution tabs, shared with exported HTML reports
- `/settings` page: appearance, provider credentials, connection checks, and endpoints
- dark/light appearance settings
- run logs and warning hints (e.g., missing Why3)

See [Configurations, inputs and results](docs/REPORTS_AND_INPUTS.md) for the workflow.

Provider secrets are never returned to the browser. They are stored in the OS
keyring when one is available, with an encrypted local fallback for headless
or broken-keyring environments. Non-secret settings are stored in the user
config directory.
The GUI is a local single-user tool; keep its published port bound to loopback.

By default, GUI/runtime outputs are written outside the repository to:

- `../spec2code_output` (resolved from repo root)

By default, case study assets are also loaded from outside the repository:

- `../spec2code_case_studies` (resolved from repo root)

Additional user-managed input assets can be stored in:

- `../spec2code_input` (resolved from repo root; shown in GUI file picker)

Override this location with:

```bash
export SPEC2CODE_OUTPUT_ROOT=/absolute/path/to/spec2code_output
export SPEC2CODE_CASE_STUDIES_ROOT=/absolute/path/to/spec2code_case_studies
export SPEC2CODE_INPUT_ROOT=/absolute/path/to/spec2code_input
```

New installations can replace all three roots with one managed workspace:

```bash
export SPEC2CODE_WORKSPACE_ROOT=/absolute/path/to/spec2code-workspace
```

Its conventional children are `projects/`, `input/`, and `output/`. Explicit
legacy root variables still take precedence when set.

GUI template files are read from:

- `config/gui_templates/`

Temporary JSON files created by GUI runs are stored under:

- `<SPEC2CODE_OUTPUT_ROOT>/gui_tmp/`

## LLM Provider Architecture

Provider-based design (not tied to AWS):

- `ollama` for local models
- `openai-compatible` for vLLM and compatible APIs
- optional `bedrock`

Config file:

- `config/llm_providers.yaml`

Override config location:

```bash
export SPEC2CODE_LLM_CONFIG=/path/to/llm_providers.yaml
```

## Add Another LLM

1. Add (or reuse) a provider in `config/llm_providers.yaml`.
2. Add a model under `models:`.
3. Use that model key in `llms_used` in your run config JSON.

Example:

```yaml
providers:
  my_vllm:
    type: openai-compatible
    base_url: http://localhost:8000/v1
    api_key_env: VLLM_API_KEY

models:
  my-vllm-model:
    provider: my_vllm
    model: Qwen/Qwen2.5-Coder-7B-Instruct
    max_tokens: 2048
```

Then in pipeline config:

```json
"llms_used": ["my-vllm-model"]
```

## Configuration Model

Pipeline configs are JSON arrays (multiple runs per file).

Key fields:

- `name`, `selected_prompt_template`
- `project` or `project_dir` for automatic managed-project discovery
- `llms_used`, `n_programs_generated`, `temperature`
- `natural_spec_path`, `interface_path`, `headers_dir`, `headers_manifest`
- `include_dirs`, `verification_header_path`
- `critics`, `timeout_s`, `framac_wp_timeout_s`, `framac_wp_no_qed`

Notes:

- `case_study` is still accepted for backward compatibility, but current templates use explicit file paths.
- Relative `case_studies/...` paths resolve against `<SPEC2CODE_CASE_STUDIES_ROOT>` when assets are externalized.

Reference:

- `config/gui_templates/shutdown-algorithm-template.json`

## Case Study Status

- Supported out of the box: `shutdown_algorithm` in `<SPEC2CODE_CASE_STUDIES_ROOT>/shutdown_algorithm`
- Legacy/experimental identifiers like `sgmm*` and `sfld*` may be accepted by parser logic, but they are not shipped as ready-to-run templates/assets in this OSS package.
- See [docs/CASE_STUDIES.md](docs/CASE_STUDIES.md) for expected folder layout and status by case study.

Run the shutdown algorithm use case:

```bash
PYTHONPATH=src python -m spec2code.cli.run_pipeline --config config/gui_templates/shutdown-algorithm-template.json
```

## Critics

Configurable critics:

- `compile`
- `framac-wp`
- `cppcheck-misra`
- `vernfr-control-flow`
- `vernfr-data-flow`
- `valgrind`
- `binary-size`
- `esbmc`
- `no-loops` (enabled by default; rejects `for`, `while`, `do...while`, `goto`, computed `goto`, statically resolvable recursion, and unresolved indirect calls)
- `polyspace-bug-finder` (disabled by default; requires a separately licensed Linux Polyspace installation)

Vernfr support is optional. Build/install it only when you want Vernfr critics.
If Vernfr is not installed, other critics still work normally.
`no-loops` uses `clang` to inspect the C AST; the Docker image includes it, and
local runs need `clang` on `PATH`.
`cppcheck-misra` runs exhaustive native Cppcheck analysis in addition to the
MISRA-C:2012 addon. Native checks include errors, warnings, style, performance,
portability, information, missing includes, inconclusive paths, library-model
coverage, and deeper value-flow analysis. `cppcheck_enable_all` can also
enable `unusedFunction`, but it is off by default because generated APIs are
often called by code outside the analyzed translation unit.
`polyspace-bug-finder` runs analysis and exports SARIF evidence. Polyspace is not
distributed in the image; see [docs/INSTALLING_AND_RUNNING.md](docs/INSTALLING_AND_RUNNING.md#polyspace-bug-finder-optional).

Implementation entrypoint:

- `src/spec2code/pipeline_modules/critics/critics_runner.py`

## Outputs

- Per sample: `<output_folder>/<llm>/sample_000/output.json`
- Run summary: `<output_folder>/output_pipeline.json`
- Report page: `<SPEC2CODE_OUTPUT_ROOT>/reports/last-run.html`

## Extending Features

For adding providers, critics, prompt templates, parser formats, and pipeline features:

- [docs/README.md](docs/README.md)
- [docs/EXTENDING.md](docs/EXTENDING.md)
- [docs/ADDING_LLMS.md](docs/ADDING_LLMS.md)
- [docs/ADDING_CRITICS.md](docs/ADDING_CRITICS.md)
- [docs/CRITIC_EXTENSIBILITY_PLAN.md](docs/CRITIC_EXTENSIBILITY_PLAN.md)
- [docs/ADDING_PROMPTS.md](docs/ADDING_PROMPTS.md)
- [docs/ADDING_PIPELINE_FEATURES.md](docs/ADDING_PIPELINE_FEATURES.md)
- [docs/CASE_STUDIES.md](docs/CASE_STUDIES.md)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Optional: Local Python (Without Docker)

If needed, you can still run locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src python -m spec2code.cli.run_pipeline --config config/gui_templates/shutdown-algorithm-template.json
```

For Vernfr critics in local (non-Docker) runs, install optional tooling first:

```bash
opam switch create ocaml5 ocaml-base-compiler.5.4.1
bash tools/install_optional_vernfr.sh
```

`spec2code.opam` is a virtual package defining the compatible OPAM dependencies for the Frama-C/WP and VerNFR critics. It pins VerNFR to a tested upstream revision; the installer runs `opam install --deps-only ./spec2code.opam`.

Verify the installed VerNFR plugin:

```bash
eval "$(opam env --switch=ocaml5)"
frama-c -plugins | grep -i vernfr
```
