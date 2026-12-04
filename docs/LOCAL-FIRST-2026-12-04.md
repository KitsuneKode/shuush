# Local-first cleanup (2026-12-04 → 05)

Shuush's dictation cleanup no longer depends on Groq. Groq's free tier is scheduled to drop to 100 requests a day (10 a minute) on 14 December 2026, and a day of dictation is several hundred takes.

Everything here was measured on synthetic text and on this machine: 16 CPU threads, 23 GB RAM, a 6 GB RTX 4050. No dictation, history, learning store or `secrets.env` was read, and no cloud provider was called. Cloud numbers are quoted from [models.md](models.md).

## What changed

| | Before (Groq-first) | After (local-first) |
|---|---|---|
| `PP_ORDER` default | `local groq` in the script, `groq local` in the example | `local` |
| Local model | `qwen3:4b-instruct-2507-q4_K_M` | **S1-mini** by **Superwhisper**, `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M`, CPU |
| Short clean takes | skipped by `already_clean` (12 words, a small list of plain words) | skipped as before; the list is wider (homophone pairs left out) and the limit is 14 words |
| Cloud | first | after local and only if listed; with `PP_CLOUD_FALLBACK=hard` (default) only for a long or hard take local did not answer |
| Local `keep_alive` | `30m` | voxtype's `idle_unload_secs` (120 s if unset; `PP_LOCAL_KEEP_ALIVE` overrides) |
| Warm-up | Groq's TLS connection at key-down | the local model at key-down when local is first; Groq's connection only when Groq is listed |
| `shuush doctor` | "secrets.env or Ollama" | `local_first`: warns when cloud comes first and says why; `llm_ready`: is the local model pulled (`ollama pull …` as the fix) |

## Candidates

106 synthetic cases: `accuracy-synthetic.jsonl` (64) and the new `cleanup-hard.jsonl` (42: self-corrections, backtracking, filler-heavy, numbers and money, lists spoken into agent and terminal fields that must stay one paragraph, email, code identifiers, long takes). Each case runs through the real `prepare_payload`, the gate's `constrain` and invariants, the `sane` check and `last_touch`. CPU only (`num_gpu 0`), on a separate Ollama, while the desktop ran at load 7–9. Times are model time.

| Candidate | Pass | WER | Terms | Fixed / broke vs rules | Rejected + restored | Cold | Warm p50 / p95 | RAM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rules only | 80 | 7.40% | 66.7% | — | — | 0 | 2 / 5 ms | 0 |
| **S1-mini Q4_K_M, shipped** | **89** | **5.90%** | **84.2%** | +12 / −3 | 5 + 7 | 1.1–1.8 s | **210–224 / 666–760 ms** | 711 MB |
| S1-mini, `lists` for default fields | 91 | 5.73% | 84.2% | +14 / −3 | 6 + 9 | 1.1–1.8 s | 188 / 535 ms | 711 MB |
| `qwen3:0.6b` | 89 | 6.96% | 84.2% | +9 / −0 | 4 + 21 | 2.9 s | 354 / 1,359 ms | 973 MB |
| `qwen3:1.7b` | 87 | 6.87% | 84.2% | +8 / −1 | 5 + 11 | 8.9 s | 873 / 3,498 ms | 1.8 GB |
| `gemma3:1b` | 83 | 6.96% | 77.2% | +6 / −3 | 2 + 12, 3 errors | 7.0 s | 484 / 3,746 ms | 842 MB |
| `gemma3:270m` | 81 | 7.22% | 71.9% | +1 / −0 | 5 + 19, 6 errors | 2.1 s | 159 / 895 ms | 311 MB |
| `qwen3:4b-instruct-2507`, 32-case slice | 28/32 | 10.22% | 90.5% | +8 / −0 | 2 + 3 | 18.7 s | 3,903 / 10,995 ms | 3.0 GB |
| S1-mini, same slice | 26/32 | 7.46% | 81.0% | +7 / −1 | 2 + 2 | 2.0 s | 274 / 737 ms | 711 MB |
| `qwen3.5:4b`, 16-case slice (first pass) | 15/16 | — | — | — | — | 31.5 s | 10,072 / 20,557 ms | 3.0 GB |

"Terms" is exact-case term recall. "Restored" counts answers the gate had to repair (dropped or changed words put back).

**End to end**, through the real `voxtype-postprocess.sh` with S1-mini on loopback (`tests/eval/disfluency_bench.py` in a network namespace):

| Set | Rules only | S1-mini | Qwen3 4B (GPU, [providers.md](providers.md)) | S1-mini model time p50 / p95 |
|---|---:|---:|---:|---:|
| `disfluencies.jsonl` | 146/152 | 139/152 | 138/152 | 177 / 254 ms |
| `disfluencies-heldout.jsonl` | 41/41 | 40/41 | 39/41 | 175 / 264 ms |

The rules were written against these two sets, so they win there. S1-mini's misses are commas the cases count strictly and one meant repetition ("Do not not test it." lost a "not").

**GPU.** CUDA is unusable today (`nvidia-smi`: driver/library version mismatch, until a reboot), and the owner's Ollama runs with `CUDA_VISIBLE_DEVICES=-1` anyway. The first pass of this job, while CUDA still worked, measured S1-mini at 46 / 145 ms in 625 MB VRAM and the 4B models at 195–417 ms in about 3 GB. Not re-measured.

**Pulled.** `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M`, Superwhisper's own build. Its weights are byte-identical to the earlier `s1-mini:shuush-trial` (sha256 `3b41ebe2…`), so the pull added a manifest and no disk. The first pass also pulled a third-party S1-mini Q8_0 (89/106, 5.99%, slower) and `speakoflow-mini` Q8_0 (78/106, 6.17%, broke 5 takes) and removed both; that was one pull more than the job allowed.

## Choice: S1-mini on the CPU

- **Quality.** Lowest WER of every candidate, 5.90% against 7.40% for rules alone and 6.87–6.96% for the Qwen3 and Gemma models that fit the CPU. On the slice where `qwen3:4b` ran it is also lower (7.46% vs 10.22%), with fewer passes (26 vs 28) because the 4B model reads the screen.
- **Speed.** About 200 ms warm on the CPU, half of Groq's 414 ms typical, a fifth of `qwen3:1.7b`, a twentieth of `qwen3:4b` on the CPU. The 1–2 s cold load runs at key-down while the user speaks.
- **GPU.** None used, so Parakeet keeps its 2.3 GB and the desktop and video keep the rest. CPU and GPU latency differ by about 150 ms, not enough to take the GPU.
- **Rest cost.** 711 MB while dictating, nothing after voxtype's idle window.
- **Licence.** Apache-2.0 plus one term: it must be called "S1-mini" by "Superwhisper". Studio, the provider list, the doctor and these docs do.

Its limits, and what covers them:

- It does not see the screen, clipboard, vocabulary or hints. Names and jargon that only the screen gives away stay as heard (names 5/8, jargon 4/8; `qwen3:1.7b` 6/8 and 5/8). Vocabulary entries still apply before the model. `PP_LOCAL_MODEL=qwen3:1.7b` switches back to a context-reading model; Shuush then talks to it through `/api/chat` with the full prompt.
- It is not a chat model. `Super+Ctrl+E` edits go to `PP_LOCAL_COMMAND_MODEL` (`qwen3:4b-instruct-2507-q4_K_M`). On the CPU that is about 4 s, plus a model swap, because the owner's Ollama keeps one model loaded (`OLLAMA_MAX_LOADED_MODELS=1`). With `PP_ORDER="local groq"`, an edit local cannot answer in time goes to Groq.
- Register and layout come from a control line. Shuush sends `semi-formal` everywhere (the chat style's own rules keep the lowercase start and drop the final period; `semi-casual` lowercased every sentence start), `email` context for the email style, and `lists` only for the docs style. Default fields are often an agent's prompt box, so they get prose: no bullet or blank line where Enter sends. This costs 2 of 106 cases.

## Routing

`shuush_speed.route_take` runs in `prepare_payload` and labels every take; the script reads `route_allow_cloud` and `route_reason`.

| Take | Goes to | Cloud fallback allowed |
|---|---|---|
| one or two words, numbers only, already clean (plain words, ≤14, punctuated) | rules | no |
| command edit, email or docs style, hints present | local | yes |
| backtracking, self-correction, list cues, more than 18 words (`PP_ROUTE_MAX_WORDS`), two or more fillers | local | yes |
| a filler, a stutter, anything else | local | no |

The widened plain-word list leaves out words that would pair with a homophone already on it (two, four, write, hear, past, hour, ten, live, walk, sit), so "I want two go" still reaches the model.

Rolling cleanup ([speed.md](speed.md)) uses the first provider, now S1-mini; nothing in it changed.

## Against the Groq-first pipeline

| | Groq-first | Local-first |
|---|---|---|
| Model time, typical take | 414 ms p50, 1.1 s p90 (349 real takes) | 175–224 ms p50, 254–760 ms p95 (synthetic) |
| Takes a day | 100 from 2026-12-14 | no limit |
| Leaves the machine | every take not skipped | nothing, unless cloud is listed and local fails a hard take |
| Its local fallback | `qwen3:4b` on CPU, 3.9 s p50 | is the main path |
| Quality | not measured on these cases (no Groq calls); reads screen, clipboard and hints | 5.90% WER on 106 cases; blind to screen context |

The pill waits for the model, so a typical take is shorter than with Groq. Whether S1-mini's words are as good as Groq's on the owner's own dictation is not proven here: no Groq numbers exist on these synthetic cases, and the job did not allow spending its quota. Groq reads the screen, so on screen-only names it is likely better.

## Found, not fixed

- ~~The rules turn "we should use redis for the queue sorry I meant nats for the queue" into "we should use Redis for the queue" before any model sees it (case `sc-02`; rules alone fail it too). The correction is lost.~~ Fixed on `feat/self-correct` (2026-12-05): "sorry, I meant" is one cue, words said again at the end anchor the change, an ambiguous correction is left for S1-mini, and the gate checks the answer against the readings of the correction. `selfcorrect-cues.jsonl` (40 cases): rules 28 → 40; S1-mini end to end, with `cleanup-hard` `sc-*`, 32 → 45 of 46.
- S1-mini dropped "um and uh" together with the words around them in one long take (`long-04`: "the formatter stripped the and s"). The gate accepted it.

## Install (coordinator, while voxtype is idle)

1. Merge `feat/local-first-cleanup` into shuush's `main`.
2. The model is already on this machine (`ollama list` shows `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M`). Elsewhere: `ollama pull hf.co/superwhisper/s1-mini-GGUF:Q4_K_M`.
3. In `~/.config/voxtype/postprocess.env`, set or replace:
   ```sh
   PP_ORDER="local"            # "local groq" to keep Groq for hard takes local misses
   PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
   PP_LOCAL_NUM_GPU=0
   ```
4. Run `./install.sh`, then `shuush doctor`: `local_first` and `llm_ready` should both be ok.
5. `s1-mini:shuush-trial` can stay or go (`ollama rm s1-mini:shuush-trial`); it shares its weights with the new tag.

Rollback: `PP_ORDER="groq local"` and `PP_LOCAL_MODEL="qwen3:4b-instruct-2507-q4_K_M"` in `postprocess.env` restore the old behaviour without reinstalling.
