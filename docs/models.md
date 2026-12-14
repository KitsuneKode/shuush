# Choosing a cleanup model

Cleanup is one short request per dictation. What matters is that the speaker's words survive, that the pill does not wait, and that the model leaves the 6 GB GPU to Parakeet.

Shuush is **local-first** (since 2026-12-05, [LOCAL-FIRST-2026-12-04.md](LOCAL-FIRST-2026-12-04.md)):

1. **Rules only** when a take has at most 8 words the rules finish (`PP_RULES_MAX_WORDS`), is numbers only, one or two words, already clean, or a shell command (`shuush_format`, the gate, `shuush_speed.route_take`). No model call.
2. **The local model** for everything else: self-corrections, backtracking, lists, fillers, long takes, email and docs. **"S1-mini" by "Superwhisper"** (`hf.co/superwhisper/s1-mini-GGUF:Q4_K_M`) on the CPU through Ollama.
3. **Cloud** only when it is listed in `PP_ORDER`, local did not answer, and the take is a prompt of 40+ words to an agent's composer (`PP_CLOUD_MIN_WORDS`, `PP_CLOUD_FALLBACK=route`), inside the take's own deadline. Never by default, never with `PP_OFFLINE=1`.

## Recommendation

| Role | Model | Runs on | Model time p50 / p95 | RAM / VRAM | Why |
|---|---|---|---|---|---|
| default | **S1-mini** by **Superwhisper**, `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M` | CPU (`PP_LOCAL_NUM_GPU=0`) | 175–224 / 254–760 ms warm; 1.0–1.8 s cold | 711 MB / 0 | Best WER of every local candidate (5.90% vs rules 7.40%), the fastest on CPU, no VRAM. Built for this one job: fillers, false starts, self-corrections, numbers, email layout. |
| `Super+Ctrl+E` edits | none by default (`PP_LOCAL_COMMAND_MODEL`) | — | — | — | S1-mini does not follow instructions. Name an instruction-following Ollama model, or edits go to a cloud provider in `PP_ORDER`. The Qwen3 4B measured on 2026-12-05 (3.9 / 11 s on the CPU, 3.0 GB) is no longer installed here. |
| fallback | **Groq** `qwen/qwen3.8-27b` (free key) | cloud | 414 ms / 1.1 s (p90) | 0 / 0 | **About 100 requests a day, 10 a minute, since 14 December 2026.** Only for a prompt of 40+ words to an agent that the local model did not answer. |
| fallback | **OpenRouter** free models | cloud | — | 0 / 0 | 50 requests a day from a shared, often rate-limited pool. |

```sh
# ~/.config/voxtype/postprocess.env
PP_ORDER="local"                    # or "local groq" for a cloud fallback on hard takes
PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
PP_LOCAL_NUM_GPU=0
```

S1-mini's licence is Apache-2.0 with one added term: anything that uses it must call it "S1-mini" by "Superwhisper". It is a fine-tune of Qwen3-0.6B, English only, and it is driven by a fixed system prompt and a control line (`[Styling: semi-formal] [Structure: prose|lists] [Context: general|email]`), sent raw to `/api/generate`. Shuush uses `lists` only for the docs style and `email` only for the email style; everything else, chat and agent prompts included, is prose, so no bullet or blank line reaches a field where Enter sends.

What S1-mini does not do: it never sees the screen, the clipboard, the vocabulary or a take's hints. A name or term that only the screen gives away ("give shore ah the badge" with "Shora" on screen, "post gress" with "PostgreSQL") stays as heard: names 5/8 and jargon 4/8 on the bench, where the context-reading `qwen3:1.7b` got 6/8 and 5/8 at four times the time. Add such names to the vocabulary (Parakeet's boost and the gate's replacements apply before the model).

## Measured local candidates (2026-12-05, CPU)

106 synthetic cases (`accuracy-synthetic.jsonl` 64 + `cleanup-hard.jsonl` 42) through the real `prepare_payload`, gate and `last_touch`, on a separate Ollama (`OLLAMA_NO_CLOUD=1`, `CUDA_VISIBLE_DEVICES=-1`), while the desktop ran at load 7–9. Model time only; cold is the first call after unload.

| Candidate | Pass | WER | Terms (exact) | Fixed / broke vs rules | Gate rejected + restored | Cold | Warm p50 / p95 | RAM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rules only | 80 | 7.40% | 66.7% | — | — | 0 | 2 / 5 ms | 0 |
| **S1-mini Q4_K_M** (shipped mapping) | **89** | **5.90%** | **84.2%** | +12 / −3 | 5 + 7 | 1.1–1.8 s | **210–224 / 666–760 ms** | 711 MB |
| S1-mini Q4_K_M, `lists` for default | 91 | 5.73% | 84.2% | +14 / −3 | 6 + 9 | 1.1–1.8 s | 188 / 535 ms | 711 MB |
| `qwen3:0.6b` | 89 | 6.96% | 84.2% | +9 / −0 | 4 + 21 | 2.9 s | 354 / 1,359 ms | 973 MB |
| `qwen3:1.7b` | 87 | 6.87% | 84.2% | +8 / −1 | 5 + 11 | 8.9 s | 873 / 3,498 ms | 1.8 GB |
| `gemma3:1b` | 83 | 6.96% | 77.2% | +6 / −3 | 2 + 12, 3 errors | 7.0 s | 484 / 3,746 ms | 842 MB |
| `gemma3:270m` | 81 | 7.22% | 71.9% | +1 / −0 | 5 + 19, 6 errors | 2.1 s | 159 / 895 ms | 311 MB |
| `qwen3:4b-instruct-2507` (32-case slice) | 28/32 | 10.22% | 90.5% | +8 / −0 | 2 + 3 | 18.7 s | 3,903 / 10,995 ms | 3.0 GB |
| S1-mini on the same slice | 26/32 | 7.46% | 81.0% | +7 / −1 | 2 + 2 | 2.0 s | 274 / 737 ms | 711 MB |
| `qwen3:1.7b` on the same slice | 23/32 | 11.05% | 76.2% | +4 / −1 | 2 + 6 | 12.2 s | 1,213 / 4,188 ms | 1.8 GB |
| `qwen3.5:4b` (earlier run, 16-case slice) | 15/16 | — | — | — | — | 31.5 s | 10,072 / 20,557 ms | 3.0 GB |

Through the real `voxtype-postprocess.sh` (`tests/eval/disfluency_bench.py`, loopback only): `disfluencies.jsonl` 139/152 with S1-mini (rules alone 146, Qwen3 4B on the GPU 138), held out 40/41 (rules 41, Qwen3 4B 39); model time 175–177 ms p50, 254–264 ms p95. The rules were written against these sets; S1-mini's misses there are commas the cases count strictly ("Buy milk, buy eggs.") and one meant repetition ("Do not not test it." lost a "not").

GPU (earlier run on 2026-12-04, while CUDA still worked; not reproducible today because the NVIDIA driver and library versions differ until a reboot, and the owner's Ollama is CPU-only): S1-mini 46 / 145 ms in 625 MB VRAM, `qwen3:4b` 195 / 616 ms in 3.0 GB, `qwen3.5:4b` 417 / 1,000 ms in 3.0 GB. A 4B model beside Parakeet (2.3 GB) and the desktop (1.2 GB) does not fit a 6 GB card; S1-mini would, but at 200 ms on the CPU there is no reason to take the GPU.

Also tried in that run and removed afterwards: S1-mini Q8_0 (a third-party conversion; 89/106, 5.99%, slower) and `speakoflow-mini` Q8_0 (78/106, 6.17%, broke 5 takes rules passed).

## Historical cloud measurements (quoted, not re-run)

Measured 2026-11-23 on 10 real dictations (`qwen/qwen3.8-27b` on Groq: 687 ms median; GPT-OSS 120B and 20B were slower at 0.9–1.0 s and broke sentences more often). In daily use from 2026-11-23 to 2026-11-24 (300 dictations), Groq answered 284 at 427 ms median and 869 ms at p90 (414 ms / 1.1 s across 349 takes by 2026-11-30). On 2026-11-24 no OpenRouter free model was usable (rate-limited upstream or 4–7 s empty replies).

Not usable from Shuush: **OpenCode Zen's free models** (they answer only inside the OpenCode app), and subscription quotas of coding tools (meant for those apps and tuned for agent work, not sub-second rewrites).

## Compare local models offline

```sh
# a separate Ollama, so the bench never unloads the one dictation uses
OLLAMA_HOST=127.0.0.1:17499 OLLAMA_NO_CLOUD=1 CUDA_VISIBLE_DEVICES=-1 ollama serve &
python3 tests/eval/local_bench.py --url http://127.0.0.1:17499 --out "$TMPDIR/local-bench.json" \
  --only "rules-only,hf.co/superwhisper/s1-mini-GGUF:Q4_K_M:cpu"
```

It runs the 106 synthetic cases through the real formatter and gate. It calls no cloud provider and reads no history.
