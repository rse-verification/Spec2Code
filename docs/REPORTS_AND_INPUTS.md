# Configurations, inputs and results

## One configuration editor

Runner has one form. The previous Project / Template / Advanced modes are
replaced by **New**, **Load configuration**, **Save**, **Save as…**, and
**Download JSON**.

- **Load configuration** opens your computer's file picker directly (the Windows
  picker when using a Windows browser, including with a WSL server). Choose a
  JSON file to populate the form. **Saved & templates** separately opens the
  workspace/template list and server-path loader.
- Named files are ordinary CLI-compatible JSON arrays stored in
  `<workspace>/configs/<name>.json`. Save updates the loaded named file; Save as
  creates a new one. Concurrent/stale overwrites are rejected with a reload or
  Save as message.
- Download JSON exports all run definitions with resolved paths. It is usable
  by the CLI on the same server/filesystem. For another machine, update the
  paths or select its local project inputs; exports are not project archives.
- Relative paths from server files are resolved against the source config's
  directory. For uploads, spec2code matches the **filename and JSON contents**
  against the repository config directory and configured workspace/input/project
  roots. One unique match resolves the base automatically. Multiple matches
  show a location selector; the server never arbitrarily chooses between them.
  Generated-output/hidden/symlink directories are excluded, and an incomplete
  bounded search also requires an explicit choice.
- If no match exists, paste the Windows folder path (Explorer's quoted **Copy as
  path** is accepted) or a Linux directory. WSL translates Windows paths using
  `wslpath`, honoring custom drive mounts. Native Windows servers use Windows
  paths directly; remote Linux/Docker servers need their actual mounted paths.
  If the files are not shared with the server, import the containing folder/ZIP
  using **Use project files**, then load the config again. This preserves its
  relative directory structure. Absolute-path uploads need no base directory.
  Legacy `input/`, `output/`,
  `case_studies/` roots and repository `tools/` paths remain recognized.
- JSON arrays containing multiple runs show a **Run definition** selector.
  **Execute** chooses the selected run or the whole batch. Editing one run
  preserves the others. Unexposed/unknown options remain in the JSON.
- **Advanced configuration · JSON** edits the whole array. Apply JSON updates
  the form. Pending JSON edits must be applied before saving or running.
- Models unavailable in the current provider catalog remain selected and are
  labeled unavailable. Configure or remove them before running; they are never
  silently dropped. Provider credentials stay in Settings and are not added to
  exported configs from the runtime environment.

Programs per model, temperature and repair iterations are vertically stacked in
a compact Run settings panel. Temperature zero is preserved. Repair iterations
exclude the initial generation (`max_generation_iterations = repairs + 1`).

## Generation policy

Runner's **Generation policy** selector builds instructions for each run. **Existing
prompt** leaves the original instructions in place and omits `generation_policy`
from the JSON.

| Preset | Functions | Loops | Generated ACSL | Assertions |
| --- | --- | --- | --- | --- |
| Restricted | Interface entry functions only | Forbidden | None | None |
| Modular C | Interface entries and static helpers | Forbidden | None | None |
| Modular verified | Interface entries and static helpers | Forbidden | Static helper contracts | ACSL |
| Loop verified | Interface entries and static helpers | Require invariant, assigns and variant | Static helper contracts and loop annotations | ACSL |

Use **Custom** to choose those settings independently, including runtime assertions
or loops without required annotations. The natural-language requirements and interface
are always included. Custom can omit manifest header bodies while retaining their
names and descriptions, or include the supplied verification header as read-only
reference. These settings affect prompt text only; they do not remove files from
compilation or verification.

For the CLI, add `"generation_policy": {"preset": "modular-verified"}` to a run
object. A custom policy can supply `functions` (`entry-only`, `static-helpers`),
`loops` (`forbid`, `allow`, `invariants`), `annotations` (`none`, `helpers`),
`assertions` (`none`, `runtime`, `acsl`, `both`), and the booleans `include_headers`
and `include_verification_header`. Omitted custom options use Restricted defaults
and include manifest header bodies. Per-attempt evidence includes the resolved
policy in the configuration snapshot and the rendered prompt in the **Prompt** tab.

Generated ACSL requires Frama-C WP with inlining disabled; runtime-error and
smoke checks are enabled automatically. The pipeline screens generated ACSL
before running critics. It accepts helper contracts only immediately before
static definitions and limits annotation forms to those selected; supplied
entry-point contracts are still used by WP through the verification header.
Rejected annotations are saved as repair feedback. This screening is not a
full C or ACSL parser. Function structure, loop use and runtime assertions are
prompt instructions; enable the `no-loops` critic if loop restrictions must be
checked. A policy that allows loops is incompatible with that critic. Runtime
assertions can change executable behavior.

## Input selection

**Use project files** fills the editor from an existing managed project or
imports a browser-selected folder, set of files, or ZIP. This is an input action,
not a separate configuration mode. Folder/file import works with Docker.

Review requirements, `.is` interface, headers directory and optional verification
header before import. Relative directories and filenames are preserved. A
manifest is generated so nonstandard filenames work without manual renaming.
Browser import accepts up to 5000 files totaling 50 MB. Choose another project
name to import a new version; existing projects are not overwritten.

Automatic discovery excludes output/results/report folders, hidden directories,
symlinks and `sample_*`/`attempt_*` run folders. Ambiguous requirements need an
explicit `spec2code.project.json` selection.

Individual **Choose** buttons offer existing server paths, a browser file upload,
or the server's native picker. Related source/header files should be imported
together to preserve include structure. Inputs can also be entered directly.

Enabled critics show essential settings; **More options** expands advanced
controls. Collapsing preserves the values. Disabled critics are compact rows.
Frama-C's verification header is specified once in Inputs. VerNFR control/data
checks retain separate options in pipeline JSON; the standalone Verify page
continues to support its combined VerNFR selector.

## Model providers

Selected models appear as compact removable chips. Use the **+** (Add model)
button to search or filter by OpenAI, OpenRouter, Anthropic, Bedrock, Ollama,
or vLLM. Providers with no discovered models show configuration guidance.

Add the OpenRouter key in **Settings → OpenRouter**, or set
`OPENROUTER_API_KEY` in the server environment/`.env`. IDs use
`openrouter/<vendor>/<model>`. The vendor/model ID is preserved for inference.
The connection test validates `/key`; discovery filters advertised non-text
modalities. `OPENROUTER_BASE_URL` supports compatible proxies/testing. A listed
model is not a guarantee of inference access or credit.

Ollama accepts either its server root or `/v1` URL consistently. Direct OpenAI
reasoning and Responses-only variants use the corresponding request handling;
unsupported parameter errors have bounded compatibility retries. Authentication
and quota errors are not treated as parameter errors. No inference request is
made merely to populate the model list.

## Focused result tabs

The live Results page and generated `reports/last-run.html` use the same template
and renderer, without a chart CDN.

The run overview summarizes attempts, generation failures, findings and measured
runtime. Select an attempt to inspect its evidence in the tabs below; historical
attempts load their saved artifacts when available. Totals are marked partial
when older records lack finding counts. Generation failures are shown explicitly,
not as a successful empty set of critic checks.

Diagnostic markers expose details on hover or keyboard focus. Frama-C details
include named unproved goals, and MISRA findings retain their rule classification.

| Tab | Content |
| --- | --- |
| Overview | Overall verdict, operational blockers, stop reason, important issues and a compact critic table |
| Critics | All findings or one critic's findings, relevant metrics/charts, commands and raw tool evidence |
| Code | C/header source, diagnostic markers and verification artifact access |
| Prompt | Full prompt used for the displayed attempt, including repair feedback |
| Response | Raw model response for the displayed attempt |
| Execution | Attempt history, measured runtime and config snapshot |

Selecting a critic in Overview opens its details. A finding's **View** action
shows the full diagnostic and can jump to its source line when the artifact is
available. Tool/timeout/skip outcomes remain distinct from code failures.

There is no default grid of generic charts. Proof charts belong to Frama-C;
memory/binary-size charts belong to their respective critics. They appear only
when data is reported and identify the owner. Execution shows measured critic
runtime as a pie chart when available: slices use measured seconds, with exact
seconds and percentages in the legend/table. Missing timings remain unknown and
are excluded from the shares. All-zero measurements have a neutral empty state.
Execution and run-overview timing charts separate measured model invocation,
critic and remaining elapsed time using consistent categories and colors.
Missing measurements remain unknown rather than being treated as zero.
Execution shows repair/attempt figures only when multiple attempts
exist. Useful figures still support SVG downloads and exact-value tables.

Runner's execution log shows critic progress and summarizes test cases. Turn on
**Full log** to see all captured output. The log also supports fullscreen,
auto-follow and reconnecting to the same job after a temporary connection loss.
Reconnecting does not start another run.

New generation runs retain an effective `configuration` snapshot in each result
and a CLI `config.json` beside `output_pipeline.json`. **Run again** loads that
snapshot into Runner. Existing older results remain readable but cannot recreate
a missing config snapshot. **Download evidence** exports the sample itself.

For runs with multiple models or independent samples, use the **Model** and
**Sample** selectors on Results. The attempt timeline shows initial generation
and repairs for the selected sample. Existing runs can use the same selectors
when their `output_pipeline.json` is available.

Offline reports embed sample and repair evidence, including source/header text.
External artifacts and Run again need the server; download the configuration
from Execution to reuse it.
The six tabs support keyboard navigation, and Overview stays graph-free on
narrow screens too.

## Developer checks

```sh
python -m pytest -m "not native and not e2e" -q
node --test tests/unit/gui/test_analytics.cjs tests/unit/gui/test_run_monitor.cjs
```

With Playwright's Chromium installed, set `SPEC2CODE_BROWSER_TESTS=1` and run
`python -m pytest -m e2e -q`. The browser test covers config round-trips, zero
temperature, automatic uploaded-config matching, batch/unknown options, unavailable models, input import, critic
foldouts, Run again, focused result tabs, source navigation, SVG export,
mobile layout and offline reports.
