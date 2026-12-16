# Pages from a shell

Each page's command, or why there is none.

## Covered

| Page | Command |
| --- | --- |
| `/runs` | `nullius runs list <root>... [--json]` |
| `/job/<id>` | `nullius runs show <root> <id> [--json]` |
| `/trial/<job>/<trial>` | `nullius runs show <root> <job> <trial> [--json]` |
| A trial's Conversation, by call | `nullius runs show <root> <job> <trial> --calls` |
| `/leaderboard?suite=&row=&tasks=&hide_axis=&hide_version=&hide_run=&unchecked=&never_run=`; `&measure=mean_score` and `&family=domains` show the other of the two numbers and of the two families the command prints | `nullius leaderboard <root>... [--suite KEY@VERSION] [--row KEY]... [--every-task] [--hide-axis AXIS] [--hide-version BENCHMARK@VERSION] [--hide-run ID] [--never-run hide\|show] [--unchecked-labels omit\|include] [--json]`; its *Scoring* dialog holds `suite`, `row` (*Setups*), `hide_axis`, `hide_version`, `hide_run`, `tasks`, `never_run` (*Agents never run*), `measure` and `unchecked`, and *Function*, a weight of the matrix or of the vector, *Normalize* and *Reset*: `--function counts\|vector\|matrix`, `--weight BENCHMARK:AXIS=NUMBER`, `--axis-weight AXIS=NUMBER`, `--normalize-weights`, `--reset-weights`, all saved by its *Apply* as by one command; `nullius remote leaderboard` against a served Nullius |
| `/compare` | `nullius compare <root> <id> <id>... [--matched] [--exclude KIND]... [--json]` |
| `/workspaces/open/<name>` | `nullius serve <root>...`, `WORKSPACE=<name>` |
| `/workspaces` | `nullius workspace list [--home DIR] [--json]` |
| Settings popup (`/settings` opens it) | User `settings.json`, or the environment; `nullius paths` locates the file |
| Settings, API access | `nullius access create`, `list`, `revoke` |
| `/benchmarks` | `nullius standard list` for standard entries and suites; Harbor entries on the page |
| `/suites/<key>` | `nullius standard list`; its *Leaderboard*, `nullius leaderboard <root>... --suite KEY@VERSION` |
| `/agents`, `/modules` | `nullius standard list` includes agents, Modules, their ports and kit scores |
| A benchmark's *Task sets* | `nullius standard set list KEY` ([Task sets](task-sets.md)) |
| `/benchmarks/<key>/tasks/<dataset>` | `nullius standard units KEY --dataset D`; a set's, `set show KEY NAME` |
| Its *List tasks* (*List questions*) | `nullius standard units KEY --dataset D`, which makes the listing |
| Its *Pick at random* | `nullius standard set create KEY NAME --dataset D --sample N [--seed S]` |
| Save, rename or delete a task set | `nullius standard set create`, `--questions FILE` for questions within conversations, `--from-job` for a job's; `set rename`, `set delete` |
| A benchmark's *Prove it* | `nullius standard prove KEY [--units FILE]` ([Prove](prove.md)) |
| *Prove its ports* | `nullius standard conform KEY` ([Conform](conform.md)) |
| `/run` | `nullius standard run` per dataset and choice, `--shard I/N` per machine ([Run](run.md)); a suite, `nullius standard run SUITE@VERSION PARTICIPANT [--member BENCHMARK.DATASET]...` per choice ([A suite](run.md#a-suite)) |
| A suite launch's *Run again* | The same `nullius standard run SUITE@VERSION PARTICIPANT --name LAUNCH` again ([A suite](run.md#a-suite)) |
| A job's *Run selected again*, *Run the rest*, *Run a set* | `nullius standard rerun JOB_DIR --unit ID`, `--unfinished`, `--set NAME` ([Run tasks again](rerun.md)) |
| A host run's *Copy back*, on its job page | `nullius remote copy-back RUN` against a served Nullius |

## While the app runs

`curl localhost:5057<route>`:

| Page | Route |
| --- | --- |
| The live board | `/job/<id>/live` |
| A trial's conversation, spans, artifacts | `/trial/…/conversation`, `/trial/…/trace-span`, `/trial/…/artifact/<key>`, `/trial/…/artifact/<key>/download` |
| A picture the agent sent its model | `/trial/…/picture/<sha256>` |
| One task side by side | `/compare/task/<task>` |

## From another machine

`nullius remote` asks a served Nullius for the same reads, and checks, starts and stops its recipes: [From another machine](../api.md).

## No command yet

| Page | What it would be |
| --- | --- |
| `/judge/…` | `judge.cli job <root> <id> --confirm`; today `nullius remote judge` against a served Nullius |
| Rename or delete a workspace | `nullius workspace rename`, `nullius workspace delete --yes` |
| Unlink a workspace's root, delete its folder | `workspace.forget`, `execution.delete`; today `POST /workspaces/<name>/roots/unlink` and `/roots/delete` |
| `/new-run` | `recipes.cli`; today `POST /new-run/runner`, or `nullius remote check` and `run` against a served Nullius |
| Delete a launch | `execution.delete`; today `POST /launch/<key>/delete` |
| `/launches`, add a launch to a workspace | today `POST /launch/<key>/add` |

## None needed

| Page | Why |
| --- | --- |
| Test a host, install a key | `ssh -o BatchMode=yes <host> true`, `ssh-copy-id` |
| A Harbor recipe: run, follow, continue, stop | the generated script |

<div class="grid cards" markdown>

- [Read jobs](read-jobs.md)

    The commands.

- [Exit codes and output](exit-codes.md)

    The contract.

</div>
