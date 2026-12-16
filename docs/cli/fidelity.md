# Fidelity

Drive an agent over ACP and through its CLI: does its model get the same requests?

```bash title="Fidelity"
nullius standard fidelity <agent>[@version] --model M --unsandboxed [--passes N] \
    [--provider P] [--backend container] [--option NAME=VALUE]... [--jobs DIR] [--from-run]
```

| Item | Detail |
| --- | --- |
| The CLI | `start.command`, else `fidelity.command`, with `{prompt}` |
| `--passes` | Runs of each way (default 2: the second shows the noise) |
| Not recorded | `instructions`, tools, `input` as digests; `client_metadata`, `prompt_cache_key` out |
| Verdict | `same` or `differs` (non-zero), in the version's `proven.fidelity` in [proofs.json](../standard.md#what-is-proven); `conform` keeps it |

<div class="grid cards" markdown>

- [The standard](../standard.md#fidelity)

    What is compared.

- [Conform an agent or a Module](conform.md)

    The ports' proof.

</div>
