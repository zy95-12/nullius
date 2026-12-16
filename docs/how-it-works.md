# Architecture

The pieces of the application, its four execution paths, and what each leaves on disk.

## The pieces

![The pieces of the application](diagrams/pieces.svg)

`app/web/`, the Flask side, one Python module per area; `app/nullius/`, the backend, one package per purpose, no Flask; `app/templates/` and `app/static/`, the interface.

Bundled resources are read-only. User config, data and cache roots come from
`nullius.paths` ([locations](settings/README.md#storage)); the user catalogue
overrides bundled entries by whole folder.

## Path 1: open results that exist

![Path 1: open results that exist](diagrams/path-open.svg)

| Step | Detail |
| --- | --- |
| Recognised | Nullius and Harbor jobs |
| From a shell | `nullius serve <root>` |
| Refresh | *Refresh runs* re-parses |

## Path 2: build a recipe and run it here

![Path 2: build a recipe and run it here](diagrams/path-run-here.svg)

| Recipe | Runs |
| --- | --- |
| Nullius | [The standard](standard.md): agents or Modules that proved the benchmark's ports, several per run, or its default model-only, agent or pipeline procedure |
| Harbor | Harbor's task environments through the Harbor it pins ([Which Harbor](builder.md#which-harbor)) |

## Path 3: the same on an SSH host

![Path 3: the same on an SSH host](diagrams/path-run-host.svg)

`nop`, `oracle`, then the selected setups; a failed part pauses the run: Continue or Stop. Stop, restart, credentials and what cannot run from the page: [Run](builder.md#run).

For the standard, the host receives a deterministic snapshot of the running
backend and effective catalogue. Source edits and
user entries travel together; configuration, credentials and licence stores
are excluded.

## What a run leaves behind

![What a run leaves behind](diagrams/run-leaves.svg)

| File | Read for |
| --- | --- |
| `config.json` | Setup, model, dataset, job name |
| Job `result.json` | Totals, start and end |
| `events.jsonl` | The live board |
| Trial `result.json` | Outcome, reward, exception, phase timings |
| `agent/trajectory.json` | Conversation, tool calls, tokens |
| `agent/gateway.log`, `agent/direct.log` | Trace evidence, provider errors |
| Other `agent/*.json` | Trace documents |
| `verifier/` | Reward, test output |
| `lock.json` | Which Harbor ran |

## What the workspace keeps

These paths are below the user data directory, or `WORKSPACES_DIR` for the
workspace root. `nullius paths` shows the active location.

| Path | Holds |
| --- | --- |
| `workspaces/<name>/workspace.json` | Label and roots |
| `workspaces/<name>/state.json` | Opened time, closed |
| `workspaces/<name>/jobs/<hash>.json` | Parse cache |
| `workspaces/<name>/jobs/counts.json` | Runs and checks of a closed workspace whose jobs ended |

## Page by page

![Page by page](diagrams/pages.svg)

| Page | Shows |
| --- | --- |
| `/runs` | Runs by launch; `?view=all` the flat table |
| `/job/<id>` | Trials, or the live board while it runs; chosen tasks run again |
| `/trial/<job>/<name>` | Conversation, trace, artifacts, judgement |
| `/job/<id>/reconcile` | Outcome versus judged failure cause |
| `/job/<id>/feasibility` | Oracle and nop brackets, broken tasks |
| `/compare` | Runs, whole or matched by task |
| `/benchmarks`, `/agents`, `/modules`, `/kits` | Catalogue cards and entry pages |

<div class="grid cards" markdown>

- [CLI](cli/README.md)
- [Judgement](judgement.md)
- [Run builder](builder.md)

</div>
