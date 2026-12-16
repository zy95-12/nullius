# Evaluate DigitalMate through its cloud client

Select `digitalmate@main-evaluation-v1` to use DigitalMate's installed
`dm_evaluation.acp` client. The catalogue pins DM revision `f450534b`, which includes the
evaluation client and session MCP support. The normal install
runs the product's runtime preparer. By default an ACP session starts an isolated Hive
trial. DM reports committed replies and terminal status. Nullius keeps the ACP
events and passes the last distinct message to the benchmark's scorer.

For a fixed GAIA comparison, configure the dataset and model provider in
Nullius first. Use the deployment's search provider (`keenable_public` or
`keenable`) and its corresponding network access.

```sh
nullius standard run gaia digitalmate@main-evaluation-v1 --backend container \
  --dataset gaia-validation --units questions.txt --model MODEL --provider PROVIDER \
  --option search_provider=keenable_public
```

Existing DigitalMate scripts may still pass `--regression`. It has no effect.
Kit scores are separate from compatibility checks. A comparison grants no
port proof. To test a different DM revision, call
`evaluation_prepare.py --dm-commit SHA --source CLONE --catalogue NEW_DIRECTORY`
with Nullius on the Python path, then run with `NULLIUS_CATALOGUE=NEW_DIRECTORY`.
The caller selects the revision and the units.

Finished model calls, including truncated responses recorded as 502, remain in
`agent/calls.jsonl`. If an agent request has no terminal row at trial shutdown,
`agent/pending-calls.jsonl` records its call ID, start time and elapsed seconds.
Its outcome is unknown. This diagnostic supplies no usage or score.

## Public boundary

The integration starts the installed product client, not a benchmark-specific
agent loop. `API_BASE`, `API_KEY` and `MODEL_NAME` point DM at the unit's Nullius
relay. The relay forwards to the selected real provider; a driver owns task
conversion and grading. Answers, reference evidence and judge credentials stay
outside the agent's prompt, workspace and MCP service state.

| Operation | Boundary and acceptance requirement |
| --- | --- |
| Conversation | ACP `session/new`, then `session/prompt`; score the last distinct committed reply, never diagnostics |
| Tools | ACP `session/new.mcpServers` requires the deployment’s explicit MCP policy and approved scripts |
| Workspace | ACP `cwd` and resource links use DM's public file transfer; bounded flat files only, never a mount of cloud-private state |
| Memory | `cap.memory/v1` needs a product-owned `add {session}` and `recall {question,date} -> {memory}`; conversation history proves neither operation |
| Terminal state | `end_turn` requires a completed cloud request; failure and timeout retain their delivered replies and remain distinct from completion |
| Cancel | ACP `session/cancel` requests product stop; process cleanup alone does not prove cloud cancellation |
| Trace | ACP replies and relay calls are observable; `traceCompleteness=false` cannot establish a complete internal tool trajectory |

Check the selected DM revision's `client/evaluation` implementation and session
receipt before relying on a row. These are integration boundaries, not port
proofs. Neither changing a catalogue declaration nor `--regression` enables a
missing product operation.

## Isolation and benchmark compatibility

By default an ACP session starts a fresh local Hive instance with its own home,
DB, journal and process group. Its receipt records `local_state_fresh` and
`external_memory_verified=false`. A new instance does not prove external memory
was reset. There is no public family snapshot/restore operation in this client.

| Driver | What must hold before acceptance |
| --- | --- |
| GAIA | Task and attachment only reach DM; use the official scorer, check terminal and relay evidence |
| PAST-Bench | Dynamic MCP tools reach DM; a new conversation preserves the same family's learned state; paired evaluation branches restore the same post-learning state |
| LongMemEval | Native DM ingestion and retrieval satisfy `cap.memory/v1`; each question has isolated state; only retrieved memory reaches the official reader |

PAST-Bench cannot use a fresh instance per evaluation episode as evidence of
learning persistence. Its workspace-only control does not disable product
memory. LongMemEval cannot use a Nullius memory Module or injected history as
evidence of native DM retrieval. Until their product boundaries exist and pass
real conformance, keep those combinations blocked, with no proof registration.

## Installation, migration and rollback

Use a separate Nullius checkout and profile for an evaluation candidate. Pin
Nullius's full commit and select DM's full commit through
`evaluation_prepare.py`; it creates a new catalogue, clears inherited proofs
and refuses to overwrite an existing directory. Its `--source` selects an
existing clone as the fetch source, not that clone's uncommitted edits.

The product's `dm_evaluation.prepare` owns runtime installation, including its
manifested Bee runtime patches. Nullius supplies the launcher and relay.
Search provider, time zone, limits and network policy are job configuration.
Keep product changes, framework changes and job configuration separately
identified; do not turn an unrecorded edit to an installed runner into a prerequisite.

Preserve the previous checkout, profile, catalogue and completed installation.
Roll back by selecting that complete set for the next run; do not replace files
under a running job. Explicit launcher arguments take priority over defaults:
both `--evidence PATH` and `--evidence=PATH` select the evidence directory;
both `--turn-seconds N` and `--turn-seconds=N` override
`DM_EVALUATION_TURN_SECONDS`. The normal product deadline applies when neither
the argument nor the environment supplies one.

For each run retain both source SHAs, dirty diff hashes, effective definition
digests, image digest, install receipts and runtime patch manifest hash; dataset
revision, split and selected-unit manifest; model, judge and limits; run ID,
attempt, results, pending calls and cleanup evidence. A source pin is not an
audit of the runner's installed files or offline caches. Record those separately
before smoke, and archive failure evidence as well as successful runs.
