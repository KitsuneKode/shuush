# Speed: from the key going up to text in the field

## Idle recognition memory

`shuush idle-memory status` reports the daemon's PSS plus proportional swap
when available, the configured timeout, and any take blocking reclamation.
Compare a warm reading after a few takes with another after leaving the
recorder idle past that timeout. A warm model is not an idle leak.

`shuush idle-memory tune --idle-secs 120 --dry-run` previews a shorter
window. Removing `--dry-run` writes supported settings with `voxtype config
set`, recording prior values for `shuush unwire` (which restores **all**
wired keys). It keeps shorter positive windows unless forced. The trade-off
is a cold first take after a break; measure that before keeping a change.
The local cleanup model follows the Parakeet window unless `PP_LOCAL_KEEP_ALIVE`
overrides it. A stock build without native idle unload is not switched to
per-take loading.

`shuush idle-memory reclaim --dry-run` checks eligibility without restarting
anything. Without `--dry-run` it can restart the user voxtype service; use it
only when intentionally troubleshooting a daemon still over budget after the
unload window. No restart timer is installed or enabled by default.

## Where the time goes

Measured on 375 recorded takes (`~/.local/state/voxtype/history.jsonl`: `pp_ms`, `llm_ms`), plus the fork's own constants where a stage is not recorded yet. `tests/bench_speed.py` replays the takes through this model.

| Stage | Short (<80 chars) | Medium (80–299) | Long (≥300) | Source |
|---|---|---|---|---|
| Release tail | 70 ms silent, else ≤400 ms | same | same | fork `release_tail.rs` (adaptive) |
| Final pass (Parakeet, CUDA) | ~45 ms | ~80 ms | ~170 ms | estimate, not recorded yet |
| Script overhead (p50 / p90) | 53 / 391 ms | 48 / 360 ms | 55 / 294 ms | `pp_ms - llm_ms` |
| **Model call (p50 / p90)** | **306 / 475 ms** | **370 / 654 ms** | **631 / 1105 ms** | `llm_ms` |
| Delivery | commit ~20 ms, typed ~8.5 ms/char | same | paste ~150 ms | fork, `paste_over_chars` |

The model call is the largest wait: about 290 ms before the first token (the floor is 220 ms), then ~0.46 ms per output character. Next come the script's p90 overhead and, in fields without an input method, typing at ~120 characters a second.

Neither delivery path puts the first cleaned sentence in the field early today:

- **The daemon** (default) streams a cleanup only for a take without a Shuush take id (`daemon.rs`: `self.take.is_none()`). Every Shuush take has one, so it is buffered and delivered once, after the focus check. A preedit field gets one commit; a long take gets one paste. Streaming there needs a fork change (stream an identified take, with the target check per piece).
- **Shuush's delivery** (`PP_DELIVERY=shuush`, off) streams only when a take has ≥60 words *and* ≤300 characters. Sixty words is about 330 characters, so this almost never happens.

## Every attempt is a span (2026-12-17)

Each take's `takes/<id>/timing.jsonl` now holds a span per stage and per
provider attempt, beside the seven marks. `shuush_timing.summarize` puts them
on one monotonic clock (the cleanup stamps the wall clock; the summary moves
it over) and writes them to `timing.json`; history rows carry the compact form
under `timing`:

- `attempts`: one per provider turn, failed ones too: `provider`, `attempt`
  (its number in the take), `ms`, `outcome` (`ok`, `restored`, `guard`,
  `timeout`, `error`, `cancelled`, `skipped`), `load_ms` (Ollama's
  `load_duration`, when the answer had one), `ttfb_ms` (`null` unless it
  streamed), `rc` (curl's), `chunks`/`cleaned` for a long take the chunk
  helper cleaned, `route: hedge` for both sides of a race. Each chunk request
  is its own `request` span inside the attempt.
- `llm_all_ms`: the time any attempt was running. `llm_ms` stays the
  answer that was typed, as before.
- `spec`: what speculation had at the stop: `stopped` (why it stopped, or
  `none`), `clauses`, `clauses_standing` (clause lines still the start of the
  transcript), `segments_done`/`_failed`/`_retried`, `words_reused` of
  `words_total`.
- `cleanup_ttfb_ms: null` when nothing streamed (it used to equal the whole
  cleanup).
- `unexplained_ms` = `release_to_text_ms` − the time some span covers (ears:
  key up to transcript; prepare; stitch; each attempt; each gate; finish;
  delivery). Spans overlap in a race, so this is their union, not a sum.

`shuush stats latency` counts only timed rows in its tables (legacy rows get
one line of their own), adds an `unexplained` column and says how many takes
kept it within 100 ms. Spans hold numbers and fixed labels only: a value that
is neither is dropped before it is written.

## What this branch adds

### 1. Already-clean takes skip the model (on; `PP_SKIP_CLEAN=0` turns it off)

`shuush_speed.already_clean`, called from the gate's `prepare` as `trivial`. A take of at most 12 words passes when every sentence is capitalised and punctuated, every word is on a list of ordinary words, and it has no filler, glue opener, stutter, correction, layout cue, digit, name, hint or title pair.

History: it fires on 18 of 337 model takes (5%, all short). The model changed 2 of those 18: one only in punctuation ("Hello hello." → "Hello? Hello?"), one in grammar ("What is it going on?" → "What is going on?"). It fires on none of the formatting branch's 100 eval cases. Each skip saves the model call (~300 ms).

### 2. Speculative cleanup while you speak (`PP_SPECULATIVE=1`, off by default)

`voxtype-toggle.sh` starts `shuush_speed.py spawn` at record start. It never runs for a private take or a command-mode take. Spoken layout or structure ("number one", "bullet", "table", "new line", a colon, a slash, a path, a version) keeps only the clause that has it from the model (2026-12-17: it used to stop speculation for the whole take, and 3 of the 8 long takes that lost it all stopped that way).

- **Rolling.** About every 20 words (at most 3 calls a minute, 8 a take), it cleans from the end of what is already cleaned to 3 words behind the live edge. It runs the real `voxtype-postprocess.sh` in worker mode with a scratch take directory: the same prompt, context, gate, vocabulary and privacy checks, and the first provider only. The text cleaned so far goes in as `<draft>`.
- **Sentence by sentence.** Of each answer, the sentences before the last are kept. Each is aligned back to the transcript words it came from. The last sentence may not be finished yet, so its words go into the next chunk. Transcripts usually come without punctuation: the model decides where sentences end.
- **At the key-up.** The toggle's `key_release` mark triggers one more look, now including the last sentence. A second look runs alongside if words arrive during the release tail.
- **A segment the model fails** is tried once more by the next one (`retried`); failed again, its words keep what was heard (`kept`) and the clauses after it go on (2026-12-17: one failure used to end speculation for the take, 5 of the 8).
- **At stop** (`speed_context` in `voxtype-postprocess.sh`), `stitch` reuses every cleaned segment that still stands, not only a prefix: its words are the final pass's at the place it covers (from clauses: inside clause lines found verbatim), with no new quote or path in them. Excluded and kept clauses give their heard words through the rules (the gate's `prepare` and `fallback`), as a take the rules finish is typed. Only the rest goes to the model, with the reused text as `<draft>`.
  - Nothing is left: no model call (`via: spec`).
  - A final chunk already cleaning exactly the remaining words gets up to `PP_SPEC_WAIT_MS` (80) to finish.
  - Revised words, a segment and its neighbour across a correction ("no wait", "I meant"), and a last segment whose question mark changed are cleaned again: at the end with the tail; in the middle side by side through the cleanup in worker mode, within `PP_SPEC_GAP_MS` (1500), or they keep their heard words. Excluded or kept clauses at the end are finished whole with the tail.
  - Nothing cleaned that still stands, a snippet in a kept clause, or a field that turns private while the stop looks: the whole take goes through cleanup, as before.

Replayed on history, key-up → text in field, ms (`tests/bench_speed.py --runs 8`). The "revised" column is the share of sentences whose words the final pass changed. That share is not recorded yet; the `spec` lines in `pp.log` will show it once this is on.

| Take | Before p50 / p90 | + skip | + skip + speculation, revised 0% | 15% | 30% |
|---|---|---|---|---|---|
| Short (<80 chars) | 660–674 / 1074–1133 | 605–633 / 1033–1072 | 611 / 1040 | 624 / 1102 | 624 / 1046 |
| Medium (80–299) | 808–818 / 1166–1194 | no change (±30, noise) | 824 / 1144 | 820 / 1175 | 811 / 1194 |
| Long (≥300) | 1276–1281 / 1818–1915 | no change | **1115 / 1538** | 1223 / 1753 | 1265 / 1819 |
| Long takes with no model call at stop | — | — | 73% | 32% | 15% |

Ranges are across the three runs, so ±30 ms is noise. The model is faked from the measured latencies, delivery is a commit or a paste, and speech is 2.5 words a second with a 100–900 ms pause before the key goes up.

The gain depends on how often the final pass rewrites what the live text showed, and that is unmeasured. Turn it on for a day and read the `spec  reused …` lines in `$XDG_RUNTIME_DIR/voxtype/pp.log`.

**From the fork's finished clauses** (`PP_SPEC_SOURCE=auto|clauses|live`; `auto` uses them when the daemon has the `take_clauses` capability). The fork writes each clause its final pass decoded to `takes/<id>/clauses.txt` (`docs/TAKE-CLAUSES.md` in the fork), so speculation builds on final text instead of the live preview:

- Only whole lines; every line but the last, which counts once it is `PP_SPEC_CLAUSE_SETTLE_MS` (3500) old while the take still records.
- A group goes to the model at a sentence end (10+ words) or at `PP_SPEC_GROUP_WORDS` (25). A sentence the clauses leave open waits for the next group.
- The file disappearing mid-take means the take went private: every cleaned group and its files go.
- At stop a group is reused only inside the clause lines that are, exactly, the start of the transcript. A clause decoded again, a replacement across a boundary or a skipped final pass cleans from there on. `pp.log` gets counts only.

Synthetic replay, stop → text, ms p50 / p90 (`spec-replay/replay.py` in the 2026-12-03 scratch: real speculator and cleanup script, loopback model at 280 ms + 0.46 ms a character, 2.5 words a second, 6 takes a band):

| Take | Off | Clauses, default caps | Clauses, 6 a minute / 12 a take |
|---|---|---|---|
| Short (1–2 sentences) | 1352 / 1588 | 1503 / 2022 | 1270 / 1504 |
| Medium (3–5) | 1271 / 1299 | 1198 / 1238 | 1165 / 1247 |
| Long (7–11) | 1738 / 2550 | 1528 / 1695 | 1492 / 1624 |
| Model calls, 18 takes | 18 | 48 | 61 |

The text was the same as without speculation in all 36 takes. The gain is 100–200 ms on long takes for 2.7–3.4 times the calls, so it stays off.

Cost: on long takes, about 4.6 extra calls, each with the full ~2K-token prompt (about 800 tokens since the slim prompt). On Groq's free tier (~8K input tokens a minute per key), dictating continuously can rate-limit the take's own call. The proxy then moves to the next key, which is why speculation is capped at 3 calls a minute.

### 3. Faster model for short takes (`PP_FAST_MODEL`, unset)

`speed_providers` uses `PP_FAST_MODEL` for takes of at most `PP_FAST_MAX_WORDS` (12) words. It is unset because no faster Groq model has passed the eval yet: gpt-oss answered dictated questions in earlier benches (docs/models.md). Run the formatting branch's eval with `--live` on a candidate first. The prompt prefix (system prompt and few-shot pairs) is the same for every take of a mode. Context and `<now>` are in the last message only, so a provider-side prefix cache can apply.

### 4. A warm connection on every provider path

- `voxtype-llm-proxy.py` keeps two connections per upstream, so a speculative call never makes the take's own call wait for the lock.
- `/warm?hold=S` keeps a connection fresh (refreshed when idle for 30 s) for a long take; `hold=0` ends it at idle. `voxtype-live-osd.sh` warms with a hold when recording starts (key-down) and releases at idle.
- `/openrouter/v1/…` relays to OpenRouter with `OPENROUTER_API_KEY`, and `try_openrouter` goes through it first.
- `groq2` stays direct on purpose: it is the path for when the proxy itself failed. The proxy already moves to `GROQ_API_KEY2` on a 429.
- Restart `shuush-llm-proxy.service` after installing. Until then the warm call falls back to the plain `/warm`.

### 5. Long takes stream as two pastes (Shuush's delivery)

With `PP_DELIVERY=shuush`, a long take now streams too, as two pastes: the first piece at once (with speculation, the reused text is ready at stop), then the rest. Each paste has a focus check before it, a take that turned private is never pasted, and undo takes two steps. On with `PP_SPECULATIVE=1`; set with `PP_STREAM_PASTE`.

## Real takes (2026-11-28, per-stage timing)

The first six timed takes show the script costing more than the model. In a short take into kitty, `llm_ms` was 412 ms, but transcript → cleanup done was 753 ms and cleanup done → delivery start was 148 ms. In a 36 s take into T3, `llm_ms` was 478 ms, against 1255 ms and 460 ms (Python start-ups are slow while the daemon's 8 s final pass runs). A trace of the script (`bash -x` with `$EPOCHREALTIME`, the owner's vocabulary and corrections, and a 400 ms fake model) found most of it in Python start-ups on the path. Each `shuush_timing.py` call is ~45–60 ms, because it runs as a script.

| Where | Before | Now |
|---|---|---|
| Release (toggle): caps probe + timing mark before `voxtype record stop` | ~90 ms | ~1 ms: caps asked at record start (`<take>/native_tail`), the mark runs in the background |
| Script start: `shuush_timing now` + `mark transcript_ready` | ~90 ms | 0: a background mark from the wall-clock stamp (`--wall-ms`) |
| `vocab` then `prepare` | ~35 + ~35 ms | ~35 ms: `vocab` runs alongside `prepare` |
| emit: `now` + `mark cleanup_*` | ~90 ms | 0 (background) |
| emit: `mark delivery_start` | ~45 ms | 0 (background) |
| Whole script around a 400 ms model | 1040 ms | 650–710 ms |

The marks keep their exact time: `shuush_timing.py mark --wall-ms` converts the caller's stamp to the monotonic clock. In the sandbox, cleanup done → delivery start went from ~120 ms to ~20 ms. After the script prints the text, it exits in ~14 ms; the daemon types only after the script exits (`wait_with_output`).

Still on the path: the caps check for the take id (~38 ms), `prepare` (~35 ms) and `constrain-finish` (~35 ms).

2026-11-30: the take id's answer is left in the take by the toggle at record start (`<take>/take_identity`), and the streaming check is asked only for a take that can still stream (no Shuush take can, in the daemon's delivery). Two Python start-ups (~40 ms each) are gone from every take. Daemon path, the same short take with an instant fake model: the script took 350 ms (p50) before and 230–265 ms after; the live takes' own `pp_ms - llm_ms` since 2026-11-15 was 342 ms (p50, short takes). Left: `prepare` (~55 ms) and `constrain-finish` (~70 ms), most of it Python start-up and imports (~40 ms each).

## Key-down to recording (2026-12-03)

The press used to do everything before `voxtype record start`: the mute
check, the window, the kitty pane, the border, two Python capability checks
and the take's vocabulary (which waited up to 120 ms for the field probe and
ran the shell reader). A release that came during that time ran
`voxtype record stop` against an idle daemon, and the start that followed was
left recording.

Now the press takes the window (with the mute check alongside), the profile
and the take id, reads the capability cache without Python, and submits the
start. The pane, the field probe, the selection, the clipboard, the shell and
the recognition terms (`shuush_take_vocab.py`) follow in the background, bound
to the take's directory and the window and pane focused at the press; focus
that moved on before the probe makes the field `unknown:focus moved`. Press
and release take turns on `$XDG_RUNTIME_DIR/voxtype/shuush-start.lock`, and
each is timed from when the compositor spawned it (`/proc/<pid>/stat`), so a
50 ms tap during a slow start is still a tap and a short hold always stops its
own take. A release that runs before its press leaves `released` for the press
to read.

`tests/bench_keydown.py` (real jq, wpctl and Python; a read-only `hyprctl`
round trip; fake recorder and probe), 25 presses each:

| | p50 | p90 |
|---|---|---|
| Before (9c6e37b) | 271 ms | 302 ms |
| Now | 35 ms | 54 ms |

Each take writes its own `start_ms` (key event to start submitted, a number only).

## From Hex (github.com/anomalyco/hex, MIT)

Hex pastes the instant you let go because recognition streams and its default cleanup is deterministic and in process. Its Linux output path (`src/linux/paste.rs`, `src/dictation/modes/output.rs`):

1. **Paste the moment the clipboard is set.** It runs `wl-copy`, whose parent exits only once the selection is installed, waits for the shortcut's modifiers to be released, then sends `wtype` Ctrl+V with no sleep before it. The 100 ms settle comes *after* the paste (so a queued transcript does not replace the selection before the app reads it). The fork sleeps 100 ms *before* the keystroke (`src/output/paste.rs`, `pre_type_delay_ms` defaulting to 100). That is a fork change to make: up to 100 ms off every paste. Shuush's own `paste_text` already pastes right after `wl-copy` returns.
2. **Insert first, then the rest.** History, "paste last" memory and the clipboard restore all run after the insert. The clipboard comes back 500 ms later on a background thread, and only if nothing newer replaced it. Taken: `paste_text` now restores in a background thread instead of sleeping 200 ms before returning. It uses Hex's generation rule (`ClipboardRestore`): a paste inside an earlier one's wait keeps that one's original, and only the latest restore runs. That rule also covers the two-part paste.
3. **Live typing as preedit, then one commit.** Shuush already has this: the fork's `preedit` and `shuush-ime`.
4. **Deterministic cleanup by default.** This is not taken as a default: a model fixes misheard words our users depend on. The nearest step is the already-clean skip above, which keeps the model for everything a deterministic pass cannot vouch for.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `PP_SKIP_CLEAN` | `1` | Already-clean takes skip the model |
| `PP_SPECULATIVE` | `0` | Speculative cleanup while you speak |
| `PP_SPEC_MIN_WORDS` | `20` | New words before a chunk is sent |
| `PP_SPEC_MAX_WORDS` | `80` | Largest chunk |
| `PP_SPEC_PER_MINUTE` / `PP_SPEC_MAX_CALLS` | `3` / `8` | Call caps (the key-up look is exempt) |
| `PP_SPEC_MIN_TAKE_WORDS` | `4` | Minimum for a first speculative request at key-up |
| `PP_SPEC_PAUSE_MS` | `600` | A pause this long sends a chunk of 8+ words |
| `PP_SPEC_WAIT_MS` | `80` | Longest wait at stop for a final chunk cleaning exactly the remaining words |
| `PP_SPEC_GAP_MS` | `1500` | At stop, longest wait for a revised clause in the middle to be cleaned again (else its heard words) |
| `PP_SPEC_PROVIDER` | `primary` | Use the first configured provider, or set `local` to keep speculative requests off cloud quota |
| `PP_SPEC_BUDGET_MS` | `4000` | Time limit for one speculative call |
| `PP_SPEC_SOURCE` | `auto` | `clauses` (the fork's clauses.txt), `live` (the preview), `auto` (clauses when the daemon writes them) |
| `PP_SPEC_GROUP_WORDS` | `25` | From clauses: words before a group is sent without a sentence end |
| `PP_SPEC_CLAUSE_SETTLE_MS` | `3500` | From clauses: age at which the last line counts while recording |
| `PP_FAST_MODEL` / `PP_FAST_MAX_WORDS` | unset / `12` | Faster model for short takes |
| `PP_STREAM_PASTE` | as `PP_SPECULATIVE` | Shuush's delivery streams long takes as two pastes |

## Replay with measured release and delivery

`python3 tests/bench_speed.py --timed --runs 5` uses the last seven days of
local timing records and prints aggregates. It holds each take's observed
release, ASR, queue and delivery time fixed. The speculative run simulates
streaming from the recorded words, with final-pass revisions at the rate in
`--revise`. Use `--spec-model-scale` to model a slower speculative provider
and `--prep-delta-ms` for a measured script overhead difference.

Field context uses a fresh input-method publication from the active take and
the captured app class. The prompt receives at most 600 characters before the
caret and 200 after, with secret redaction. The cleanup record keeps a boolean
for Studio when a model that received this context contributed to the result.
Private takes bypass providers before any field text is read.
