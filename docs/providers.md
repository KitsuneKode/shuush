# Cleanup providers

Cleanup sends each dictation, with the window title and the terms it picked
from the screen and the clipboard, to one model. Dictation is private, so a
provider here must not train on it. Saved history, outcome logs and
`corrections.tsv` stay on this computer; a take's hints (only the learned
mishearings that occur in that take) and the vocabulary go with the request.

Checked on 2026-11-30. Free tiers change every few months: check the
provider's own page before relying on a number here.

## The free chain

```sh
PP_ORDER="groq cloudflare local"
```

| # | Provider and model | Free limit | Keeps or trains on your words | Measured here |
|---|---|---|---|---|
| 1 | **Groq** free, `qwen/qwen3.8-27b` | 1,000 requests and 200,000 tokens a day: about 60 takes at ~3,000 tokens each | Keeps nothing by default (logs up to 30 days only for abuse or reliability); Zero Data Retention can be turned on | 414 ms typical, 1.1 s slow (349 takes); the model the prompt was tuned on |
| 2 | **Cloudflare Workers AI** free, `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | 10,000 Neurons a day (resets 00:00 UTC): about 100 takes; `@cf/meta/llama-3.1-8b-instruct-fp8-fast` costs a fifth as much | Does not train on it, and keeps nothing after the answer | not measured (no key; a test would spend the quota) |
| 3 | **This computer**, `qwen3:4b-instruct-2507-q4_K_M` (Ollama) | none | Never leaves the computer | see below; always there, so a take is never typed raw only because a quota ran out |

Groq has a 1.25-second deadline for short dictation, rising to 2.5 seconds for
long takes. `PP_GROQ_TIMEOUT_MS` overrides it. The warm proxy and direct route
share this deadline. A reachable proxy that times out or runs out of quota
hands off to the next provider. A refused proxy connection can retry direct.
A key the provider refuses (401 or 403) is skipped until `secrets.env`
changes: the pool notes the file's modification time (it never reads the file
for this) and tries the key again once that time is different. A key out of
credit (402) is tried again after half an hour.

The local model is added after the cloud ones on its own
(`PP_LOCAL_FALLBACK=1`), and the cloud providers leave it
`PP_LOCAL_RESERVE_MS` (2.8 s) of the take's budget. When every model fails,
the gate's rules still remove restarts, false starts, fillers and spelled or
"no, …" corrections before the words are typed.

Sources: [Groq rate limits](https://console.groq.com/docs/rate-limits),
[Groq data](https://console.groq.com/docs/your-data),
[Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/),
[Workers AI data use](https://developers.cloudflare.com/workers-ai/platform/data-usage/).

### Measured offline

`tests/eval/disfluency_bench.py`, in a network namespace with only loopback
(no provider can be reached), on the same cases before (main e653790) and
after this change. `disfluencies.jsonl` is 152 cases in four profiles with
traps (meant repetition, quotes, code); `disfluencies-heldout.jsonl` is 41
phrasings the rules were not written against.

| Set | Rules only, before → after | Qwen3 4B, before → after | Qwen3 4B model time, p50 / p95 |
|---|---|---|---|
| 152 cases | 60 → 145 | 72 → 138 | 263 / 382 ms (RTX 4050) |
| 41 held out | 19 → 41 (37 on its first, blind run) | 24 → 39 | 292 / 685 ms (RTX 4050); 7.0 / 17.0 s on the CPU alone, 38 of 41 |

The model's misses are mostly punctuation the cases count strictly
("Buy milk, buy eggs." for "Buy milk buy eggs."), plus the context cases,
which need the real screen. On the CPU alone the 4B model is too slow for
the take's budget: give it the GPU, or raise `PP_BUDGET_MS`,
`PP_LOCAL_RESERVE_MS` and `PP_LOCAL_TIMEOUT` together.

## Not free, or not for this

- **Mistral**: its Free plan "doesn't include API access"; the API is pay as
  you go, and trains on requests unless Admin → Privacy is turned off.
  [Plans](https://docs.mistral.ai/deployment/ai-studio/tier),
  [training opt-out](https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training)
- **OpenCode's free models** answer only inside OpenCode: "Free-tier chat
  models require OpenCode"; other clients get HTTP 403 even with a key, and
  since 2026-11-25 the terms forbid making the service or a key available
  to a third party. Sending cleanup through `opencode serve` would be the
  same use from outside, so shuush does not. Unpaid accounts' content may
  be used to improve the service. Its paid models stay available with
  credits (`opencode`). [Zen](https://opencode.ai/docs/zen/),
  [harnesses](https://opencode.ai/docs/console/harnesses),
  [terms](https://opencode.ai/legal/terms-of-service)
- **GitHub Student Developer Pack**: Copilot Student is free for verified
  students, but it is an editor and chat benefit with automatic model
  choice and no API for another app. GitHub Models, the inference API, was
  retired on 2026-07-30. [Pack](https://education.github.com/pack),
  [Copilot plans](https://docs.github.com/en/copilot/get-started/plans),
  [retirement](https://github.blog/changelog/2026-07-30-github-models-is-now-retired/)
- **Azure for Students** (reached through the same student status): USD 100
  of credit for 12 months, no card, renewable each year while a student;
  Azure OpenAI is among the products it covers. It is credit that runs
  out, not a free tier: if you use it, deploy a small model, keep the
  spending limit on and watch the balance.
  [Offer](https://azure.microsoft.com/en-us/free/students/)
- **Gemini's free tier**: Google may use the requests to improve its
  products and people may read them.
- **OpenRouter's free models** are served from a shared pool: on 2026-11-30
  all 23 calls answered 429.
- **NVIDIA NIM**: evaluation only. **SambaNova** free: 20 requests a day.
  **Cerebras** free: ended; trial credit only.

Projects that pool many free tiers behind one endpoint send your words to
whichever provider has room, including ones that train on them. Not a fit
for private dictation.

## Setting up the free chain

1. **Local model** (once). Ollama on loopback, its models in the cache:

   ```sh
   df -h ~/.cache          # leave 15 GB free after the 2.5 GB download
   OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 \
     OLLAMA_MODELS="$HOME/.cache/kw/models/ollama" ollama serve
   # in another terminal:
   OLLAMA_HOST=127.0.0.1:11434 ollama pull qwen3:4b-instruct-2507-q4_K_M
   ```

   A user service with the same environment keeps it running after login.
   The idle primer warms the CPU model's shared cleanup prompt even when
   cloud comes first.
2. **Groq** free key as `GROQ_API_KEY` ([keys](https://console.groq.com/keys)).
   Optionally turn on Zero Data Retention under Settings → Data Controls.
3. **Cloudflare**: on Workers Free, create an API token with Workers AI
   Read and Edit for your account ([REST API setup](https://developers.cloudflare.com/workers-ai/get-started/rest-api/)).
   Save it as `CLOUDFLARE_API_TOKEN` and put the 32-character account id in
   `~/.config/voxtype/postprocess.env` as `PP_CLOUDFLARE_ACCOUNT_ID="…"`.
4. Set `PP_ORDER="groq cloudflare local"` in the same file.

## Adding a key

Keys go in `~/.config/voxtype/secrets.env`, one per line, readable by you
only. Shuush Studio → Providers → **Add key** writes it for you; by hand:

```sh
f=~/.config/voxtype/secrets.env
touch "$f" && chmod 600 "$f"
read -rs -p 'Key: ' k && printf 'CLOUDFLARE_API_TOKEN="%s"\n' "$k" >> "$f"; unset k
```

`read -s` keeps the key off the screen and out of your shell history. Never
put a key on a command line (`echo KEY=… >>` is saved in history and seen by
other programs while it runs).

| Provider | Name in `secrets.env` | Where to get it |
|---|---|---|
| Groq | `GROQ_API_KEY` | [console.groq.com/keys](https://console.groq.com/keys) |
| Cloudflare | `CLOUDFLARE_API_TOKEN` | [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens) |
| OpenRouter (paid) | `OPENROUTER_API_KEY` | [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys) |
| Cerebras (paid) | `CEREBRAS_API_KEY` | [cloud.cerebras.ai](https://cloud.cerebras.ai/) |
| Mistral (paid) | `MISTRAL_API_KEY` | [console.mistral.ai/api-keys](https://console.mistral.ai/api-keys) |
| OpenCode (credits) | `OPENCODE_API_KEY` | [opencode.ai/auth](https://opencode.ai/auth) |

## When a quota runs out

Each answer tells shuush how much is left: the rate-limit headers, and a
429's reason (a minute's limit, the day's quota, a busy shared pool). A
provider whose keys are all out is skipped until its reset, without a request.

- When a backup model cleans a take because the first provider is out, a
  notification says so once, "Cleanup is using the backup model until 12:30",
  and the pill's ending reads "Typed · backup cleanup".
- When no model answers, "Cleanup is off until 12:30", and the pill reads
  "Typed as heard · cleanup is off" (the gate's rules still ran).
- When the first provider is back, one more notification says so.

Shuush Studio shows, for every take, the raw and the clean text, which
provider and model cleaned it (or "Typed as heard" and why), the time it
took and each word it repaired. **Not cleaned** lists the takes no model
cleaned. Studio's re-clean runs on the local model only.

## Measuring

Without spending any quota:

```sh
unshare -rn python3 tests/eval/disfluency_bench.py                 # rules only
unshare -rn python3 tests/eval/disfluency_bench.py --cases tests/eval/disfluencies-heldout.jsonl
```

For the local model, start Ollama on `127.0.0.1:17434` inside the same
namespace (`unshare -rn sh -c 'ip link set lo up; …'`) and add
`--model qwen3:4b-instruct-2507-q4_K_M`. `--repo` runs another checkout.

A hosted provider:

```sh
python3 tests/eval/provider_bench.py cloudflare --n 10 --save
```

It logs each call in `tests/eval/results/calls.log`. It never runs Groq
unless `BENCH_ALLOW_GROQ=1`: its daily quota is the one dictation uses. Any
hosted run belongs on a key of its own, never the dictation key.


Set `PP_GROQ_MODEL="openai/gpt-oss-20b"` to select GPT-OSS 20B. Shuush
requests low reasoning effort for GPT-OSS and keeps Qwen 3.8 27B as the
default.

The local cleanup request sets Ollama's `num_gpu` to zero. The prompt
primer runs after a take has finished and cancels as soon as a new start
takes the recording lock. It uses a synthetic final message and the same
fixed prefix as cleanup. The default enables priming for `qwen3:1.7b`.
Use `PP_LOCAL_PREWARM=1` to enable it for a different local model, or `0`
to disable it.

`pp.log` records attempts by provider and route, including numeric transport
timings and a gate verdict. The context line counts field and draft
availability and whether the selected cleanup included any captured context.
