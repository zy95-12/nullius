# Introduction

Nullius runs AI evaluations on your machines and opens every score into the evidence behind it.

| Do | How |
| --- | --- |
| Run | A benchmark against agents, Modules or its own setup, on the Nullius standard or Harbor |
| Open | Nullius and Harbor jobs |
| Inspect | Trials, conversations, traces, verifier reports, judgements; no model key |
| Compare | Runs on their shared tasks |
| Bring in | A benchmark, agent or Module, by one prompt or by hand |

<div class="grid cards" markdown>

- [Quickstart](getting-started.md)
- [Core concepts](concepts.md)
- [Run builder](builder.md)
- [Read results](results.md)

</div>

## Sections

| Section | Holds |
| --- | --- |
| [Settings](settings/README.md) | Model and data providers, judges, custom keys, hosts |
| [Benchmarks](benchmarks/supported/README.md) | Every benchmark, and how to add one |
| [Agents](agents/supported/README.md) | Every agent, its kit scores, how to add one |
| [Modules](modules/supported/README.md) | Every Module, its port, how to add one |
| [The standard](standard.md) | Ports, kits, setups, controls and proofs |
| [CLI](cli/README.md) | Every command, by topic |
| [Release notes](releases/v0.4.0.md) | Highlights, changelog and installation notes by version |
| [Architecture](how-it-works.md) | Execution paths and files on disk |
| [Metric field guide](field-guide.md) | Every metric and outcome |

## This folder

| Path | Holds |
| --- | --- |
| `settings/`, `cli/`, `benchmarks/`, `agents/`, `modules/` | The sections above |
| `ports/` | A port's tools and rules, a page each, linked from the standard's table of ports |
| `releases/` | Reviewed notes for each release |
| `examples/new-benchmark/` | A worked Harbor entry to copy |
| `assets/` | The screenshots these pages use |
| `diagrams/` | The figures these pages use |
