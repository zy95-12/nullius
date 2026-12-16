# Conform an agent or a Module

Run each port's conformance kit and record its score in [proofs.json](../standard.md#what-is-proven).

```bash title="Conform"
nullius standard conform <other>[@version] --model M [--provider P] [--port PORT]... \
    [--unsandboxed | --backend container] [--option NAME=VALUE]... [--attempts K] [--max-usd-per-unit USD] [--max-calls N] \
    [--fixture-image IMAGE] [--jobs DIR] [--stamp STAMP] [--from-run]
```

| Flag | Does |
| --- | --- |
| `<other>` | `KEY` (its default version) or `KEY@VERSION` |
| `--model`, `--provider` | The kits' model; `anthropic`, `custom`, `google`, `openai` or `openrouter` |
| `--port PORT` | Only this port's kit (repeatable) |
| `--unsandboxed`, `--backend` | As for a run: as you on this machine, or each check in a container |
| `--option NAME=VALUE` | An agent's or Module's option (repeatable); `way=cli` scores its CLI |
| `--attempts K` | Each check K times; a majority passes it. Default 1 |
| `--max-usd-per-unit USD`, `--max-calls N` | Each check's [spending cap](run.md#a-spending-cap) and [cap on model calls](run.md#a-cap-on-model-calls); a spending cap needs a price for every model called |
| `--fixture-image IMAGE` | The workspace kit's checks in this digest-pinned root image ([An agent](../standard.md#an-agent)) |
| `--jobs`, `--stamp` | Where kit jobs go (default `jobs_standard/`), and their time stamp |
| `--from-run` | Started by Nullius: `OPENAI_API_KEY` only, saved settings unread |

| Recorded | Detail |
| --- | --- |
| `proven` | Score, model, `kit_version`, skills shown; with `--attempts`, `"repeat": K`, each count (`"3/3"`), each skill's `"passed"`. A failed kit under `proven.failed` |
| Replaced | A kit's new score replaces its last one; a `fidelity` record stays |

Without `--port`, a kit refused for what its benchmark needs of this machine is passed over (`PORT: refused: why`); the others run and the command exits 1. When every kit is refused, nothing is written and it exits 2. A refusal of the command itself (the agent, its options, the key) and a refused port named with `--port` end it with 2 and nothing written.

!!! note "A new version has no scores"
    It runs at once; `conform KEY@VERSION` scores it.

<div class="grid cards" markdown>

- [The standard](../standard.md#the-ports-version-1)

    The ports, their kits, their skills.

- [Fidelity](fidelity.md)

    ACP against the agent's CLI.

</div>
