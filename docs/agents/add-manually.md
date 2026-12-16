# Add an agent manually

Copy the Goose integration as `my-agent`, point it at the relay, validate it, prove its ports.

With [a model provider](../settings/model-providers.md); the copy never
overwrites. Without Docker, `--unsandboxed` replaces `--backend container` and
runs the agent as you.

The Python snippet below uses the interpreter from a `uv tool install`. For a
Python-environment install, use that environment's Python; from source use
`PYTHONPATH=app python3`. Only the user catalogue is written.

## Create the definition

```bash title="Create my-agent, proofs cleared"
"$(uv tool dir)/nullius/bin/python" - <<'PYCODE'
import json
import shutil
from pathlib import Path
from nullius import paths, settings
from nullius.standard.contract import definitions, proofs

settings.load(paths.settings_file())
source = Path(definitions.entry_dir("agent", "goose"))
target = Path(paths.catalogue_dir()) / "agents" / "my-agent"
shutil.copytree(source, target)
path = target / "agent.json"
definition = proofs.strip(json.loads(path.read_text()))
definition.update(key="my-agent", label="My Goose")
path.write_text(json.dumps(definition, indent=2) + "\n")
(target / "proofs.json").unlink(missing_ok=True)
print(path)
PYCODE
nullius_catalogue=$(nullius paths --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["catalogue"])')
```

## Inspect the launch configuration

An agent definition may include `company`, a nonempty text label for its maker.
Omit it when unknown; the catalogue does not infer a company from the name.

```json title="agent.json · launch configuration excerpt"
{
  "install": {"npm": ["@aaif/goose-acp@1.53.0"]},
  "start": {
    "acp": ["{install}/node_modules/.bin/goose", "acp", "--with-builtin", "developer"]
  },
  "model": {
    "apis": ["chat"],
    "files": {"{home}/.config/goose/config.yaml": "config.yaml"}
  }
}
```

```yaml title="config.yaml · the relay as Goose's provider"
GOOSE_PROVIDER: openai
GOOSE_MODEL: "{model}"
OPENAI_HOST: "{base_url}"
OPENAI_BASE_PATH: chat/completions
```

| Slot | Filled with |
| --- | --- |
| `{install}` | The isolated installation |
| `{here}` | The definition's folder |
| `{home}` | The agent's home |
| `{base_url}` | The relay's endpoint |
| `{base}` | The same without `/v1`, for a client that adds its version (Anthropic's `/v1`, Google's `/v1beta`) |
| `{key}` | The relay's placeholder credential |
| `{model}` | The selected model |

Keep the whole copied definition, `model.env` and `options` included.

## Validate, prove, check the fit

1. Validate, which installs and calls nothing:

    ```bash title="Validate the definition · prints ok"
    nullius standard check \
      "$nullius_catalogue/agents/my-agent/agent.json"
    ```

2. Conformance, which installs the pinned agent and calls the model:

    ```bash title="Run conformance · Container backend"
    nullius standard conform my-agent \
      --provider openai --model gpt-5-mini --backend container --attempts 3
    ```

3. Which benchmarks it fits:

    ```bash title="Check compatibility"
    nullius standard fit humaneval
    ```

| Rule | |
| --- | --- |
| Scores | Kit scores go to [proofs.json](../standard.md#what-is-proven), never by hand; kit jobs to `jobs_standard/` |
| The builder | The same ports and scores as `fit` |

To
contribute it to the bundled catalogue, copy its whole folder into
`app/nullius/catalogue/agents/` in a source checkout, run the relevant suites,
and refresh `python3 app/tests/catalogue_docs.py --write`. An entry with a wheel
built here stays in the user catalogue.

!!! warning "Conformance makes paid model calls"
    Each check is a trial; `--attempts 3` runs each three times.

## Another agent

```bash title="A blank definition"
nullius standard new agent another-agent
```

1. Replace the capitalised placeholders: package, version, executable.
2. Set the variables or files **that agent** reads for its model endpoint, and its entry point.
3. A wheel built here goes in the definition's folder: `"install": {"wheels": [{"path": "dist/my_agent-0.1.0-py3-none-any.whl"}]}` ([install keys](../standard.md#the-drivers-environment)).

| Entry point | Field | Ports it can be given |
| --- | --- | --- |
| ACP, native or an adapter | `start.acp` | Every agent port |
| A CLI that takes a prompt | `start.command` with `{prompt}` | Task, workspace and search |
| Its MCP servers | `{mcp}` in the command: a JSON file, `{"mcpServers": {name: {command, args, env}}}` | Tools and a desktop too |
| A later prompt of the session | `start.resume` with `{prompt}` | A conversation too |
| Both | `start.acp` and `start.command` | Either; `--option way=cli` picks the CLI; by default ACP, or the CLI when only it fits. Each way scored apart |
| A way whose own code drops a port | `lacks`, per way, read in its source: `{"acp": ["agent.tools/v1"]}`; a version's own replaces it, `{}` for none | All but those, that way. Never set from a kit's score |

```json title="agent.json · a command entry point (mini-swe-agent)"
{
  "start": {
    "command": ["{install}/.venv/bin/python", "{here}/run.py", "{prompt}"]
  }
}
```

`app/nullius/catalogue/agents/mini-swe-agent/run.py` only starts and configures the upstream.

A benchmark's own reference agent, made for that benchmark rather than for any
task, names it in `only_for` (`"only_for": ["terminal-bench"]` for Terminus 2):
it is offered for those benchmarks alone.

A benchmark whose upstream ships its own agent scripts keeps them in its folder's
`agents.json` instead, each started by the benchmark's driver (`start.driver`):
see [A benchmark's own agents](../standard.md#a-benchmarks-own-agents).

## If it does not work

| Symptom | Check |
| --- | --- |
| No model calls appear | The trial's `agent/calls.jsonl`; the agent must honour the relay URL, not a vendor endpoint |
| Conformance fails | The kit's trial; setup or a kit can fail too |
| Greyed out in the builder | Its entry point against the benchmark's needs: `nullius standard fit BENCHMARK` |

<div class="grid cards" markdown>

- [Versions](../standard.md#versions)

- [Options](../standard.md#options)

- [Fidelity](../standard.md#fidelity)

</div>
