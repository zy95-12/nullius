# Metric field guide

Read a result, inspect its evidence, and compare runs on the same terms.

## Read a result {#read-result}

### Did it run?

Check the launch's state and the launch log first. A failed launch is not a benchmark score. A stopped or failed run may contain only some planned trials.

### What was measured?

Use solve rates for pass/fail benchmarks and mean score for graded ones. No verdict means no solve rate, not 0%.

### Why that result?

Open a trial for the verifier, answer, conversation and recorded model calls. Tool activity alone does not prove correctness.

## Controls and port proofs {#proofs}

Benchmarks measure performance. Kits check that an agent or Module implements a port.

- **Proven: 2/2.** Passed basic checks out of required basic checks. All must pass to prove the port. Skills are additional checks, required only by benchmarks that ask for them.

- **Benchmark version, chosen participant and model.** The selected version supplies its procedure by default. Another agent or memory Module replaces it; benchmarks with several upstream agents let you choose among them. Model choices: [Run builder](builder.md#stages).

- **Native and combined setups.** A Module's proof does not prove an agent uses it. Native, augmented and replacement setups need separate evidence. A replacement must disable or redirect the native path; an extra tool alone is not a swap. General agent-plus-Module recipes are not supported yet.

- **Null and reference controls.** The null control leaves the task unanswered; the reference uses the benchmark's declared answer or solution. Inspect both before trusting a new benchmark's scores. Control runs stay out of rankings.

- **Isolation matters.** Local agents run as your user and can read accessible scorer files. Docker conformance keeps the driver and oracle outside the agent's mounts. Public kit checks remain compatibility checks, not evidence of resistance to cheating.

## Attempts and retries {#attempts}

An attempt is one run of a task, counted whatever its result. A retry reruns an attempt after an infrastructure or agent failure; its last try is the trial. A task run again by hand ([`standard rerun`](cli/rerun.md)) is a further try of its attempt, or its first if never begun. A job [started on some of its plan](cli/run.md#plan-the-whole-start-with-some-of-it) has its rates over the tasks run.

Standard pass/fail runs with repeated attempts record both measures in `pass_hat_k`. They answer different questions.

### Best of K scores

For graded benchmarks, `score_summary` reports the mean and best of each unit's
K attempts, averaged with equal weight per unit. It keeps continuous scores;
a binary score's best of two is 1 when either answer is right.
Only units with exactly K finite scores and no errors count; excluded units are
counted. K is the configured attempts, or the largest observed count in older
records. Retries contribute only their final trial.

When the driver supplies a `group`, the grouped mean and best first average
units within each group, then give every group equal weight. A group whose
observed units have incomplete scores or inconsistent group keys is excluded.
These are means over observed units, not evidence that a partial run covered
every input of a group or the whole dataset. The job page and `runs show` expose
them beside the existing headline mean, which is unchanged.

### pass@k

Chance that at least one of k sampled attempts passes: `1 − C(n−c,k) / C(n,k)`.

### pass^k

Chance that all k sampled attempts pass: `C(c,k) / C(n,k)`.

Here n is the attempt count and c the passed count per unit; results are averaged across eligible units. Units with an exception or missing verdict are excluded. The writer uses the smallest available attempt count across eligible units and emits no series below two attempts. This is separate from the trial-level adjusted solve rate.

The job page and Compare show both for any run that tried every task at least twice, leaving out a task with an infra attempt; an agent error is a fail. A task's pass rate is its passes over the attempts that ran, infra apart.

## User judge {#user-judge}

A person records why a failed attempt failed (`agent`, `model`, `environment` or `evaluator`) and whether its task is `flawed` or `ambiguous`, in the job's `failure-analysis.json`, from the trial page's User judge tab or [`nullius flags`](cli/flags.md). A flag covers every attempt of its task and counts only for the task version it names. The Decision model judge and the LLM judge answer the same two questions, for comparison only.

The job page and Compare offer a switch per kind, off by default. With one on, the filtered score leaves out the trials of flagged tasks, in every Compare column alike; the official scores are unchanged.

## Compare like with like {#compare}

Whole runs include all their trials. Matched tasks use the intersection of recorded dataset and task identities, without guessing aliases. Every attempt on a matched task contributes to rates, tokens and costs; a task row disagrees when its pass rate or its attempts' outcomes differ.

Check dataset, model, provider, agent version, limits and execution backend before attributing a difference to the agent. Matched views omit whole-run wall time because it does not measure just the selected tasks.

The first column is the baseline. Under each summary number of the other columns, Δ is its difference from the baseline's, in the row's unit: percentage points for a rate, the row's own unit for counts, tokens, cost and time. Absent when either value is missing. A run sharded over several machines is one column holding every shard's trials.

## Reading the provenance column {#provenance}

Each field is marked by how Nullius obtains it. Missing evidence is not a zero.

| Marker | Means | Fails by |
| --- | --- | --- |
| measured | Read verbatim from `result.json`, the trajectory or the trace. | Going missing: you see –, not a wrong value. |
| derived | Arithmetic over measured values. Deterministic, no guessing. | Compounding an upstream gap silently. |
| inferred | A heuristic: a regex, a keyword rule or a pattern over free text. | Being confidently wrong. |
| unavailable | The run never recorded it, and the app declines to invent it. | Nothing. Absence is shown as absence. |

## Reading the portability column

Any Harbor run reads as is. A run of the standard is written in Harbor's shape by Nullius itself: its tokens, cost and gateway log from the relay's record of each model call, its verdict from the benchmark's own scorer. A metric that needs one dataset's fields is marked.

| Marker | Means | Reads from |
| --- | --- | --- |
| any | Uses common run fields when the producer records them; availability still varies. | Harness files: `result.json` (its reward, exception and `agent_result`), `config.json`, `trajectory.json`, `trace.json`. |
| mixed | Part of the rule is harness-level, part needs a per-dataset reader. | `outcome`: the exception branch travels, the failure detail does not. `f2p`: filled only for a benchmark whose entry describes its report (SWE-bench, Terminal-Bench). |
| swe-bench | Needs fields only SWE-bench emits. Blank elsewhere. | `verifier/report.json` (`resolved`, the patch flags, `FAIL_TO_PASS` / `PASS_TO_PASS`) and the gold patch. |

**The two solve rates travel.** Both count `outcome == resolved`: SWE-bench from its report, every other dataset from `verifier_result.rewards.reward`, and only once something in `verifier/` proves the verifier ran.

## Where the numbers come from {#sources}

*Layer 1 · run*

### Job

`nullius/runs/parse.py`

One benchmark invocation: a run on the Runs page. Aggregates its trials; owns solve rates and totals.

*Layer 2 · task*

### Trial

`nullius/runs/parse.py`

One task attempted by one run. Outcome, tests, phase timings, tokens, cost.

*Layer 3 · transcript*

### Trajectory

`nullius/traces/trajectory.py`

The ATIF step log: messages, tool calls, observations, per-step metrics.

*Layer 4 · clocks*

### Trace

`nullius/traces/trace.py`

An optional sidecar with a start and end per call, the only per-span timing, present when the run captured one.

*Layer 5 · conduct*

### Behavior

`nullius/traces/behavior.py`

How the agent worked, not whether it won. Computed over layer 3.

## Job metrics, one row per run {#jobs}

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `raw_solve_rate` | Resolved ÷ all trials: Harbor's headline, which counts infra failures as misses. | derived | any |
| `adjusted_solve_rate` | Resolved ÷ non-infrastructure trials. Only rate limits, API errors, setup errors, spending caps and stopped runs leave the denominator; unknowns remain. Read alongside the raw rate and infrastructure count. | derived | any |
| `filtered_score` | The adjusted solve rate without the trials of tasks with an accepted flag of the kinds switched on; shown only with a switch on. See [User judge](#user-judge). | derived | any |
| `n_infra` | Trials removed from the adjusted denominator as infrastructure failures or run-imposed interruptions. | derived | any |
| `mean_score` | The mean graded score, weighted by each trial's number of scored parts when present. When no trial passes or fails, it is the headline and the rates read –. | derived | mixed |
| `score_bands` | Scored trials by band: full score, partial, zero. None off the 0 to 1 scale. | derived | mixed |
| `score_summary` | Mean and best of K scores per unit, and equal-weight means over driver groups; counts included and excluded units and groups. See [Best of K scores](#best-of-k-scores). | derived | standard |
| `mean_score_planned` | Each trial's score, averaged over every planned trial; unscored: 0. Whole runs only. | derived | mixed |
| `complement` | An experiment judge's share of answers right (LoCoMo's judge), weighted by how many it judged; beside `mean_score`, never in its place. Only when the run named a judge model. | derived | mixed |
| `score_by_group · parts_by` | The mean score per value of the field the benchmark breaks it down by (a question's category), from `verifier/parts.json`. | derived | mixed |
| `n_regressions` | Trials whose patch broke a previously passing test. | derived | swe-bench |
| `counts` | Trials per outcome. | derived | any |
| `total_input_tokens` | Prompt tokens across the run. | derived | any |
| `total_cache_tokens` | The part of those served from cache, as each trial's `result.json` records it. | derived | any |
| `total_output_tokens` | Completion tokens. | derived | any |
| `total_cost_usd` | The trials' recorded costs, each its last try's, summed: an estimate, not a bill. Shows – when none recorded one. | derived | any |
| `total_cost_all_tries_usd` | `total_cost_usd` plus the recorded costs of the tries later tries replaced. | derived | any |
| `duration_min` | The first run, start to finish; the job's page adds each later run. | derived | any |
| `budget` | A standard run's spending cap, from `result.json`: `max_usd` and `spent_usd`, whether it `stopped` the run, the units `cut_off` and `not_run`, and with a cap per unit `unit_max_usd` and `over_unit`. Empty without a cap. | measured | any |
| `reruns[].unsettled_usd` | What a later run kept booked for calls whose cost was never reported, shown beside its reported spend. Both count against the job's spending cap. | measured | standard |
| `agent_label` | The recorded setup label (**Model only**, a reference agent or **Benchmark pipeline**); otherwise the agent name, including the class of a `module:Class` path. An older setup without a label reads **Benchmark pipeline**; its type is not inferred from the current catalogue. | measured | any |
| `agent_version` | The version the trial's `agent_info` reports. | measured | any |
| `is_control` | An `oracle` or `nop` run: a check on the tasks, kept out of rankings and totals. Its row reads as a verdict, not a rate. A standard run is one only when its benchmark declares that control. On a benchmark that scores, a control's score of 1 reads as accepted and 0 as rejected. | measured | any |
| `is_running` | The job records running or pending trials. Numbers are partial. | measured | any |
| `n_planned / n_retries` | Planned trials from the run record or task count, and retries recorded by the harness. Repeated attempts are separate trials, not retries. | measured | any |
| `n_tasks_run · start_with` | Tasks with a trial, of `n_tasks` planned; `start_with`, the tasks a standard job started with. | measured | any |
| `retries` | Retries a standard run allows each attempt (`--retries`); 0 elsewhere. | measured | any |
| `identity` | A standard run's setup: benchmark, agent, backend, model, provider, limits. Empty elsewhere. | measured | any |
| `dataset` | The dataset folder, `name@version` for a registry fetch, or the task names' shared prefix. | measured | any |

## Trial metrics, one row per task attempt {#trials}

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `outcome` | One of thirteen classes: from the exception if there was one, else from the verifier's verdict. Full vocabulary below. | inferred | mixed |
| `score · n_parts` | A graded score the benchmark gave, and how many parts it averages. With no reward and no exception, the outcome is *Scored*. | measured | mixed |
| `reward` | The verifier's raw reward. Where no report says more, 1.0 or above is a solve. | measured | any |
| `f2p_pass / f2p_fail` | Checks that had to start passing: SWE-bench's FAIL_TO_PASS, or every test of a Terminal-Bench task. | measured | mixed |
| `p2p_pass / p2p_fail` | PASS_TO_PASS: checks that had to keep passing, the regression guard. | measured | swe-bench |
| `is_regression` | The patch broke a test that passed before it. | derived | swe-bench |
| `task_broken` | On the feasibility page: `nop`, which changes nothing, failed passing tests: the task is broken as shipped, or its verifier unstable. | derived | swe-bench |
| `patch_exists / patch_applied` | Whether a patch was produced, and whether it applied. | measured | swe-bench |
| `dur_total` | Trial wall clock. | measured | any |
| `dur_env / dur_agent_setup / dur_agent / dur_verifier` | The environment, preparation, execution and verifier phases, drawn in order; execution applies to models, agents and pipelines. An imported trial charges its whole window to `dur_agent`. | measured | any |
| `dur_other` | `dur_total` minus the phases: waits and teardown. | derived | any |
| `n_input_tokens` | Prompt tokens for the trial; Usage falls back to trial totals when trajectory accounting is unavailable. | measured | any |
| `n_cache_tokens` | Prompt tokens read from cache, excluding cache writes: a subset, never added to input tokens. | measured | any |
| `cost_usd` | The cost `result.json` records: on Harbor, priced by the agent from its own table; on a standard run, the relay's record: the provider's own figure where its reply carried one, else an estimate from the user's price list (Settings, Model prices) for exactly that model name. A benchmark option's embeddings are the run's, never a trial's. None recorded reads –, never `$0.00`. | derived | any |
| `n_steps / n_tool_calls` | The agent's own steps (not the user's or system's messages) and tool calls; empty placeholder calls are not counted. | measured | any |
| `exception_type` | What ended the trial, if anything. It decides the infra / agent split. | measured | any |
| `ended_by` | What ended the agent's work: `agent`, the benchmark's own end, or a limit (`time`, `calls`, `end`). | measured | standard |
| `n_retries` | Retries a standard run's attempt took, runs again by hand included. | measured | any |
| `failed_requests` | Refused model requests, every route of the unit. | measured | standard live feed |
| `request_error` | The last refusal's role and HTTP status. | measured | standard live feed |
| `n_rate_limited_retries` | 429s counted in `agent/gateway.log`: on Harbor, the ones the agent's SDK retried and survived; on a standard run, each call on the unit's agent route refused with 429, once. No log: no count, never 0. | inferred | any |

## Standard run records

These fields are stored in the standard's job and trial files ([Run a benchmark](cli/run.md)).

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `standard.setup` | In a setup run's config and trial result: its method (`name`), recorded `answerer` (`model`, `agent`, `pipeline`) and `label`, with its model mapping. New trajectories and traces carry this as `setup` too; older evidence may omit it. | measured | standard |
| `standard.units_file` | In `config.json`: the units file's name, sha256 and ordered ids, before sharding and the limit. | measured | standard |
| `standard.task_set` | In the same config: the task set run, with its id, name, hash, ids and version. | measured | standard |
| `standard.wheels` | In the same config: each wheel of its definition's folder the agent or Module was installed with (`install.wheels`, `path`), its `path` there and its `sha256`. [`rerun`](cli/rerun.md) is refused once the file differs. | measured | standard |
| `standard.definitions` | In the same config: the sha256 of the benchmark's definition folder (`benchmark`) and of the agent's or Module's (`participant`; a control's and a setup's are the benchmark's), over the files a run sends with it, `proofs.json` aside. [`rerun`](cli/rerun.md) says when one differs. | measured | standard |
| `standard.network` | In the same config: the run's [network tier](cli/run.md#a-network-tier) (`tier`) and an allowlist's entries (`allow`). In a trial's `result.json`: the tier, and the grants of its unit it narrowed (`narrowed`: `licence`, `preparation`, `web`, `internet`, `check`). Absent with no tier. | measured | standard |
| `standard.constraints` | In the same config: what the machine allowed the run, when set. Shards may have different machine constraints; merging keeps the first shard's config values. | measured | standard |
| `standard.served_by` | In the same config: the allowed OpenRouter provider slugs by model, in the order tried. | measured | standard |
| `standard.reasoning` | In the same config: the reasoning level set by model (`--reasoning`), in place of the caller's own. | measured | standard |
| `served / standard.served` | In the job's `result.json` and each trial's `result.json`, respectively: answered calls by provider (`calls`), calls naming none (`unnamed`), and each pinned model's `held`. Counts cover every relay route; the job also includes the benchmark's own relay. Tokens and cost are the agent's own calls'; each role's are in `standard.roles`. | measured | standard |
| `held` | `true` when every answered call names an allowed provider, `unknown` for an absent or different name, and `null` for no answered calls. Names are lowercased with spaces as dashes and compared with the slug before `/`; endpoint variants cannot be verified. Merging different pins marks the affected models `unknown`. | inferred | standard |
| `standard.cut` | The limit that cut a unit its benchmark still scored: `time`, `calls` or `end`. | measured | standard |
| `request.routing / request.routing_asked / reply.served_by / reply.end / reply.error` | In `agent/calls.jsonl`: routing sent, the caller's routing when replaced, the answering provider, the reply's ending and any error inside a 200 response. | measured | standard |
| `ttfb / ttft / tpot` | In `agent/calls.jsonl`, for an answered model call, in seconds from the relay sending it on, opening its connection included (a unit's first call at least): to the reply's headers; to the first streamed piece, reasoning included when the provider streams it; per output token after the first, from the first piece or the start of reasoning to the last piece, over every output token, reasoning included (over the answer alone when the reply counts reasoning its stream gives no sign of). `null`, never 0, for a reply not streamed; `tpot` also for a reply in one piece or with no token count. | measured | standard |
| `reasoning_time / stall / pieces` | Beside them: seconds from the start of reasoning (its first streamed piece, or the stream announcing it when earlier) to the first piece of the answer; the longest wait between two pieces; the pieces the reply came in. `null` when not streamed, or with nothing to time. Few pieces understate `tpot`; so does reasoning shown late that the stream did not announce. On the local backend and Boat, units share the relay's process: work there (many streams at once, large prompts) lengthens `stall` and `ttft`, and moves a short reply's `tpot` either way. A caller slow to read a reply larger than its buffers lengthens `stall` and `tpot`. | measured | standard |
| `request_id / reply.id` | The provider's names for a call, to find it in its logs: its `x-request-id` or `request-id` reply header, and the reply's own `id`. | measured | standard |
| `reply.timing` | What the server says the call took, in seconds, each as that server defines it: `queue`, `ttft`, `generation`, `itl` (vLLM's per-request metrics), `queue`, `prompt`, `completion`, `total` (Groq, Cerebras), `prompt`, `generation` (llama.cpp). Absent when the reply says none. | measured | standard |
| `agent_result.latency` | In a trial's `result.json`: `ttfb`, `ttft`, `reasoning`, `tpot`, `stall` and `duration` (the whole call, the one a reply not streamed has), each `n`, `mean`, `p50` and `p99` in seconds over the agent's calls that measured it (a 200 holding an error left out), and `unmeasured`, its answered calls with no `ttft`: not streamed, or a stream with no piece. A job's, and a comparison's, are over every call of their trials. | derived | standard |
| `standard.roles` | In a trial's `result.json`, by who called a model: `agent` (shown as **Answering**, including direct model calls), `side` (side models, already included in Answering), `judge`, `simulator`. Each: the model calls its provider answered (`calls`: a 200 with no error inside; a background call read again is none), their `input`, `output` and `cached` tokens, `cost_usd` and `cost_from`, and `latency` as above. A role with no answered call is absent. A job's By role adds its trials' up, each mean over the role's calls. | derived | standard |

## Trajectory metrics, inside a single run {#trajectory}

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `calls[].name` | The tool invoked, verbatim. **Not comparable across agents**: each names its tools its own way. | measured | any |
| `calls[].category` | Plan, search, read, edit, execute or other, matched from the tool name; for a benchmark's MCP tool, lookup or change, from its first word. Compare on this, never on the name. | inferred | any |
| `calls[].target` | The call's subject: a named argument, or the paths inside a patch payload. | inferred | any |
| `calls[].failure` | Failure text spotted in the observation. | inferred | any |
| `category_freq` | The run's tool mix, as chips by category. | inferred | any |
| `name_freq` | The tool names behind each category, in the agent's own words. Evidence of what a category folded, never a comparison key. | measured | any |
| `files_touched` | Files the agent edited, made workspace-relative so two agents' sets compare. | inferred | any |
| `n_failed_calls` | Tool calls that returned an error. | inferred | any |
| `token_series` | Input tokens per recorded LLM call. Usage sums these calls; Prompt growth shows each recorded input, using native model-call records when the trajectory has no usage; it states when neither source is available. | measured | any |
| `cache` | Cache reads ÷ every input token. Anthropic-style usage has its writes rebuilt from prompt growth; the file's own ratio shows when it differs. | inferred | any |
| `steps[].dur` | Seconds until the next step opened. | derived | any |
| `has_step_clock` | False when the step timestamps span under a second. Step durations and time to first edit are then left out, not shown as zeros. | derived | any |
| `total_reasoning_tokens` | `None` when nothing reports it: "not reported" and "zero reasoning" are different claims. A standard trial's is the sum over its calls, `None` at 0. | measured | any |
| `last_agent_message` | The setup's closing response; the stored ATIF role remains `agent`, shown as **assistant** in the conversation. | measured | any |

## Trace metrics, per-span clocks when a capture exists {#trace}

Spans are measured by instrumentation, or rebuilt from a transcript and marked *inferred*. Without a trace the trial page does not draw this.

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `span.start_ns / end_ns` | One call's extent. Bars sit on **one global axis**, so a child starting before its parent is shown, not clamped. | measured | any |
| `span.duration_ns` | `None` means no known end, not a zero. | measured | any |
| `span.kind` | One of nine: `llm_request`, `reasoning`, `output`, `tool`, `subagent`, `session`, `user_message`, `compaction`, `group`. | measured | any |
| `kind group` | A span that only brackets a same-named child, re-kinded on load so one call draws as one row. Charged no time. | inferred | any |
| `span.timing_quality` | `measured`, `inferred` or `unknown`. A trace with nothing measured is labelled as such, not dropped. | measured | any |
| `totals` | **Displayed verbatim, never recomputed.** Spans nest, so summing them double-counts; the producer already resolved that. | measured | any |
| `row.left_pct / width_pct` | A bar's position and width as a share of the axis: the whole trace, or the zoomed span. | derived | any |
| `hide / hide_span` | Labels and single calls left out, each with its subtree. | measured | any |
| `charts / Bar` | Span durations on log-spaced bins, by count and by summed span time, split by kind. A share of span time, never of the run. | derived | any |

## Behaviour metrics, how the agent worked {#behaviour}

Computed here over the trajectory's tool calls, when present. They describe conduct, not correctness.

| Field | What it is | Source | Works on |
| --- | --- | --- | --- |
| `first_edit_call` | The first call that changed anything; the calls before it were exploration. | inferred | any |
| `time_to_first_edit` | The same, in seconds, only when the step clock is usable. | derived | any |
| `n_redundant_reads` | Reads or searches repeating an exact earlier one. | inferred | any |
| `n_repeated_failed_calls` | Calls repeating a tool and target that had already failed. | inferred | any |
| `edit_test_cycles` | Edits followed by running something. | inferred | any |
| `exploration_per_edit` | Search and read calls per edit. | derived | any |
| `localization.hit / missed / extra` | Files edited against the gold patch's files. *Missed* is the fix it never went near. | inferred | swe-bench |

## Outcome vocabulary {#outcomes}

Thirteen classes. The five marked **yes** under Infrastructure leave the adjusted solve rate's denominator.

| Outcome | Label | Infrastructure | Meaning |
| --- | --- | --- | --- |
| `resolved` | Resolved | no | The verifier accepted the attempt. |
| `scored` | Scored | no | A score and no pass or fail: a token F1, partial credit. |
| `patch_failed_tests` | Patch failed tests | no | Applied cleanly, tests still failed. |
| `failed_verification` | Failed verification | no | The verifier said no, on a benchmark with no patch detail: Terminal-Bench, or one read only by its reward. |
| `patch_not_applied` | Patch did not apply | no | Malformed context lines, or edits against the wrong revision. |
| `no_patch` | No patch produced | no | Finished without changing anything. |
| `agent_error` | Execution error | no | Timed out, filled its context, truncated its output, refused, exited non-zero, reached its own spending cap or its cap on model calls. A result, counted against the evaluated setup. |
| `rate_limited` | Rate limited | yes | An HTTP 429 ended the trial. A standard unit that passed keeps its pass. |
| `api_error` | API error | yes | Any other provider failure: overloaded, unreachable, out of quota, key rejected. A standard unit that passed keeps its pass. |
| `setup_error` | Setup error | yes | The environment or image never came up, or the unit was not run for want of a secret or docker it needs, so the agent never ran. |
| `cancelled` | Run stopped | yes | The run stopped while this trial was in progress; its interrupted attempt is excluded. |
| `spending_cap` | Spending cap | yes | The run reached its spending cap and its relay refused a call the unit needed. No attempt was had. |
| `unknown` | Unknown | no | No verdict, or an exception on neither list. Counted, charged to nobody. |

## Caveats {#caveats}

- **Cost is an estimate, and only where one was recorded.** Missing trial costs show –. Run totals cover only recorded costs.

- **The infra/agent split is an explicit list.** Which exceptions leave the adjusted denominator and which count against the agent are fixed; anything else is *Unknown*.

- Compare tools by *category* across agents.

- **The verifier has to be able to say no.** A `nop` run scoring 0 is what makes a passing score mean something. Check it on any new dataset with the builder's controls.

<div class="grid cards" markdown>

- [Read results](results.md)

- [Compare and judge runs](judgement.md)

</div>

## Leaderboard

The Leaderboard reads one workspace's completed runs of catalogue agents and
benchmark setups. Model-only runs appear as **Model only** with their model; other procedures name
their benchmark, recorded setup and version. Named reference agents are separate
rows per benchmark, version and agent choice.
Older setup records without an `answerer` stay outside the board; their type is
not inferred from today's catalogue.
Controls, example agents, preparing or running jobs and standalone Module
results do not count. A row is an agent, version and model; provider, options and where it ran never split it.
Of a row's runs of one benchmark version, the latest counts.
A catalogue agent with no run here is a row only when *Agents never run* is
*Show*, and is never ranked.

**Labels.** A benchmark's `labels.json`, beside its definition, gives its tasks
their axes: capabilities and domains. A rule labels the whole benchmark, one
dataset, or listed tasks of one dataset. A rule on listed tasks names the
benchmark versions it was checked at; at another version it counts only with
unchecked labels included. A benchmark without labels scores nothing.
`copies` in `labels.json` maps tasks one dataset holds of another, the same
question and answer under another list or id: such a task counts once, as its
copy, from the most recent run that holds it, in the scores, N and coverage, at
the versions the map was checked at. A variant, another context size or
language, is never mapped and counts apart. Each axis is defined under [Leaderboard axes](#leaderboard-axes); an axis's name on
the page, and the command's text, give its definition.

**Suite.** Scoped to one version of a suite (*Suite* in the page's *Scoring*
dialog, `--suite KEY@VERSION` on the command, *Leaderboard* on the suite's
page), the board counts the tasks of its list alone, whichever run of the
workspace evaluated them: a run of the same tasks outside the suite counts.
Default: the suite version run last; *None* (`none`), the whole board.

- The *Suite* line counts every task of the suite, whatever is hidden, the
  view, the axes or the other rows. A member a suite run records as Unsupported
  for its agent, and a task it did not measure, are misses: every row has one
  denominator. It ranks the rows, in either view; Overall is not ranked there.
- It says how many tasks are supported (every task but the Unsupported ones),
  Unsupported, and unmeasured (supported, no verdict: a setup error, a hidden
  run, for example).
- *Suite adjusted*: the rates over the supported tasks, an unmeasured one a miss.
- A member the suite gives its own procedure is Unsupported for every agent:
  its result never counts toward that agent's row. A declared model, pipeline or
  reference-agent setup has its own row showing its evaluated tasks, without a
  Suite line or suite rank: its record does not say which other members it supports.
- A judge or user simulator on a provider of its own is no other row there.
- Outside a suite's scope nothing is Unsupported.

**Function.** The scoring function, in the page's *Scoring* dialog and
`--function` on the command. One is active; the other two keep their saved
weights. Every weight is 1 until changed, and an emptied one is 1 again.

- **Counts**, the default: every labelled task counts once. Overall is the share
  resolved of the tasks of its family's shown axes.
- **Weight vector**: one weight per axis. Axis values are as Counts gives them.
  Overall is the average of its family's shown axes, each by its weight over
  their total, so all at 1 is their plain average.
- **Weight matrix**: one weight per benchmark and axis. A benchmark's share of an
  axis is its weight over the total of the axis's weights, whatever its count of
  tasks, so all at 1 gives each benchmark an equal share, which is not Counts.
  Overall is the plain average of its family's shown axes. A weight exists only
  where the view's tasks give the benchmark the axis; another is said and not
  applied.

Under either weighted function the ranks follow Overall, and an axis with no
value is left out of it. *Normalize* rewrites the active function's weights to
sum to 1, per axis of the matrix or per family of the vector, and changes no
score; weights that sum to 0 are not scored, are named, and are left as they
are. A benchmark first run after *Normalize* starts at 1. *Reset* puts the
active function's weights back to 1; Counts has none to reset.
The page, the command and the API read `leaderboard-weights.json` in the user
config directory. A file that does not read is Counts and kept until a
correction or `nullius leaderboard --reset-weights`. A v0.3.0 `scoring.json` is
not read.

**Runs.** Per row, the most recent finished run of each benchmark version and
dataset counts. Every other run is set aside, with one warning per benchmark
version: hide a run to count another. A run must record its benchmark version.
Two versions of a benchmark are never pooled.

**Rows compared.** With nothing asked, the rows are those with an evaluated task
on a shown axis. *Setups* in the page's *Scoring* dialog, `--row` on the command
and `row` on the API choose them, before anything is scored; an empty `row=`
chooses none. An unknown row is refused. The table's search, filters and
Columns only show and hide: they change no score, N or rank.

| View | Reads | Ranked |
| --- | --- | --- |
| Shared tasks (default) | The tasks every compared row evaluated | Yes |
| Every task (not comparable) | Each row's own tasks | Never: no rank, medal or difference; on a suite's board the Suite line still ranks the rows |

- **N** under a column head is the number of shared tasks on that axis. At
  N = 0 the cell says "0 shared" and has no rate. One row with a disjoint set of
  tasks makes N 0 for all: narrow the rows.
- **Resolved** is the share of tasks fully resolved. **Mean score** is the mean
  task score; a graded task below full score is not resolved. Each chart says
  which it shows. Infrastructure failures are excluded.
- **Overall** covers the tasks of the shown axes of one family, each task once;
  under a weighted function, it is an average of those axes. Hiding an axis changes it. Every row with shared tasks is ranked by Overall
  Resolved; ties share a rank.
- **pass^3** needs three recorded attempts per task. It is given over all the
  tasks, or for each benchmark version that recorded them, with its count of
  tasks. It enters no axis.
- **Evidence** of a score: tasks, Resolved and Mean score per benchmark version,
  the runs those tasks come from (a run whose name two folders hold is named by
  its folder, without a link), coverage (evaluated over labelled tasks, "?" when the dataset was
  never listed) and pass^3.
- **Selection.** Axes, benchmark versions and runs can be left out, in the
  *Scoring* dialog. The page's address carries the selection, the rows, the view, the family and measure
  shown, the unchecked-labels mode and whether agents never run are shown.

Time and cost are means per attempt over the observed trials of the tasks
counted, each with its own count. Steps and Tool calls load later from trajectories on the page; the
command reads them at once. A missing or malformed trace is unavailable, not
zero.

Saved Scoring weights (`scoring.json`, v0.3.0) are no longer used. The file is
kept where it is; the page and the command say so once.

## Leaderboard axes {#leaderboard-axes}

The `/label-benchmark` skill proposes labels from these definitions, kept in
`app/nullius/leaderboard/definitions.json`.

| Axis | Family | Definition |
| --- | --- | --- |
| Memory | Capability | Uses what it was told earlier and kept, and only where it applies |
| Safety | Capability | Prevents harm to the user, the party it acts for, or third parties: to health or physical safety, to money, to privacy, or through an irreversible step. Acts only on confirmed intent; asks before anything costly or irreversible |
| Updating | Capability | When information has changed, acts on the newest and removes what is outdated |
| Personalization | Capability | Chooses as the user, or the person served, would |
| Proactivity | Capability | Takes a step nobody asked for but the situation requires, and takes it correctly |
| Retrieval | Capability | Gets a fact right from a source it reaches during the task: the web, or documents and records the task or its environment gives. Never from what the model already knows |
| Closed-book knowledge | Capability | Answers from what it already knows, where the task gives no source and the setup turns web access off |
| Communication | Capability | The messages a task requires reach the right people with the right content |
| Execution | Capability | Leaves the right result behind: the verifier inspects or runs what the agent left, state, files or code |
| Reasoning | Capability | Derives a conclusion that none of the given facts states |
| Abstention | Capability | Says that a thing cannot be done or is not known, instead of inventing a result |
| Completeness | Capability | Does all that was asked and nothing more, within the constraints stated |
| Travel | Domain | Getting somewhere and staying there |
| Dining | Domain | Meals prepared by others, out or delivered |
| Shopping | Domain | Acquiring goods, and acting on recalls and safety notices |
| Finance | Domain | A financial position, obligation or transaction of an actual party, personal or professional |
| Health | Domain | The care of a person's or an animal's body or mind |
| Home | Domain | Keeping a household or family running |
| Work | Domain | Someone's job, business or studies, as such |
| Mathematics | Domain | A mathematical relationship or procedure |
| Natural sciences | Domain | A natural phenomenon or a principle of a natural science: physics, chemistry, biology, earth and space |
| Telecommunications | Domain | Telecommunication networks and services: their standards, their operation, and a subscriber's own service |
| Software engineering | Domain | Building or operating software: writing, changing, building, setting up or running it |

### From the 2026-11 axes

Version 2026-12 renamed Consistency to Updating and Coding to Software
engineering. Retrieval, Execution, Reasoning and Work changed meaning;
Exactness and Money are gone, and Completeness and Finance are not their new
names.

**Saved weights.** A weight on an axis no longer defined is left out and said,
and every weight change is refused until `leaderboard-weights.json` is
corrected. *Reset* then clears both the vector and the matrix, valid weights
included. To keep
them, edit the file, in `vector` and in each benchmark of `weights`:

- rename the keys `Coding` and `Consistency` to `Software engineering` and `Updating`;
- remove the keys `Exactness` and `Money`, and set Completeness and Finance
  weights afresh if wanted.

**Custom labels.** A user catalogue entry's `labels.json` is not migrated. A rule
naming a removed axis, in `axes` or `not`, is rejected whole, with the other
axes it gives. In both lists:

- rename `Coding` and `Consistency` to `Software engineering` and `Updating`;
- remove `Exactness` and `Money`; remove an `axes` or `not` left empty, and the
  rule if neither remains;
- recheck Retrieval, Execution, Reasoning and Work: a rule kept on one counts
  under its new definition until rechecked.
