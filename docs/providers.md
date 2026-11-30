# Cleanup providers

Cleanup sends each dictation, with the window title and the terms it picked
from the screen and the clipboard, to one model. Dictation is private, so a
provider here must not train on it, and the one that cleans most takes should
be the model the prompt was tuned on: **Qwen3.8 27B** (`qwen/qwen3.8-27b`).

Checked on 2026-11-30. Free tiers change every few months: check the
provider's own page before relying on a number here.

## What to use

| # | Provider and model | Cost | Limits | Keeps or trains on your words | Measured |
|---|---|---|---|---|---|
| 1 | **OpenRouter**, `qwen/qwen3.8-27b`, private routing | about $0.04–0.45 in / $1.25–3.20 out per million tokens, by the provider it picks | none to speak of once you have credit; $10 of credit ever bought also lifts free models to 1,000 requests a day | No: shuush asks only for providers that keep no data | same model as Groq; one call answered from CoreWeave |
| 2 | **Groq**, `qwen/qwen3.8-27b`, Developer plan (pay as you go) | $0.80 in / $4.00 out | far above the free 200k tokens a day | Keeps nothing by default; Zero Data Retention can be turned on | 414 ms typical, 1.1 s slow (349 takes) |
| 3 | **Cerebras**, `qwen-3.8-27b`, pay as you go | $0.99 in / $1.49 out; $5 trial credit with a card | 300 requests a minute | Keeps nothing | not measured (no key) |
| 4 | **Mistral**, `mistral-small-latest`, free plan | free | about 1 request a second | Trains on the free plan **unless you turn it off** | not measured (no key) |
| 5 | **Groq** free, two accounts | free | 200k tokens and 1,000 requests a day each | Keeps nothing by default | as above, until the day's quota is gone |

At about 3,000 tokens a take and 20 takes a day, a paid Qwen3.8 27B costs well
under $1 a month on OpenRouter and about $2 on Groq or Cerebras. Eval runs
against the same key cost far more than dictation: keep them on a key of
their own.

Not recommended:

- **OpenRouter's free models** (`google/gemma-4-31b-it:free` and `…26b…:free`)
  are served from Google AI Studio's shared free pool. On 2026-11-30 all 23
  calls answered 429 ("temporarily rate-limited upstream"): as a backup it did
  not work.
- **OpenCode's free models** answer only inside the OpenCode app (its docs:
  "Free-tier chat models require OpenCode"); its paid models need credits.
- **Gemini's free tier**: Google may use the requests to improve its products
  and people may read them, and its terms ask you not to send personal
  information.
- **NVIDIA NIM**: for evaluation only. **GitHub Models**: retired on
  2026-07-30. **SambaNova** free: 20 requests a day. **Chutes**: no free tier
  since 2026-03. **Cerebras** free: ended; trial credit only.

Projects that pool many free tiers behind one endpoint (FreeLLMAPI and its
forks, "billions of tokens a month") add up free quotas that are each small,
shared and often busy, and send your words to whichever provider has room,
including ones that train on them. Their own terms review marks Gemini and
NVIDIA "caution" and Cohere "avoid". Not a fit for private dictation.

## Adding a key

Keys go in `~/.config/voxtype/secrets.env`, one per line, readable by you
only. Shuush Studio → Providers → **Add key** writes it for you; by hand:

```sh
f=~/.config/voxtype/secrets.env
touch "$f" && chmod 600 "$f"
read -rs -p 'Key: ' k && printf 'OPENROUTER_API_KEY="%s"\n' "$k" >> "$f"; unset k
```

`read -s` keeps the key off the screen and out of your shell history. Never
put a key on a command line (`echo KEY=… >>` is saved in history and seen by
other programs while it runs).

| Provider | Name in `secrets.env` | Where to get it | Then |
|---|---|---|---|
| OpenRouter | `OPENROUTER_API_KEY` | [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys); credit at [openrouter.ai/settings/credits](https://openrouter.ai/settings/credits) | In [privacy settings](https://openrouter.ai/settings/privacy) turn off providers that may train, for paid and free models. Set `PP_OPENROUTER_MODELS="qwen/qwen3.8-27b"`. |
| Groq | `GROQ_API_KEY` (`GROQ_API_KEY2` for a second account) | [console.groq.com/keys](https://console.groq.com/keys); the Developer plan under Settings → Billing | Optionally turn on Zero Data Retention under Settings → Data Controls. |
| Cerebras | `CEREBRAS_API_KEY` | [cloud.cerebras.ai](https://cloud.cerebras.ai/) | Add `cerebras` to `PP_ORDER`. |
| Mistral | `MISTRAL_API_KEY` | [console.mistral.ai/api-keys](https://console.mistral.ai/api-keys) | First turn off training: Admin → Privacy. Then add `mistral` to `PP_ORDER`. |
| OpenCode | `OPENCODE_API_KEY` | [opencode.ai/auth](https://opencode.ai/auth), with credits | Add `opencode` to `PP_ORDER`. |

Order them in `PP_ORDER` in `~/.config/voxtype/postprocess.env`, the best
first, for example `PP_ORDER="openrouter groq groq2 cerebras"`.

## When a quota runs out

Each answer tells shuush how much is left: the rate-limit headers, and a
429's reason (a minute's limit, the day's quota, a busy shared pool). A
provider whose keys are all out is skipped until its reset, without a request.

- When a backup model cleans a take because the first provider is out, a
  notification says so once, "Cleanup is using the backup model until 12:30",
  and the pill's ending reads "Typed · backup cleanup".
- When every provider is out, "Cleanup is off until 12:30: words are typed as
  heard", and the pill reads "Typed as heard · cleanup is off".
- When the first provider is back, one more notification says so.

Shuush Studio → Providers shows each provider's state, what is left today,
when it resets, how fast it has been and how it scored on the test set.

## Measuring a provider

```sh
python3 tests/eval/provider_bench.py openrouter --model qwen/qwen3.8-27b --save
```

It runs 40 synthetic cases (the clipboard set, where the model matters most,
and six self-corrections) through the real cleanup with only that provider,
logs each call in `tests/eval/results/calls.log`, and prints accuracy,
answers kept, rejections and latency. Without a model, 8 of the 40 pass.
`--save` gives Studio and `PP_POOL=measured` the result. It never runs Groq
unless `BENCH_ALLOW_GROQ=1`: its daily quota is the one dictation uses.
