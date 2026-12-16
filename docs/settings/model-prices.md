# Model prices

What a run's cost is estimated from, in USD per million tokens. Nullius ships no price: a new profile shows no estimate until
its list is filled once.

| Card | Does |
| --- | --- |
| Your prices | A model's price of your own: input, output and optionally cached input, cache writes and one-hour cache writes |

| Rule | |
| --- | --- |
| The list | LiteLLM's public `model_prices_and_context_window.json`, with its `_above_<N>k_tokens` rates |
| Fetched | Only when **Update** or `nullius prices update` asks; a run reads the saved list and never the network |
| Your prices | Win over the list. Kept in a file of their own that an update never opens. A row that cannot price is kept and named until it is set again |
| One run | `--price MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]` on [`nullius standard run`](../cli/run.md) prices that run only, over both |
| A call's cost | The provider's own figure when its reply carries one (OpenRouter's does); else the price of exactly that model name; else none, shown as – |
| Exact names | `gpt-4.1-nano` is not priced as `gpt-4.1` |
| Past a prompt size | A prompt over a row's size, cached tokens in, prices the whole call at its rates |
| Recorded | A job's `config.json` keeps the prices of the models it calls, each with its source (`list`, `own`, or `run` for `--price`) |
| Docker and hosts | A run on a host uses this machine's list |
| An estimate | List prices, not a bill: [Metrics](../field-guide.md) |
| A spending cap | Needs these prices: [Run a benchmark](../cli/run.md#a-spending-cap) |

## From a shell

```bash
nullius prices                       # the list's source and size, and your own prices
nullius prices list gpt-4o --json    # those models' prices
nullius prices update                # fetch the public list
nullius prices update --from FILE    # another list in the same format: a mirror, a saved copy
nullius prices set my-model 1.5 6 --cached 0.15
nullius prices remove my-model
```

Optional `--price` fields may be omitted or left empty. One-hour writes use
`cache_write_1h` when present, otherwise `cache_write`, then the input rate.
A reply without write-duration usage uses `cache_write`. `nullius prices set` also accepts `--cache-write`,
`--cache-write-1h` and `--above TOKENS=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H]`, which `--price` takes after a `/`.
A rate a size leaves out stays as below that size.
In Settings → Model prices, use **Add tier** to enter a prompt threshold and its rates.
**Edit** changes a saved custom price; **Remove tier** removes one of its thresholds when you save.
After upgrading, **Update** imports tiers into an already saved public list.

`NULLIUS_PRICES` names another price list file; your own prices sit beside it.
