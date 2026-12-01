# Shuush as the layer over stock voxtype

Decision document, 2026-11-28. Scope: retire the voxtype fork (`kitsune/live`) and make Shuush carry every upgrade it can on top of an unmodified `voxtype-bin`.

## Decision in short

1. **The fork can be retired for Shuush's users now, and for the owner in two steps.** Of the fork's 73 commits, 34 move into Shuush, 4 are already upstream in `dev`, 4 are dropped, 20 are upstreamable in small pieces, and 11 must stay in a daemon (pre-roll, the Parakeet final pass, acoustic vocabulary rescoring).
2. **Shuush takes over delivery.** The post-process command hands the transcript to a Shuush delivery queue and returns nothing, so voxtype goes idle as soon as recognition ends. That one change replaces five fork features on stock voxtype: streamed cleanup typing, pasting long text, queued dictations, skipping or cancelling a cleanup, and private takes. It works on voxtype 1.3.1 as packaged in the AUR today.
3. **The input method leaves the daemon.** The fork's `src/output/preedit/` becomes a standalone helper, `shuush-ime`. Reading the focused field and committing the final text need nothing from voxtype. Showing live words needs a live-text source, which stock voxtype does not have yet.
4. **Stock voxtype in batch mode already gives the accuracy of the fork's final pass.** The final pass exists to get offline accuracy while streaming gives a live preview. With `[parakeet] streaming = false` the take is decoded offline anyway. What stock costs is the live words while speaking, not the final text.
5. **What the owner gives up on stock today:** live words in the pill and the field, acoustic vocabulary rescoring, pre-roll, idle VRAM unload, cancelled-take recovery and audio replay, and three open bug fixes (#925, #926, #1128). If that is too much before upstream moves, the patch set that must remain is three topics, about a fifth of today's fork (section 3.3).
6. **Upstream is not rejecting the owner's work; it has not looked at it.** Five pull requests and five issues have no maintainer reply, the oldest after 34 days. Small fixes from other contributors land within two weeks. Plan as if nothing lands, and treat each merge as a bonus.

## 0. What this is based on

| | |
|---|---|
| Fork | `~/Projects/voxtype-fork-live`, branch `kitsune/live` at `828874e2`, built as `1.3.1+g828874e2` |
| Fork size | 73 non-merge commits and 3 merges ahead of `upstream/main` (1.3.1); 106 files, +22,288 / −1,294 lines |
| Upstream | `peteonrails/voxtype`; `main` = 1.3.1, `dev` = `cc16ad0e` (1.3.2-rc4 merged; 1.3.2 was tagged on 28 Nov) |
| Stock package here | `voxtype-bin 1.3.1-1` (the service's `ExecStart` is overridden to the fork binary) |
| Shuush | `main` at `3859765` |

The brief says 76 commits; that is 73 plus the 3 merge commits.

Where the fork's lines are:

| Area | Added lines |
|---|---|
| Vendored `parakeet-rs` 0.3.5 (403 of them are the fork's patch) | 8,159 |
| Warm microphone, take queue, cancelled-take recovery | 2,543 |
| `src/daemon.rs` | 2,387 (and 917 removed) |
| Parakeet final pass, rescoring, pause handling | 2,131 |
| Input method (`src/output/preedit/`) | 1,979 |
| `kitsune-hud` example | 1,345 |
| Output and post-process | 1,249 |
| Config, CLI, TUI | 1,102 |
| Media, OSD, docs, scripts, other | 1,393 |

**The cost of staying a fork, measured.** A trial merge of `kitsune/live` into `upstream/dev` (`git merge-tree`, nothing written) conflicts in 13 files, 28 hunks of them in `src/daemon.rs`. Upstream changed 12,481 lines between 1.3.1 and 1.3.2, in six days. `git cherry` finds none of the fork's commits in `dev` as identical patches; the four counted as "already upstream" below are upstream's own implementations of the same behaviour.

**What the owner's config uses** (read only, key names): `engine = "parakeet"`, `[parakeet] streaming`, `streaming_final_pass`, `final_pass_segment_secs`, `idle_unload_secs = 120`, `vocabulary_file`, `corrections_file`; `[output] streaming_commit = "on_stop"`, `streaming_preview_file = "auto"`, `preedit`, `read_field`, `paste_over_chars = 300`; `[output.post_process] streaming`, `trim = false`; `[osd] style = "kitsune-hud"`, `offset_x = 0`, `offset_y = 0`; service drop-ins for `VOXTYPE_OSD_HOST` and `WTYPE_KEY_GAP_US=200`. `warm_mic_secs` and `queue_dictations` are not set in `config.toml`.

## 1. Classification

Classes: **(a)** already in upstream `dev`, drop at the next merge; **(b)** upstreamable as is or with small changes; **(c)** moves out of the daemon into Shuush through interfaces stock voxtype already has; **(d)** must stay in a daemon, needs an upstream extension; **(e)** drop.

### 1.1 Counts

| Class | Commits | What |
|---|---|---|
| (a) already upstream | 4 | OSD follows the focused monitor (2), clipboard restore, delivered signal |
| (b) upstreamable | 20 | 4 already open; deferred streaming commit (4); media restore at exit; ORT threads; idle unload and background load (2); pause limiter; end padding; notify-send timeout; last take audio; cancelled-take recovery (3); short-tap state |
| (c) into Shuush | 34 | input method (11), kitsune-hud (8), take queue (7), streamed cleanup (2), long paste (2), post-process cancel and skip, OSD host, patched wtype, private takes |
| (d) stays in a daemon | 11 | warm microphone and pre-roll (6), final pass (2), vocabulary rescoring and the vendored crate (3) |
| (e) drop | 4 | OSD pixel offsets, double ALSA enumeration, `parakeet_eval`, skip-when-clean |
| | **73** | |

The per-commit table is in Appendix A.

### 1.2 By feature

| Feature | Class | Where it goes | On stock voxtype until then |
|---|---|---|---|
| **Parakeet streaming defaults and deltas** (`d8485461`) | (b), open: **#925** | Rebased 24 Nov, no review yet. | Irrelevant in batch mode. In streaming mode stock fails to start with default context lengths. |
| **Deferred streaming commit, live preview file** (`4c22fe03`, `89a61c22`, `a58271c6`, `89df068e`; issue #923) | (b) | Do not open a competing PR. **#1122** (sjawhar, `streaming_buffer_output`) is the same deferred commit for every streaming engine, and its author offered to adopt the `streaming_commit` name. Review #1122, then open one follow-up: *"Mirror the live transcript of a buffered streaming session to a file"* (`[output] streaming_preview_file`, about 180 lines, `src/output/preview.rs`). | No live words. The pill shows the transcript only after stop (Shuush writes `live_text` itself from the post-process input). |
| **Parakeet final pass** (`2d076eda`, `54eb3cd4`) | (d) | Smallest upstream shape: *"On stop, a buffered streaming session is decoded again by the batch path"*, built on #1122 and the existing `[streaming_recovery]` machinery, which already re-decodes captured audio with a batch engine. That is engine-neutral and needs none of the fork's Parakeet code; `dev`'s long-audio windowing (`max_window_secs`) replaces the fork's split at pauses. Decoding in the background while recording is lost; on a GPU it does not matter. | Use batch mode: same model, same full-context decode, same text. |
| **End padding** (`18c282cc`) | (b) | PR: *"Parakeet: pad a clip that ends mid-speech"* for the batch path (the fork measured WER 3.39% → 2.26% on cut-off clips). About 150 lines. | Last word clipped when the key is released on it; Shuush's 200 ms release tail (`PP_RELEASE_TAIL_MS`) already covers most of it. |
| **Long pauses kept out of the live stream** (`15ed6e61`) | (b) | PR: *"Parakeet streaming drops the first words after a long pause"*, 110 lines, default on. It fixes live typing for every streaming Parakeet user, so it stands without the deferred commit. | Only affects streaming mode. |
| **Acoustic vocabulary rescoring** (`f58300d9`, `7c005fd2`, vendored crate `2f756366`) | (d) | Extension point: a `score_pieces` method in `parakeet-rs` itself (the fork's 403-line patch), then a small voxtype PR for `[parakeet] vocabulary_file`. Until then replace the vendored crate by a `[patch.crates-io]` git dependency on a `parakeet-rs` fork, which takes 7,700 lines out of the tree. | Shuush's text-level vocabulary: LLM hints, `hard_apply`, `corrections.tsv` synced to `[text] replacements`, gate `finish`. Measured gain of the acoustic step was 2.17% → 1.83% WER on names; measure it on the owner's history corpus before deciding to carry it. |
| **Idle unload, background load on a cold start** (`cd8e28c5`, `703bc182`) | (b) | Issue first, then PR: `[parakeet] idle_unload_secs` (0 = off). Whisper already has `on_demand_loading`, `max_loaded_models` and `cold_model_timeout_secs`, so there is precedent. | `[parakeet] on_demand_loading = true` frees VRAM after every take at the price of a load per take, or keep the model resident. |
| **ONNX Runtime threads spin between runs** (`83c5cdd6`) | (b) | PR: *"Parakeet: ORT worker threads block between runs"*, 18 lines, with the measurement (200 s of CPU for 70 s of GPU dictation). The best candidate to land: tiny, measurable, and "performance first" is upstream's third principle. | Only bites in streaming mode, where the model runs every chunk. |
| **Input method: preedit, `read_field`, `live_in_field`, surrounding text** (11 commits) | (c) | Standalone helper `shuush-ime` (section 2.4). Any Wayland client may bind `zwp_input_method_v2`; nothing here needs to be inside voxtype. | `read_field` and the IME commit work on any voxtype. Live preedit shows nothing until a live-text source exists. |
| **`paste_over_chars`** (`74810da1`, `bb8aebb4`) | (c) | Shuush delivery decides by the length of the final text. Without Shuush delivery: `voxtype record stop --paste` when the take ran longer than N seconds (stock `record stop` accepts an output mode). | Works today through either route. |
| **Streamed post-process typing** (`3eb2e087`, `b7a29705`) | (c) | Shuush delivery types each gated sentence itself. | Long takes are cleaned whole and pasted once. |
| **Cancelled-take recovery** (`3b53a49f`, `dd9ec32b`, `61876f5d`) | (b) | Issue, then PR: `voxtype record recover` (288 lines). Fits upstream's own direction: `keep_undelivered_text`, `[streaming_recovery]`, and #1066 all exist so that words are never lost. | Not available. Shuush's double-tap Escape already prevents most accidental cancels. |
| **Clipboard restore** (`34d9610b`) | (a) | `dev` has `src/output/clipboard_restore.rs` (#1003, #1079): read deadlines, a newer copy wins. One difference: upstream prefers a text type, the fork a picture. With Shuush delivery, Shuush owns the clipboard policy anyway. | In 1.3.2. |
| **Warm microphone and pre-roll** (6 commits) | (d) | No hook can do this from outside: audio before the key press only exists inside the capture path. Smallest upstream shape is the feature itself, `[audio] pre_roll_ms` with `warm_mic_secs`, off by default. Open the issue against upstream's own #651 (capture start boundary) and #1120 (a notification delays the microphone and loses the start). | Lost. To test first: keeping the PipeWire source from suspending (WirePlumber `session.suspend-timeout-seconds = 0` for the microphone) may remove the slow open that eats the first syllable. That is unmeasured. |
| **Queued dictations** (7 commits, 1,345-line state machine) | (c) | Shuush delivery returns at once, so the daemon is busy only while it recognises (well under a second on a warm GPU), not while the cleanup runs and the text is typed. Shuush's queue delivers in take order. The daemon queue is dropped. | A press during the sub-second recognition window is still ignored by stock. `voxtype-toggle.sh` can wait for idle and start then. |
| **`notify-send` timeout** (`5c9a70e6`) | (b) | Bug issue plus PR, 34 lines: `dev` still runs `notify-send` with no deadline (`src/notification.rs`, `System::notify_send`), although its D-Bus path has one. The 155 s freeze of 27 Nov is the report. | The daemon can freeze behind a wedged notification server. Workaround: `[output.notification]` off, Shuush notifies. |
| **Dead input task is fatal** (`156dc261`) | (c), with the queue | It repairs the fork's own input-routing task. Unrelated to upstream's new `[audio.dead_input]` (a silent microphone), which 1.3.2 ships. | Not needed without the fork's queue. |
| **Media duck and restore** (`77040025`, `9be6b224`) | (b), open: **#1128** | #1126 (roehrbacher) also finishes the restore at shutdown; offer to rebase on whichever lands first, as already said in #1128. | Media can stay ducked. Workaround: `duck_media = false`, keep `pause_media`. |
| **`VOXTYPE_OSD_HOST`** (`9446e6c8`) | (c) | Set `[osd] enabled = false`. The daemon still serves `audio.sock`, `state`, `recording.json` and `outcome.json` (the level socket starts before the OSD check in `daemon.rs`). kuwai's island loads Shuush's `KitsuneHud.qml` and voxtype's installed `voxtype-shared` QML from `/usr/share/voxtype/quickshell/`, and supplies the palette itself, because `quickshell-style.json` is only written by the launcher. | Works on stock with that change in the rice repo. |
| **kitsune-hud** (8 commits) | (c) | Already lives in `osd/kitsune-hud/`. Delete the fork's copy. Optionally offer it upstream as a style package, as #1149 (Luddite) does at the maintainer's suggestion. | Installed by `shuush wire-config`. |
| **OSD pixel offsets** (`1ec2c1ef`) | (e) | The owner's config has both at 0. `position`, `margin_px` and `top_margin` remain. | — |
| **OSD on the focused monitor** (`31f69d8b`, `d28230cc`) | (a) | `dev`'s `quickshell/shell.qml` tracks the focused output. | In 1.3.2. |
| **Delivered signal, linger past idle** (`a3cc50ae`) | (a) | `outcome.json` (`ok`, `chars`, `at_ms`, …) replaces `output_done`. The HUD's exit plays on the outcome flash, which already keeps the surface up. If the flash proves too short for a custom style, the 6-line `lingering` change is a small PR. | In 1.3.1. |
| **`last_take.wav`** (`be8c6494`) | (b) | Comment on #529 (`retain_audio` is wired to nothing) and #28 (audio caching, roadmap 1.5.0) offering *"keep the last recording as a WAV in the runtime directory"* as the first step, 101 lines. | No replay, and Studio's WPM falls back to `session_start`. |
| **Private takes** (`4806c1e1`) | (c) | Shuush already decides privacy and removes its own traces. On stock it also runs `voxtype history delete` for the entry, or the app is listed in `[history] exclude_apps`. | Works. |
| **Filler-only take** (`9614b147`) | (b), open: **#1130** | Shuush already returns at once on empty input, so it does not depend on this. | The pill shows "polishing" for an instant. |
| **Post-process cancel, skip, master switch** (`55db9077`, issue #924) | (c) | Inside Shuush: `shuush skip` signals the running cleanup, which types the raw text; `shuush cancel` drops it. The switch is `PP_ENABLED=0`. | Works with Shuush delivery. |
| **Patched wtype** (`efb95cd5`) | (c) | `scripts/build-wtype.sh` and the patch are not daemon code: move them to Shuush as `shuush build-wtype`. Offer the key-gap patch to wtype itself. With the IME commit and long pastes it matters much less. | — |
| **Profiles honour `trim`** (**#1129**, cut from `f67d1422`) | (b), open | A valid fix, but Shuush stops needing it: it no longer uses `[profiles.*]` (section 2.2). | — |

Already open by the owner: **#1130, #1129, #1128, #926, #925**, and issues #921–#924 and #1131. All five PR branches carry signed commits, as upstream requires. 9 of the fork's 73 commits are unsigned; anything cut from them for a PR must be re-signed.

## 2. Target architecture

### 2.1 What lives where

```
keybind / hotkey
      │
      ▼
shuush toggle ── context capture (window, selection, clipboard, AT-SPI) ──► runtime files
      │  voxtype record start|stop|cancel            (stock CLI)
      ▼
voxtype daemon (stock):  microphone ─ VAD ─ recognition ─ [text] ─ post_process command
      │   state · recording.json · outcome.json · audio.sock            │ stdin: transcript
      ▼                                                                  ▼
HUD (KitsuneHud, in voxtype's Quickshell OSD            shuush handoff ──► delivery queue
     or hosted by a shell)                                    │ stdout: nothing
                                                              ▼
                                          cleanup (LLM + gate) ─ type / paste / IME commit
                                                              ▼
                                          history · learning · Studio        shuush-ime
                                                                             (field text, preedit)
```

**Upstream voxtype owns** capture, voice activity detection, engines and models, the hotkey, media pause and duck, feedback sounds, the OSD frontends and the state files.

**Shuush owns** which profile a take gets, context, cleanup and the faithfulness gate, delivery, the take queue, the clipboard policy, the input method, history, learning, snippets, command mode, Studio and the HUD style.

### 2.2 The interfaces, all present in voxtype 1.3.1

| Interface | Shuush uses it for |
|---|---|
| `[output.post_process] command`, `timeout_ms`, `trim`, `fallback_on_empty` | The handoff. Transcript on stdin; an empty answer with `fallback_on_empty = false` is a success with no text (`PostProcessor::process_with_context`). The daemon then still runs its output chain with an empty string, publishes outcome `empty` and plays the completion sound, so anything it adds on its own (`append_text`, auto-submit) must be off. |
| `voxtype record start\|stop\|toggle\|cancel`, with `--type` / `--paste` / `--clipboard` / `--file` on start and on stop, `--no-osd`, `stop --wait` | Start and stop, and the output mode per take without `[profiles.*]`. |
| `$XDG_RUNTIME_DIR/voxtype/state` | One word; the contract has been stable since 1.0.0. |
| `recording.json` (`started_at_ms`, `mode`, `engine`, `model`) | The HUD clock. Replaces Shuush's `session_start`. |
| `outcome.json` (`outcome`, `chars`, `at_ms`, `session_started_at_ms`) | The HUD's result. Replaces the fork's `output_done`. |
| `audio.sock` and `/usr/share/voxtype/quickshell/voxtype-shared/*.qml` | The level meter, also when a shell hosts the HUD. |
| OSD style packages (`~/.config/voxtype/osd/<name>/`, `[osd] style`) | KitsuneHud. |
| `$XDG_RUNTIME_DIR/voxtype/version` | The running daemon's build (see 2.5). |
| `voxtype config schema --json`, `config get --json`, `config set`, `config unset` | Capability detection and validated config writes (see 2.5, 2.6). |
| `voxtype history delete\|pause\|resume`, `[history] exclude_apps` | Private takes leave no trace in voxtype's own history. |
| `[output] pre_recording_command`, `pre_output_command`, `post_output_command` | Optional: context capture for takes started by voxtype's own hotkey instead of `shuush toggle`. The hook must return at once; it runs before the microphone opens. |

Two things Shuush stops using, both because the profile path in the daemon hardcodes `trim = true` and `fallback_on_empty = true` (`daemon.rs`, the block #1129 touches):

- **`[profiles.*].post_process_command`.** `voxtype-toggle.sh` already writes the profile to `target_profile`, and `voxtype-postprocess.sh` already reads it when called without an argument. Shuush then needs one command in `config.toml` instead of five sections.
- **`record start --profile`.** A profile's output mode becomes a flag on `record start` or `record stop`.

### 2.3 Delivery: two modes

| | `PP_DELIVERY=voxtype` | `PP_DELIVERY=shuush` |
|---|---|---|
| The post-process command | cleans, prints the text | hands the transcript to the queue, prints nothing |
| Who types | voxtype's driver chain | Shuush: `wtype`, paste, or the IME commit |
| Daemon busy for | recognition + cleanup + typing | recognition only |
| Gives | what Shuush does today on stock | streamed typing, paste over N characters, takes queued in order, skip and cancel mid-cleanup, the IME commit, one clipboard policy |
| Needs in `config.toml` | `command`, `timeout_ms`, `trim = false` | the same, plus `fallback_on_empty = false`, and `auto_submit`, `smart_auto_submit` and `append_text` off: voxtype would press Enter or type the suffix at once, before Shuush's text (Shuush does both itself) |

Rules that keep words from being lost in `shuush` mode:

- If the handoff fails for any reason, the command cleans inline and prints the text, which is `voxtype` mode. If that fails too it prints the transcript unchanged. Voxtype's own rule (a failed command types the original) stays the last net.
- Once a take is handed off, the command exits 0 with empty output. A non-zero exit would make voxtype type the transcript a second time.
- The queue has its own budget (today's `PP_BUDGET_MS`); when it runs out the take is typed as heard.
- The queue worker is Shuush's user service, not a child of the post-process command. Children of the command live in `voxtype.service`'s control group and die when the daemon restarts; a queued take must survive that.
- Takes are numbered at record start (`take_id` exists) and delivered in that order, at most three waiting, as in the fork.

What `shuush` mode changes in voxtype's own view, by design: `outcome.json` says `empty` for a handed-off take, voxtype's history has no output text for it, and `paste_last_key` has nothing to paste. Shuush's HUD reads `pp_result` and Shuush has its own history, so the user sees none of this unless they use voxtype's history window. `voxtype` mode remains for anyone who prefers voxtype's drivers, layout mapping and auto-submit.

### 2.4 `shuush-ime`

The fork's `src/output/preedit/` (`state.rs`, `wayland.rs`, `mod.rs`; 1,979 lines, the state machine fully unit-tested) moves to a small Rust binary in this repository. It is the only compiled part of Shuush, shipped as an optional package.

| Function | Depends on voxtype? |
|---|---|
| Read the focused field around the cursor into `field_text.json` (smart join, learning from hand fixes, Electron apps) | No |
| Commit the final text with `commit_string`: no synthesized keys, layout-independent, instant at any length | No (needs `PP_DELIVERY=shuush`) |
| Show the words heard so far as preedit | Yes: a live-text file. Stock has none until the preview-file PR lands. |
| `live_in_field` for the HUD, the privacy off-switch (`field_text.off`), release 120 s after a take | No |

Shuush signals it at record start and at delivery. Fields without text-input-v3, and a seat whose input method is already taken by fcitx5 or ibus, fall back to typing, as in the fork.

### 2.5 Capability detection and graceful degradation

Shuush asks once per daemon start and caches the answer in `$XDG_RUNTIME_DIR/shuush/caps.json`, keyed by the content of `$XDG_RUNTIME_DIR/voxtype/version`.

1. **Which binary is the daemon.** `systemctl --user show voxtype -p MainPID`, then `/proc/<pid>/exe`. The `voxtype` on `PATH` can be a different build: on the owner's machine it is the stock 1.3.1 CLI while the daemon is the fork. Every probe below runs against the daemon's binary.
2. **Version.** The `version` file, for example `1.3.1+g828874e2` (the `+g<sha>` suffix marks a build that is not a release).
3. **Config keys.** `<binary> config schema --json` lists every key that binary knows. A key is a capability. This is the authoritative probe and needs no version table.
4. **CLI surface.** A missing subcommand or flag exits 2 (clap); Shuush tries and falls back.
5. **Runtime evidence.** A capability counts as live only when its file appears: `live_text` during a streaming take, `last_take.wav` after one.

| Capability | Probe | With it | Without it (stock 1.3.1 / 1.3.2) |
|---|---|---|---|
| Handoff | schema has `output.post_process.fallback_on_empty` | `PP_DELIVERY=shuush` | `voxtype` mode; long takes pasted with `record stop --paste` |
| Outcome file | `outcome.json` exists after a take | HUD confirms the result | HUD leaves at idle |
| Buffered streaming | schema has `output.streaming_commit` or `output.streaming_buffer_output` | streaming engine, one delivery at stop | batch mode |
| Live text | schema has `output.streaming_preview_file` | words in the pill and as preedit | the transcript appears in the pill at stop |
| Final pass | schema has `parakeet.streaming_final_pass`, or the upstream equivalent | streaming plus offline accuracy | batch mode gives the same text |
| Last take audio | `last_take.wav` | replay, real WPM, re-clean from audio | `shuush replay` says it needs a newer voxtype |
| Recover | `record recover` exits 0 | the recover keybinding | the bind is not offered |
| Input method | `shuush-ime` installed, compositor offers `zwp_input_method_v2` | field text, IME commit | AT-SPI field text, typing |

`shuush doctor` prints this table for the running daemon, replacing the stock-or-fork table in `docs/voxtype-fork.md`.

### 2.6 Who owns the config

Voxtype has no include or drop-in mechanism for `config.toml`, and no environment variable for the post-process command or the OSD style (`src/config/load.rs`). So Shuush has to write a few keys into the user's file. The rules:

- **Shuush owns a short, fixed list of keys** in `config.toml`: `output.post_process.command`, `.timeout_ms`, `.trim`, `.fallback_on_empty`, `osd.style`, and in `shuush` delivery mode the three that must be off (`auto_submit`, `smart_auto_submit`, `append_text`; their previous values move into Shuush's settings). Nothing else.
- **It writes them with `voxtype config set`**, not with its own TOML editor. That command validates the value, keeps comments, and exits 2 for a key the binary does not know. The regex writer in `bin/shuush` (`wire_config`) goes away.
- **It records what it changed** in `~/.config/shuush/wired.json` (key, value before, value set), so `shuush unwire` restores the file exactly, and `shuush doctor` reports a key the user changed since.
- **Engine and streaming choices stay the user's.** `shuush doctor` recommends (`streaming = false` on stock for best accuracy) and offers `shuush wire-config --engine`, but never changes an engine setting unasked.
- **Environment-only settings** go in one systemd drop-in that Shuush owns, `voxtype.service.d/shuush.conf`.
- **Shuush's own settings** stay in its own files (`postprocess.env`, `secrets.env`, `vocabulary.txt`, `corrections.tsv`, `snippets`).

An upstream `config.d/` would be cleaner, but it is not needed and not worth a PR ahead of the ones in section 3.2.

## 3. Migration plan

Effort is focused working days for one person. Risk is the chance of a regression the owner feels in daily dictation.

### 3.1 In Shuush (nothing here waits on upstream)

| # | Step | Replaces in the fork | Effort | Risk |
|---|---|---|---|---|
| 0 | Freeze the fork: tag `kitsune/live` as `fork-final-1.3.1`, no new daemon features. Record a baseline on the history corpus: stop-to-text latency, WER with and without rescoring, clipped first syllables with and without pre-roll. | — | 0.5 | none |
| 1 | `shuush caps`: the probes of 2.5, cached. `doctor` prints them. | version guesses in `voxtype-toggle.sh` (`queue_pid`) and `docs/voxtype-fork.md` | 1 | low |
| 2 | Config ownership (2.6): `voxtype config set`, `wired.json`, `unwire`. Stop writing `[profiles.*]`; the profile travels in `target_profile`, the output mode as a flag. | `wire_config`'s TOML editor; the dependency on #1129 | 1.5 | low |
| 3 | HUD on stock files: `outcome.json` instead of `output_done`, `recording.json` instead of `session_start`, a built-in palette for a hosted HUD. In the rice repo: the island reads stock files with `[osd] enabled = false`. | `a3cc50ae`, `9446e6c8`, the 8 kitsune-hud commits | 2 | low |
| 4 | Move `scripts/build-wtype.sh`, the patch and the kitsune-hud README here. Private takes call `voxtype history delete`. | `efb95cd5`, `4806c1e1` | 0.5 | low |
| 5 | **Delivery queue and `PP_DELIVERY=shuush`** (2.3): handoff client, worker in the user service, take order, budget, streamed typing, paste over N characters, clipboard policy, submit, `shuush skip`, `shuush cancel`. Tests: a fake `voxtype` in `tests/test_sandbox.sh` plus a replay of real takes against both modes. | `3eb2e087`, `b7a29705`, `74810da1`, `bb8aebb4`, `55db9077`, the 7 queue commits | 6–8 | **medium-high**: this is the path every word takes. Run it beside the fork for a week before switching. |
| 6 | **`shuush-ime`** (2.4): move the three files, replace the daemon's command channel by a socket, keep the unit tests, package it as optional. Field reading and commit first, preedit when a live-text file exists. | the 11 input-method commits | 4–6 | medium: Wayland protocol timing; the compositor matrix is Hyprland, Sway, niri. |
| 7 | Run stock `voxtype-bin` 1.3.2 in batch mode with Shuush for a week, the fork still installed for a one-line rollback (`engine.conf` drop-in). Compare against the step 0 baseline. | — | 0.5 + a week of use | low |

Total: 16–20 days. After step 7, Shuush is plug and play on the AUR package for everyone.

### 3.2 Upstream, in this order

Each fix needs its own issue first (CONTRIBUTING), signed commits, `dev` as the base, and the local smoke run. Send them one or two at a time; ten at once will sit in a queue of 74 open pull requests.

| # | Action | Size | Odds |
|---|---|---|---|
| 1 | One short comment on #926 and #925: still reproducible on 1.3.2, rebased, ready. They are 34 days old with no review. | — | — |
| 2 | Issue + PR: `notify-send` gets a deadline (`5c9a70e6`). | 34 lines | high: a daemon freeze with a date and a duration |
| 3 | Issue + PR: ORT threads block between runs (`83c5cdd6`). | 18 lines | high |
| 4 | Review #1122 as a user of the same feature: does a drained stop hand the backend the end of the recording (`a58271c6`), does `stop --wait` return the delivered text, is the "post_process will not run" warning silenced (`89df068e`). Accept the naming offer. Close #923 into it. | review | — |
| 5 | After #1122 merges: PR for `streaming_preview_file`. | ~180 lines | medium: an OSD and bar use case upstream already serves |
| 6 | Issue (comment on #529 / #28) + PR: keep the last recording (`be8c6494`). | ~100 lines | medium: on the 1.5.0 roadmap already |
| 7 | Issue + PR: Parakeet long-pause fix (`15ed6e61`), then end padding (`18c282cc`). | 110 + 150 lines | medium |
| 8 | Issue first: `record recover` (`3b53a49f`). | ~290 lines | medium |
| 9 | Issue first: `idle_unload_secs` with the background load. | ~540 lines | low-medium: ONNX is scheduled for removal in 2.0 |
| 10 | Issue first, on top of #1122: final pass as a batch re-decode at stop. Update #1131 to say so, and drop the Parakeet-specific design from it. | new code, ~200 lines | low-medium |
| 11 | Issue first: pre-roll and warm microphone, tied to #651 and #1120. | ~1,000 lines with tests | low: large, and a microphone that stays open needs the maintainer's trust |
| 12 | To `parakeet-rs`: `score_pieces`. Then a voxtype issue for `vocabulary_file`. | 403 lines there | low, and slow |

Also: tell #1128 and #1126 again that either order of merge is fine, and leave #1130 and #1129 as they are. Total owner effort is 4–6 days, spread over weeks.

### 3.3 Where it ends

**End state A: stock `voxtype-bin` + Shuush. Reachable after 3.1, with no upstream change.**

Engine in batch mode. The final text is as accurate as the fork's (same model, full-context decode), and cleanup, context, learning, streamed typing, long pastes, queued takes, the IME commit, field reading, the HUD and Studio all work. Compared with the fork today the owner loses:

| Lost on stock | Comes back when |
|---|---|
| Live words in the pill and in the field while speaking | #1122 and the preview-file PR land |
| Acoustic vocabulary rescoring | `parakeet-rs` takes `score_pieces`, or never |
| Pre-roll and the warm microphone | upstream takes it, or the PipeWire no-suspend test shows it is not needed |
| Idle VRAM unload after 120 s | `idle_unload_secs` lands; until then `on_demand_loading` or a resident model |
| Cancelled-take recovery, audio replay | `record recover` and last-take land |
| Three bug fixes: OSD orphan after a daemon crash (#926), media left ducked (#1128), a freeze behind a wedged notification server | each PR lands; workarounds in 1.2 |

`#925` and the thread-spinning fix do not matter in batch mode.

**End state B: a thin fork, only if the owner will not dictate without live words, rescoring or pre-roll.**

Exactly three topics, rebased on each upstream release:

1. **Buffered streaming with a preview file and the final pass.** Carry #1122's own branch rather than `4c22fe03`, so the patch disappears the day it merges, plus the preview file and the final pass. About 2,000 lines.
2. **Vocabulary rescoring**, with `parakeet-rs` as a patched git dependency instead of a vendored crate. About 1,500 lines in voxtype, 403 in the dependency.
3. **Pre-roll and warm microphone.** About 1,000 lines.

Plus the five open PRs for as long as they stay open (423 added lines together). That is roughly 4,900 lines against 22,288 today, and it no longer touches the output path, the input method or the take queue, which is where most of `daemon.rs`'s 28 conflict hunks come from. (That last point is a reading of the diff, not a measured re-merge.)

Recommended: go to A for Shuush as a product, and for the owner decide B topic by topic from the step 0 measurements. Topic 1 is the one most likely to be worth carrying, and the one with a visible end (#1122). Review the remaining patch set at each voxtype release; a topic with no upstream movement after two releases is either dropped or accepted as permanent.

## 4. Upstream's appetite

**The facts.**

- One maintainer (Pete Jackson) who ships fast: 1.2.2 on 17 Nov, 1.3.1 on 22 Nov, 1.3.2 on 28 Nov. Of the last 200 pull requests, 157 are from outside contributors and 74 of those are open.
- CONTRIBUTING promises a reply in 48–72 hours. The owner's record: #925 and #926 opened 25 Oct, #1128–#1130 on 24 Nov, issues #921–#924 and #1131: **no maintainer comment, label or milestone on any of them.** The only reply on #1131 is from another contributor (sjawhar), pointing at #1122.
- What lands, and how: fixes with tests, cherry-picked onto the release branch with the author kept, then the PR is closed with "Landed for 1.3.2 as …". A closed PR is usually a merged one. sjawhar's #1063 (1,546 lines), #1066 and #1064 landed within 8 to 14 days; so did #1089, #1095, #1103 and #1100.
- What is declined, in the maintainer's words: anything that adds a second runtime ("Voxtype's supported integrations need to keep the single-binary installation model", #1092); duplicates of a PR already under review (#1060).
- Features need an issue first and a place on the roadmap. An opt-in fcitx5 output driver (#1081) got a careful, friendly review in four days and is still open over one question: whether to depend on an add-on voxtype does not ship. OSD style packages are welcome (#1149 was made at the maintainer's suggestion).
- Stated principles (AGENTS.md): backwards compatibility above all, every option reachable from CLI, environment and config, docs in three places, and "don't add configuration for edge cases; three similar lines are better than a premature abstraction". Non-goal: continuous dictation.

**What that means for the fork.**

- **Small fixes will probably land, slowly.** Nothing suggests rejection. The owner's PRs are well formed and signed. They are waiting behind 70 others, and none is on fire for many users. The two with the best case are the ones not opened yet: the notification freeze and the spinning threads.
- **The base feature is being built by someone else.** #1122 is the deferred commit. Supporting it costs nothing and removes the largest topic from any thin fork. A rival PR would be closed as a duplicate, as #1060 was.
- **The Parakeet work is swimming against the roadmap.** "Voxtype 2.0 will remove ONNX Runtime support entirely", with Parakeet moving to GGUF through `transcribe.cpp`. The final pass as written, rescoring through `parakeet-rs`, the thread fix and idle unload all sit on the ONNX path. Upstream may take the small ones for 1.x; it is unlikely to take 2,000 lines of ONNX-only streaming logic. This is why the final pass is proposed above as an engine-neutral re-decode instead.
- **The daemon queue and the input method were never good upstream candidates.** One rewrites the daemon's state machine; the other is 2,000 lines of Wayland protocol code with one known consumer. Moving both into Shuush is better for Shuush anyway, since they then work on every voxtype.
- **Upstream is growing into Shuush's territory.** `dev` has a built-in LLM cleanup (`[output.post_process] backend = "omarchy" | "openai"`, with an edit-list contract), a staged cleanup pipeline on the roadmap (#696), dictation history with a GTK4 window (#209), and per-profile vocabularies. Shuush's own ground is screen and field context, the faithfulness gate, learning from corrections, command mode and Studio. Stay a layer that makes those better; do not race upstream on plain cleanup or plain history.

**Expectation to plan with:** two or three of the small fixes merged within two releases, #1122 merged by someone else, everything larger undecided for months. The architecture above is built so that none of it is required.

## Open questions

1. Is live text while speaking worth a thin fork until #1122 lands? (Decides end state A or B, topic 1.)
2. Does acoustic rescoring still earn its place once Shuush's text-level vocabulary runs on the same takes? Measure on the history corpus in step 0.
3. Does disabling PipeWire source suspend remove the clipped first syllable without pre-roll? Measure in step 0.
4. Should `shuush-ime` be a prebuilt binary in releases, a second AUR package, or both? `shuush-git` is `arch=any` today.
5. In `shuush` delivery mode voxtype's own history shows no output text. Acceptable, or should Shuush write the delivered text back with `voxtype history correct`?

## Appendix A: every fork commit

Oldest first. 73 commits.

| Commit | Subject (short) | Class | Goes to |
|---|---|---|---|
| `d8485461` | Parakeet streaming defaults and delta handling | b | #925, open |
| `4c22fe03` | on_stop streaming commit, live preview file, `--wait` | b | #1122, then preview-file PR |
| `0a52e9a5` | OSD frontends no longer outlive a killed daemon | b | #926, open |
| `89a61c22` | Preview stays up until an on_stop transcript is delivered | b | preview-file PR |
| `a3cc50ae` | Delivered signal; custom styles linger past idle | a | `outcome.json`; HUD adapts |
| `a58271c6` | Drained stop hands the backend the end of the recording | b | check in the #1122 review |
| `31f69d8b` | OSD on the monitor with the focused window | a | `shell.qml` in `dev` |
| `55db9077` | Post-processing cancellable, skippable, switchable | c | Shuush delivery |
| `d28230cc` | Follow Hyprland's focused monitor | a | `shell.qml` in `dev` |
| `1ec2c1ef` | `offset_x`, `offset_y` | e | unused (both 0) |
| `5e423725` | kitsune-hud example | c | `osd/kitsune-hud/` |
| `2d076eda` | Offline final pass for on_stop Parakeet streaming | d | batch re-decode on #1122 |
| `5c134b94` | kitsune-hud: grow from a dot, shimmer, delivered badge | c | `osd/kitsune-hud/` |
| `bc88956a` | kitsune-hud: pen-stroke check, glass | c | `osd/kitsune-hud/` |
| `82ee1f59` | kitsune-hud: check, cancelled and armed states | c | `osd/kitsune-hud/` |
| `91819d7b` | kitsune-hud: width tiers | c | `osd/kitsune-hud/` |
| `fe604e69` | kitsune-hud: raised material | c | `osd/kitsune-hud/` |
| `52d95e76` | kitsune-hud: auto-ranging meter | c | `osd/kitsune-hud/` |
| `9446e6c8` | `VOXTYPE_OSD_HOST` | c | host reads stock files, `[osd] enabled = false` |
| `54eb3cd4` | Final pass split at pauses, decoded while recording | d | with the final pass; `dev` windowing replaces the split |
| `efb95cd5` | Patched wtype build script | c | `shuush build-wtype` |
| `3eb2e087` | Streamed cleanup typed as it arrives | c | Shuush delivery |
| `be8c6494` | `last_take.wav` | b | issue on #529 / #28, PR |
| `a81ece1c` | kitsune-hud: synced with the live style | c | `osd/kitsune-hud/` |
| `83c5cdd6` | ORT threads block between runs | b | new PR |
| `cd8e28c5` | `idle_unload_secs` | b | issue, PR |
| `703bc182` | Background Parakeet load on cold streaming starts | b | with `idle_unload_secs` |
| `c60ae5c6` | No double ALSA enumeration | e | #1127 covers it |
| `f158d10e` | `parakeet_eval` example | e | keep on a research branch |
| `2f756366` | Vendor parakeet-rs 0.3.5 | d | patched git dependency |
| `18c282cc` | Pad final-pass pieces that end mid-speech | b | PR for the batch path |
| `eed94e06` | Skip the final pass when the stream ends cleanly | e | off by default, no use on a GPU |
| `15ed6e61` | Long pauses kept out of the live stream | b | issue, PR |
| `f58300d9` | Acoustic vocabulary rescoring | d | `parakeet-rs` `score_pieces` |
| `7c005fd2` | Review fixes: padding, pause limiter, rescoring | d | with rescoring |
| `77040025` | Ducked media restored when the player re-creates its stream | b | #1128, open |
| `af25be51` | Live preedit via input-method-v2 | c | `shuush-ime` |
| `9614b147` | A take of only filler words ends quietly | b | #1130, open |
| `a8a4189e` | preedit: flush barrier | c | `shuush-ime` |
| `661bf49d` | preedit: release after every result-handler exit | c | `shuush-ime` |
| `8e5b1661` | preedit: keep reading the field after a take | c | `shuush-ime` |
| `f67d1422` | Review findings: preedit privacy, media watch, trim | c | `shuush-ime`; the trim part is #1129 |
| `80827be8` | Review findings: respawn watch, empty takes release the IME | c | `shuush-ime` |
| `b7a29705` | Streamed cleanup records history like the batch path | c | Shuush delivery |
| `89df068e` | No "post_process will not run" warning with on_stop | b | check in the #1122 review |
| `ba48c455` | preedit: remove live text a field kept | c | `shuush-ime` |
| `4806c1e1` | A private take leaves no trace | c | Shuush, `voxtype history delete` |
| `cf5291c2` | preedit: detect a kept preedit from the field's text | c | `shuush-ime` |
| `aefb6974` | `read_field` | c | `shuush-ime` |
| `895e7ae7` | preedit: ask the field for its text | c | `shuush-ime` |
| `74810da1` | `paste_over_chars` | c | Shuush delivery |
| `bb8aebb4` | Long take pasted with streaming cleanup on | c | Shuush delivery |
| `3b53a49f` | Cancelled take kept, `record recover` | b | issue, PR |
| `c330c0e4` | `live_in_field` | c | `shuush-ime` |
| `dd9ec32b` | Old cancelled take removed at daemon start | b | with `record recover` |
| `34d9610b` | Clipboard restore keeps the richest type, newer copy wins | a | `clipboard_restore.rs` in `dev` |
| `42748d86` | Warm microphone, bounded pre-roll | d | issue on #651 / #1120 |
| `5ef3fdd1` | Queue overlapping dictations | c | Shuush delivery queue |
| `5c9a70e6` | `notify-send` gets 3 s | b | issue, PR |
| `9f9aa09d` | Pre-roll doesn't make a tap long enough | d | with pre-roll |
| `5c6be799` | whisper-cli keeps its WAV path unless warm mic is on | d | with pre-roll |
| `e5429c6d` | Queue tests read control files from a given directory | c | dropped with the daemon queue |
| `30848d93` | `[audio] queue_dictations` | c | dropped with the daemon queue |
| `0603abfb` | A queued take starts and cancels like a primary one | c | dropped with the daemon queue |
| `156dc261` | A dead input task is fatal | c | dropped with the daemon queue |
| `1b00c3b0` | At most 3 dictations wait | c | same limit in Shuush's queue |
| `27802e85` | Queued cancel and `--no-post-process` decided in one change | c | dropped with the daemon queue |
| `61876f5d` | `record recover` settles the take's options | b | with `record recover` |
| `c7621700` | Shutdown closes a warm microphone | d | with pre-roll |
| `9be6b224` | Media ducked at exit restored at once | b | into #1128, or #1126 |
| `c198e150` | `warm_mic_secs` and `pre_roll_ms` caps | d | with pre-roll |
| `0ff24f78` | A short tap goes straight back to idle in the state file | b | check on 1.3.2 (it has a `too_short` outcome), then issue and PR |
| `828874e2` | Pre-roll never reaches saved audio | d | with pre-roll |

## Appendix B: how this was checked

- Fork commits: `git log --no-merges upstream/main..kitsune/live`; sizes from `git diff --numstat upstream/main kitsune/live`.
- "Already upstream": `git cherry upstream/dev kitsune/live` (no identical patches), then reading `upstream/dev` for the behaviour: `quickshell/shell.qml`, `src/output/clipboard_restore.rs`, `src/osd/session.rs`, `src/notification.rs`, `src/config/output.rs`, `src/config/load.rs`, `src/config/schema.rs`, `src/cli/record.rs`, `src/cli/config.rs`, `src/cli/history.rs`, `src/output/post_process.rs`, `src/daemon.rs`.
- Interfaces in 1.3.1: checked on `upstream/main` for `fallback_on_empty`, `config schema`, `outcome.json`, the `version` file and `record stop --wait`.
- Merge cost: `git merge-tree --write-tree upstream/dev kitsune/live`.
- Upstream's process and appetite: `CONTRIBUTING.md` and `AGENTS.md` on `dev`; `gh pr list --state all` (200 most recent); `gh pr view` for #925, #926, #1128, #1129, #1130, #1122, #1126, #1127, #1081, #1092, #1060, #1063, #1064, #1066, #1089, #1095, #1100, #1103, #1022, #1149; `gh issue view` for #921–#924 and #1131.
- Not run: no build, no test suite, no change to the running daemon. The delivery handoff (2.3) is read from the code (`process_with_context`, then the output block of `handle_transcription_result_inner`), not exercised. The first task of step 5 is to prove it against a stock daemon in the sandbox: that an empty answer types nothing, how long the daemon stays in `transcribing` afterwards, and what the stock OSD shows for outcome `empty`.
