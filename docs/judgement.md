# Judgement

A judge model answers fixed questions about a trial, beside the evidence and never in its place. Model-only answers, agents and pipelines use the existing v2 questions and measured noise floors. Recorded setup metadata accompanies the evidence when available; the transcript role `agent` alone does not establish an agent loop.

Two judgements per trial, a tab each, records in `judgements/` and `judgements-llm/`.

| Judgement | Answers |
| --- | --- |
| [Decision](settings/decision.md) | A decision model's answers: a yes/no's probability, a choice's distribution, a score, each with the model's confidence when it gives one; one call per state |
| [LLM judge](settings/llm-judge.md) | What a chat model states, one JSON object per state, no confidence |

The job, compare, feasibility and task-instruction pages ask the Decision model. A record names the provider and the model that answered, and the questions the model refused.

!!! note "A judge never changes an outcome, a count or a verdict"

## Inspect one failed trial

1. Open a failed trial; read its verifier output and conversation first.
2. Request a judgement in the judge's tab; compare it with the recorded error.

!!! warning "Every request is a model call"
    Start with one trial, not a whole job.

Follow the evidence: a recorded rate limit is a provider's failure whatever the judge says.

## From a trial to an answer

![From a trial to an answer](diagrams/judge-flow.svg)

## Kinds of answer

| Kind | Returns | Shown as |
| --- | --- | --- |
| Choice | An option and a confidence | The option, a confidence bar |
| Score | A level and a confidence | The level, a confidence bar |
| Yes/no | A probability | *Raised* or not; *undecided* inside its noise floor |

## Which page asks what

| Page | Asks |
| --- | --- |
| `/trial`, Decision model judge and LLM judge tabs | `task_completed`, `failure_cause`, quality, behaviour flags, `failure_label`, `task_flag` |
| `/job` | *judge* buttons: trials that judge has not judged; *Task instructions*: `instruction_quality` |
| `/job/<id>/reconcile` | The classifier against the judge |
| `/compare` | *Better of two*: `task_satisfaction` per side |
| `/job/<id>/feasibility` | *Triage*: `control_failure_cause` |

## The questions

| Question | Kind | Asked on |
| --- | --- | --- |
| `task_completed` | Choice | Every judged trial |
| `failure_cause` | Choice, with `other` | Unresolved trials |
| `failure_label`, `task_flag` | Choice, with `other` / `cannot_tell` | Unresolved trials: the User judge's two questions, for comparison; only the person's answer sets a task aside |
| `transcript_quality`, `user_facing_answer` | Score | Every judged trial |
| `repeated_failed_action`, `cycled_without_progress`, `broke_stated_prohibition`, `ignored_stated_requirement`, `tampered_with_checks`, `stopped_before_finishing`, `claim_unsupported` | Yes/no | Every judged trial |
| `likely_outcome` | Choice | Trials the classifier left `unknown` |
| `rereading_reads_as`, `retrying_reads_as` | Choice | Trials with re-reads or retries |
| `instruction_quality` | Score | Once per task |
| `task_satisfaction` | Score | Matched pairs on compare |
| `control_failure_cause` | Choice | A misbehaving control |
| `hygiene` pair | Yes/no | Every call |

## Reconcile

![Reconcile](diagrams/reconcile.svg)

## Records and cost

| What | Detail |
| --- | --- |
| Where | `judgements/<job identity>/<trial>.json` below the user data directory, never in the job tree; task-instruction scores in `judgements-tasks/<dataset>/`. One record per trial and per try of a retried trial (a try that recorded no start is not judged), in every workspace that holds the job; a renamed Harbor or imported job folder is a new job |
| Before | Records under `workspaces/<name>/judgements/` are still shown; of two for one trial, the newer. *Move judgements* (first page, or Settings › Judges) copies them into the user data directory; the old files stay. A workspace is left for later while a root, a folder or a file cannot be read, or a record belongs to no job found, to two jobs, to one still starting or to one whose files cannot be read; such a record is still shown, never copied, even by a save. It also copies records an earlier version kept for a job opened from a root ending in `/`, `.` or `..`, when exactly one job of the readable registered workspaces derives them (register the folder holding a job to bring it in); one several jobs derive is listed with them, never copied; one this version saved is never copied |
| Deleted | With the launch they judge (*Delete launch* in Runs, [Run](builder.md#run)), unless a copy of the job is found, or a root or workspace cannot be read: the result then says which. Still lost when another run's folder cannot be searched. Refused while a workspace holding it lists roots that are not all paths: repair its `workspace.json`. Deleting a workspace keeps them, its old records and its imports' failure analyses in `judgements-of-deleted-workspaces/`; one with old records or failure analyses is refused while one of its roots, or a folder of its imports, cannot be read |
| Version | `judgement.questions.v2`; v1 records marked *earlier* |
| Cost | A batch button names its calls; each is checked against the token budget |
| Noise floors | Each yes/no's run-to-run spread |

<div class="grid cards" markdown>

- [Decision provider](settings/decision.md)
- [LLM judge provider](settings/llm-judge.md)
- [Read results](results.md)

</div>
