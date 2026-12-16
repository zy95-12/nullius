# Read jobs

List the jobs under a root, open one, compare several, list the workspaces.

```bash title="The reading commands"
nullius runs      list <root>... [--json]
nullius runs      show <root> <job id> [<trial>] [--json]
nullius runs      show <root> <job id> <trial> --call N --request
nullius runs      show <root> <job id> <trial> --calls
nullius compare   <root> <job id> <job id>... [--matched] [--exclude KIND]... [--json]
nullius workspace list [--home DIR] [--json]
nullius standard traces <dir> [--dry-run]
```

## Inspect and compare saved jobs

1. List the jobs under a root.

    ```bash title="List"
    nullius runs list ./jobs
    ```

2. Open one; compare two on their shared tasks.

    ```bash title="Show and compare"
    nullius runs show ./jobs run-a
    nullius compare ./jobs run-a run-b --matched
    ```

3. `--json`: one document on stdout.

    ```bash title="JSON"
    nullius runs show ./jobs run-a --json > /tmp/run-a.json
    ```

!!! note "Reads only"
    None launches an evaluation.

| Command | Gives |
| --- | --- |
| `nullius runs list <root>...` | The runs, as `/runs` lists them |
| `nullius runs show <root> <id>` | A job: trials, outcomes, counts, solve rates, mean scores, [best of K scores](../field-guide.md#best-of-k-scores), latency, usage by role, a folder's wheel and the network tier; a Harbor job folder of several agents: one run id per agent |
| `nullius runs show <root> <job> <trial>` | A trial: outcome, checks, usage, latency, usage by role, the network tier and what it let through or refused, exception, steps. Tool arguments and observations stay on the page |
| `nullius runs show <root> <job> <trial> --call N --request` | Call N's request as sent, rebuilt from the [exchange record](run.md#the-exchange-record); exit 4 when its hash differs |
| `nullius runs show <root> <job> <trial> --calls` | The trial's Conversation by model call, as JSON, redacted |
| `nullius compare <root> <id> <id>... [--matched] [--exclude KIND]...` | `/compare`'s cohort: whole, or matched on the tasks every job ran, without the trials a KIND flag (`flawed`, `ambiguous`) covers |
| `nullius workspace list [--home DIR]` | The workspaces, as `/workspaces` lists them |

Runs and Compare show a recorded Original configuration beside its served model, with any reasoning effort override. JSON keeps `model` as the served ID and adds `configuration`, `model_label` and `reasoning_effort`. The `setup` display label also remains available as `agent` for existing clients. Stored `agent_*` fields and paths keep their names for compatibility.

<div class="grid cards" markdown>

- [Read results](../results.md)

    The same reads on the pages.

- [Exit codes and output](exit-codes.md)

    What every command promises.

</div>

## Give past standard runs a trace

Standard runs write `agent/trace.json`, or `agent/trace.error.txt` if trace construction fails. `nullius standard traces` gives an earlier job the same file, from what its trials kept. It only adds that file: an existing trace is never replaced, and Harbor jobs and controls are left alone.

```bash title="See what it would write, then write it"
nullius standard traces ./jobs --dry-run
nullius standard traces ./jobs
```

A trial that ended early kept no ACP events: its trace has the model calls, and its tool calls at their start, with no duration.

## Leaderboard

```bash
nullius leaderboard --help
nullius leaderboard ./jobs
nullius leaderboard ./jobs --row KEY --row KEY --json
nullius leaderboard ./jobs --every-task --hide-axis Safety
```

Supply the result roots of one workspace. This reads completed jobs; it never
launches work. Without roots, there is no row unless `--never-run show`. Exit 0 means
the document was read; an invalid root exits 3, invalid arguments or an unknown suite or row 2.

| Option | Meaning |
| --- | --- |
| `--suite KEY@VERSION` | The board of one [suite](../concepts.md), its tasks alone, ranked by `Suite`: unsupported and unmeasured tasks count as misses; `Suite adjusted` keeps the tasks it fits ([Leaderboard](../field-guide.md#leaderboard)). `KEY`: its default version. Default: the suite run last; `none`, the whole board |
| `--row KEY` | A row to compare, repeatable; every row with an evaluated task on a shown axis by default. Keys are printed |
| `--every-task` | Each row over its own tasks, never ranked (under `--suite`, the Suite line still ranks the rows); shared tasks by default |
| `--hide-axis AXIS` | Leave an axis out of the columns and Overall |
| `--hide-version BENCHMARK@VERSION`, `--hide-run ID` | Leave a benchmark version or a run out |
| `--never-run hide\|show` | A catalogue agent with no run here as a row, never ranked; hidden by default, as on the charts |
| `--unchecked-labels omit\|include` | Count labels not checked at a run's version; the `LEADERBOARD_UNCHECKED_LABELS` setting by default |
| `--function counts\|vector\|matrix` | The scoring function, saved in the profile; `counts` at first. `vector`: Overall weighs each axis. `matrix`: an axis weighs each benchmark, and Overall is the average of the axes |
| `--weight BENCHMARK:AXIS=NUMBER` | Save one weight of the matrix, repeatable; no number is 1 again |
| `--axis-weight AXIS=NUMBER` | Save one weight of the vector, repeatable; no number is 1 again |
| `--normalize-weights`, `--reset-weights` | Of the active function: rewrite its weights to sum to 1, per axis of the matrix or per family of the vector, those that sum to 0 left and named; put every weight back to 1 |

The text names the function and lists its weights; JSON carries them under `function` and `weights`.
The page takes the same options in its address and gives the same numbers: see
the [Leaderboard](../field-guide.md#leaderboard). JSON carries, per row, its
key, identity, runs, rank and both views (`shared`, `every`): each axis's count
of tasks, Resolved and Mean score per benchmark version, Overall per family,
pass^3 with its count, and coverage; under `about`, each shown axis's
definition. Rates are fractions. Text prints every number as the page does: a row's
lead with one decimal, other percentages with one when needed, no value as `–`.

Text gives each axis its pass^3 and each family its means per attempt with
their observed counts; a row outside the view keeps its warnings. The command also reads the counted
trajectories for Steps and Tool calls; a missing or malformed trace leaves those
metrics at `–`. When the profile holds a `scoring.json`, the first line says
saved Scoring weights are no longer used; the file is kept.
