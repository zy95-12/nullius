# Core concepts

The objects Nullius works with: what you choose, what runs, and what each score means.

## Benchmark

The tasks and how each is scored; one folder in the catalogue, run on one or both runners.

| Term | Definition |
| --- | --- |
| Dataset | The tasks a benchmark offers; it may have several |
| Task, unit | One problem of a dataset; the standard says unit |
| Task limit | How many tasks a run takes; empty means every task |
| List of units | The tasks a standard run takes by their ids, from a file ([`--units FILE`](cli/run.md#a-list-of-units)) |
| Task set | A named, frozen list of a dataset's units that a run can take ([`--set NAME`](cli/task-sets.md)) |
| Verifier | The benchmark's own scoring: tests, an exact answer, a judge model |
| Suite | A fixed selection of tasks from several benchmarks, each at its pin, run as an ordinary run per member ([A suite](cli/run.md#a-suite)) |
| Setup | Who answers: `original` (the published pipeline and models), `model` (that pipeline, your model), or your agent or Module |
| Control | A run with no agent: `nop` does nothing, `oracle` applies the reference solution |

!!! note "Controls check the benchmark, not the agent"
    A passing `nop` or a failing `oracle` means the verifier cannot be trusted on that dataset ([Controls and proofs](standard.md#controls-and-proofs)).

## Agent, model, Module

| Term | Definition |
| --- | --- |
| Agent | The program that attempts a task; on the standard, driven over ACP or a command |
| Model | The model a setup calls, directly or through an agent or pipeline, chosen separately |
| Module | A component a benchmark calls through a port, such as a memory |
| Port | A versioned contract such as `agent.workspace/v1`; a benchmark needs ports, an agent or Module offers them |
| Kit score | A conformance kit's result on a port: passed, failed or not run |

A capital **Module**, or "catalogue module", is this catalogue kind; a lowercase "Python module" is a code file.

```bash title="Which agents fit a benchmark"
nullius standard fit humaneval
```

## Runner

| Runner | Runs | Pairs |
| --- | --- | --- |
| Nullius standard | Benchmarks, agents and Modules matched by [ports](standard.md#the-ports-version-1); a benchmark's own scripts as Original | Any agent or Module that fits |
| Harbor | Harbor task environments through the Harbor the recipe pins | Harbor's own agents |

Importing results needs no runner.

## Recipe, launch, run, trial, task

| Object | Holds | Where |
| --- | --- | --- |
| Recipe | Runner, benchmark, dataset, setups, models, limits, machines | The builder; saved in the user data directory or exported as JSON |
| Launch | The runs one press of **Run** starts | Runs, *By launch*; **Launches** |
| Run | One setup, or one check (`nop`, `oracle`), on the launch's tasks. Harbor calls it a job | Runs, one row |
| Trial | One task attempted by one run | A run's page |
| Task | One item of the dataset | A trial's page |

A count of runs leaves out the checks. The checks have a count of their own.

## Evidence

| Evidence | Shows |
| --- | --- |
| Outcome | The classifier's word: solved, failed, rate limited, timed out, broken task, and the rest (the [metric field guide](field-guide.md)) |
| Verifier report | What the benchmark accepted or rejected |
| Conversation | The setup's messages, tool calls and model calls |
| Trace | Call timing and failures, where recorded |
| Artifacts | Files the attempt produced |
| Judgement | A judge model's answers about the evidence, kept beside it |

!!! warning "Missing evidence is not a zero"
    A trial with no verdict has no rate. Nothing is inferred.

## Workspace

The roots holding your runs; the same roots reopen the same workspace. Judgements belong to the job, in every workspace that holds it.

## Concurrency and failures

Several web UIs and commands may use one profile (`NULLIUS_HOME`) at once, within the limits below.

- Each runs folder (`RUNS_DIR`) is followed by one web UI; a second on the same folder refuses to start. Stopping a run goes through the web UI that follows it.
- A job folder has one writer at a time: `standard run`, `standard rerun` or the run itself.
- Runs, workspaces and judgements change under one profile lock, held briefly by each web UI and `nullius migrate --apply`. Delete, Rerun and a workspace's create, rename or delete wait a second for it at most, then say to try again.
- Settings, Leaderboard weights, access tokens, proofs, task flags and task sets change under their own lock. Files are replaced whole, never half written.
- Delete is refused while what it covers is live: a run of this web UI going or copying its job back, or a rerun of one of its jobs holding that job's lock.
- A deleted run or workspace leaves its name in one move into `.deleting/` in its own folder (`RUNS_DIR`, `WORKSPACES_DIR`). A move that fails deletes nothing. Its judgements, then its files, go after; what a kill or a refusal leaves there is finished at the next start, and named in the log when it cannot be.
- A workspace's cache written for a workspace since renamed or deleted is dropped.

Supported:

- Nullius killed between any two writes.
- A write that fails: disk full, permission refused.
- Several requests at once in one web UI.

Not supported:

- A web UI older than this one on the same profile: it does not take the profile lock. Stop every web UI on a profile before upgrading.
- Permissions or ownership changed by someone else during an operation.
- A sticky or foreign-owned runs folder.
- Another program renaming, deleting or editing a workspace, run or judgement folder Nullius is writing to.
- Network filesystems' locks.

<div class="grid cards" markdown>

- [Run builder](builder.md)
- [Read results](results.md)
- [The standard](standard.md)

</div>
