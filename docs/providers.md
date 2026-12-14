# Cleanup providers

Cleanup sends each dictation, with the window title and the terms it picked
from the screen and the clipboard, to one model. Dictation is private, so a
provider here must not train on it. Saved history, outcome logs and
`corrections.tsv` stay on this computer; a take's hints (only the learned
mishearings that occur in that take) and the vocabulary go with the request.

Checked on 2026-12-05. Free tiers change every few months: check the
provider's own page before relying on a number here.

## Local-first default (recommended)

```sh
PP_ORDER="local"
PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"   # S1-mini by Superwhisper (Q4_K_M, CPU)
PP_LOCAL_NUM_GPU=0
```

| # | Provider and model | Free limit | Keeps or trains on your words | Measured here |
|---|---|---|---|---|
| 0 | **Rules** (`shuush_format`, the gate, widened `already_clean`) | none | Never leaves the computer | 2 ms; short clean takes skip the model |
| 1 | **This computer**, `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M` (**S1-mini** by **Superwhisper**, Ollama, CPU) | none | Never leaves the computer | 175–224 ms p50, 254–760 ms p95 model time on CPU; 711 MB RAM, 0 VRAM; 5.90% WER on the 106-case bench (rules 7.40%) |
| opt | **Groq** free, `qwen/qwen3.8-27b` (fallback only) | **About 100 requests a day, 10 a minute, since 2026-12-14**; 200k tokens a day. `shuush doctor` shows what is left today from Groq's own rate-limit headers | Keeps nothing by default (Zero Data Retention optional) | 414 ms typical, 1.1 s slow (349 takes to 2026-11-30); only for a long prompt to an agent the local model did not answer, and only when listed in `PP_ORDER` |

Shuush routes every take to the cheapest path that is good enough (`shuush route` prints it for your settings; owner decision 2026-12-15):
- **Rules only** for takes of up to `PP_RULES_MAX_WORDS` (8) words the rules finish, trivial 1–2 word takes, numbers-only takes, already clean sentences and shell commands. No model call.
- **Local model** (`hf.co/superwhisper/s1-mini-GGUF:Q4_K_M` on CPU, `num_gpu = 0`) for everything else: self-corrections the rules could not settle, backtracking, lists, filler-heavy and longer takes, `email`/`docs` styles, sound-alike hints. Edit commands (`MODE=command`) use `PP_LOCAL_COMMAND_MODEL` when it is set, because S1-mini is a transcript normalizer rather than a chat model; there is no default.
- **Cloud fallback** (e.g. `PP_ORDER="local groq"`): only for a prompt of `PP_CLOUD_MIN_WORDS` (40) words or more to an agent's composer (T3 Code, Claude Code, Codex) that the local model did not answer, and for edits with no local edit model. It runs inside the take's own deadline (`PP_CLOUD_RESERVE_MS`), so it never makes a take wait longer. `PP_OFFLINE=1` turns it off everywhere.

Ollama's `keep_alive` is matched to voxtype's `idle_unload_secs` in `config.toml` (fallback `120s`; override with `PP_LOCAL_KEEP_ALIVE`), so the local model unloads automatically and costs 0 MB RAM / 0 MB VRAM at rest. `voxtype-live-osd.sh` pre-warms it on CPU at key-down when `local` is first, hiding the 1–2 s cold load while you speak.

When cloud is placed first (opt-in legacy chains such as `PP_ORDER="groq local"`), Groq keeps its 2.5-second deadline (+10 ms per word past 40, max 6 s; `PP_GROQ_TIMEOUT_MS` overrides), and the local hedge (`PP_HEDGE_MS=900`) still races slow cloud calls. A key the provider refuses (401 or 403) is skipped until `secrets.env` changes; a key out of credit (402) is tried again after half an hour.

Sources: [Groq rate limits](https://console.groq.com/docs/rate-limits),
[Groq data](https://console.groq.com/docs/your-data),
[Local-first benchmark (2026-12-04)](LOCAL-FIRST-2026-12-04.md).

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

## Setting up local-first cleanup

1. **Local model** (once). Ollama on loopback, its models in the cache:

   ```sh
   df -h ~/.cache          # S1-mini Q4_K_M is ~484 MB; leave comfortable free space
   OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 \
     OLLAMA_MODELS="$HOME/.cache/kw/models/ollama" ollama serve
   # in another terminal:
   OLLAMA_HOST=127.0.0.1:11434 ollama pull hf.co/superwhisper/s1-mini-GGUF:Q4_K_M   # S1-mini by Superwhisper, 484 MB
   # Super+Ctrl+E edits need an instruction-following model (S1-mini is not a
   # chat model): pull one and name it in PP_LOCAL_COMMAND_MODEL, or let a cloud
   # provider in PP_ORDER take edits.
   ```

   A user service with the same environment keeps it running after login.
   `voxtype-live-osd.sh` pre-warms the CPU model at key-down and Ollama
   unloads it after voxtype's `idle_unload_secs` window.
2. Set `PP_ORDER="local"` and `PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"` in `~/.config/voxtype/postprocess.env` (both are now the defaults).
3. *(Optional)* Add a cloud key in `secrets.env` and set `PP_ORDER="local groq openrouter"` only if you want fallback for long/hard takes when Ollama is stopped.

Cloudflare Workers AI was dropped on 2026-12-03: its key was refused and
any `cloudflare` left in `PP_ORDER` is ignored (`CLOUDFLARE_API_TOKEN` is
never read).

## Adding a key

Keys go in `~/.config/voxtype/secrets.env`, one per line, readable by you
only. Shuush Studio → Providers → **Add key** writes it for you; by hand:

```sh
f=~/.config/voxtype/secrets.env
touch "$f" && chmod 600 "$f"
read -rs -p 'Key: ' k && printf 'GROQ_API_KEY2="%s"\n' "$k" >> "$f"; unset k
```

`read -s` keeps the key off the screen and out of your shell history. Never
put a key on a command line (`echo KEY=… >>` is saved in history and seen by
other programs while it runs).

| Provider | Name in `secrets.env` | Where to get it |
|---|---|---|
| Groq | `GROQ_API_KEY` | [console.groq.com/keys](https://console.groq.com/keys) |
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
python3 tests/eval/provider_bench.py mistral --n 10 --save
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
fixed prefix as cleanup. The default enables priming for S1-mini.
Use `PP_LOCAL_PREWARM=1` to enable it for a different local model, or `0`
to disable it.

`pp.log` records attempts by provider and route, including numeric transport
timings and a gate verdict. The context line counts field and draft
availability and whether the selected cleanup included any captured context.
