# Definitions

Every definition, whether it is sound, which pairs fit, and a new one to fill in.

```bash title="Definitions"
nullius standard list
nullius standard check [path]
nullius standard fit <benchmark>
nullius standard pins <benchmark> [--tag TAG] [--limit N]
nullius standard new {benchmark,agent,module} <key> [--family {agent,module}] [--port PORT]
nullius standard new version <key> <version>
```

| Subcommand | Does |
| --- | --- |
| `list` | Every definition, its ports and each kit's score, which pairs fit |
| `check [path]` | The definitions, or one file, against the catalogue and the kits |
| `fit <benchmark>` | What can run it, kit scores per way, and why the rest cannot |
| `pins <benchmark>` | Compare `images.json`, or literal image pins in `driver.py`, with registry tags; report same, moved (both digests), gone, or not checked |
| `new benchmark KEY` | `standard.json` and `driver.py` under `benchmarks/<key>/` in the user catalogue; `--family module --port PORT` for a Module benchmark |
| `new agent KEY`, `new module KEY` | A definition to fill in, in its user catalogue folder |
| `new version KEY VERSION` | The default's block repinned, no kit scores yet; a file without `versions` becomes one, scores kept |

`nullius paths` locates the user catalogue. `new`, `prove`, `conform` and
`fidelity` write there; editing an existing bundled entry first copies its
whole folder. A user entry replaces the bundled entry of the same kind and
key, including its local resources.

`pins` reads registry manifest headers without downloading images or changing
pins. It compares each embedded tag, or `latest` when absent; `--tag` overrides
it and `--limit` checks only the first N pins. Exit codes: 0 all checked pins
match, 1 a tag moved or is gone, 2 a check could not complete (including auth
or rate limits). Anonymous registry authentication is supported; private
credentials are not loaded. Refreshing pins and reproving controls stays manual.

!!! note "A new version runs nothing"
    Until `conform KEY@VERSION` passes its kits.

<div class="grid cards" markdown>

- [The standard](../standard.md#import-by-hand)

    Importing by hand.

- [Conform an agent or a Module](conform.md)

    Prove its ports.

</div>
