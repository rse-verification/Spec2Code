# Critic outcomes and automatic repair

Every result produced by the critic runner has an explicit `outcome` alongside
the existing `success`, `score`, `summary`, `metrics`, `findings` and `raw_output`.
Built-in critics expose the same fields when called directly.

| Outcome | Meaning | Automatic code repair |
| --- | --- | --- |
| `passed` | The critic completed its check successfully | Not needed |
| `failed_verification` | Generated code failed the check, including source syntax errors | Eligible |
| `tool_error` | Tool invocation, configuration, output parsing or execution failed | Stopped |
| `timed_out` | The process or a proof goal exceeded its time limit | Completed WP runs with unproved goals are eligible; process timeouts stop repair |
| `skipped` | A check could not be evaluated: unavailable tool, failed dependency, no enabled analysis or no proof obligations | Normally stopped |

`success` is true **only** for `passed`. `repairable` is true for
`failed_verification` and completed WP invocations with proof-goal timeouts.
Scores remain available for partial progress and existing
consumers; a score never overrides the outcome. Tool errors and skipped checks
have score zero. WP proof counts remain in metrics even if execution failed.

An empty critic selection is incomplete (`critics_outcome: skipped`,
`critics_success: false`), rather than evidence of a verified program.

## Frama-C/WP

A passing runtime result requires a zero exit code and a valid, nonempty proof
summary with all obligations proved. A nonzero or missing exit code cannot pass
even if stdout contains `Proved goals: N / N`. Source syntax errors remain
repairable; invalid options, fatal tool errors and missing/malformed proof
summaries are tool errors. Zero obligations is a skipped check; proof-goal
timeouts retain the `timed_out` outcome with `reason: proof_goal_timeout`.
When the process completed with exit code zero and a valid positive goal count,
they are eligible for the configured code-repair attempts. This does not claim
that the timed-out properties are false. A whole-process timeout or tool error
remains an operational blocker.

Exit codes are interpreted according to each tool's protocol. For example,
Valgrind's configured error-exit code and the MISRA addon's nonzero exit code
can accompany genuine findings. They are not automatically tool errors.

## Aggregation and repair

Sample outputs include:

- `critics_outcome`: aggregate outcome, prioritizing tool errors and timeouts.
- `critics_outcome_counts`: counts for all five outcomes.
- `critics_success`: at least one critic ran and every selected critic passed.
- `critics_repairable`: there is a repair-eligible failure and no operational blocker.
- `critics_blocking`: names of critics requiring an operator/configuration fix.

The pipeline records every result and continues running independent critics
when one raises an exception. Cancellation/interrupts still propagate.
If there is an operational blocker, the generated files and diagnostics are
saved and automatic repair stops with
`generation_stop_reason: critic_infrastructure_failure`. No further model
generation calls are made for that sample. Other samples/models still run.

The dependency exception is Valgrind skipped after failed compilation: its result
contains `reason: dependency_failed` and `blocked_by: compile`. When compilation
failed because of the generated code, that skip permits repairing the compiler
failure. If compilation itself had a tool error, repair remains blocked.

Repair prompts include repair-eligible failures, with proof-goal diagnostics and
full raw evidence for completed WP goal timeouts. One repair iteration permits
two generation attempts: the initial implementation and one repair by the same
model. Repair may still fail; the configured attempt budget is always respected.
Malformed LLM output
continues to use its existing parse-repair path. Artifact-writing errors are
operational failures and do not request code repair. Attempt history retains
outcomes so the live and offline reports distinguish these cases.

## CLI exit status

The default exit code remains zero when orchestration completes. For automation:

```sh
python -m spec2code.cli.run_pipeline --config run.json --no-open-report --fail-on-critic-failure
```

With this flag, exit **0** means every final sample in every configuration passed
all selected critics. Exit **1** means at least one final sample failed or was
incomplete, including exhausted parse repairs, tool errors, timeouts, skipped
checks and empty critic selections. Earlier failed attempts that were repaired
successfully do not cause a nonzero exit. Reports are generated before returning.
Argument/configuration exceptions retain their existing behavior.

## Custom critic compatibility

Legacy plugins returning a boolean `success` and a valid numeric score continue
to work: true maps to `passed`, false to `failed_verification`. Plugins should
provide explicit outcomes for operational failures. The runner normalizes
results, contains exceptions and converts invalid/contradictory verdicts into
`tool_error`. Optional `reason` and `blocked_by` fields provide structured context.

Use `outcomes.standardized` on new built-in `run()` methods and set `outcome` at
each operational failure branch. Avoid classifying tool setup problems as code
failures: that would send irrelevant diagnostics into automatic repair.
