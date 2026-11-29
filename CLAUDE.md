# Shuush — Local GPU Voice Dictation Companion Layer on voxtype

## Architecture

Shuush is an MIT-licensed Linux/Wayland intelligence, context, safety, and UI layer built on top of `voxtype` (and optionally enhanced by the companion `~/Projects/voxtype-fork` build).

### Repository Layout
- `bin/shuush` — User CLI (`studio`, `doctor`, `caps`, `wire` / `unwire`, `recover [--list|N]`, `do`, `build-wtype`, `build-ime`, `toggle`, `learn`, `bench`, `stats`, `services`, `uninstall`)
- `ime/` — `shuush-ime`, the only compiled part (Rust; libc, serde_json, wayland-rs): the fork's input method as a helper the toggle starts for a take (`PP_IME=shuush`, off by default). Live words as preedit from a live-text source, the final text in one commit, `field_text.json`, `live_in_field` / `sensitive_field`. Control socket `$XDG_RUNTIME_DIR/shuush/ime.sock`; exits when idle. Test with `cargo test` (fakes and a private in-process compositor, never the live seat) and `cargo clippy --all-targets`
- `install.sh` — Zero-sudo installer & live-sync script (`~/.local/share/shuush`, `~/.local/bin/shuush`, systemd user services, KitsuneHud OSD)
- `libexec/`
  - `shuush_caps.py` / `shuush-caps` — Capability probe: what the daemon's own voxtype binary supports (`config schema --json`, `--help` probes), cached per binary path + mtime in `$XDG_RUNTIME_DIR/shuush/caps.json`. Every use of a fork-only feature asks it (`shuush-caps has CAP`) and degrades on stock
  - `shuush_wire.py` — `shuush wire` / `unwire` / `wire --status`: writes Shuush's keys with `voxtype config set`, records old and new values in `~/.config/shuush/wired.json`, restores them exactly. Never hand-edit config.toml (profiles are the one exception: voxtype has no settable profile key)
  - `shuush-build-wtype.sh` + `wtype-key-gap.patch` — build/check the patched wtype
  - `shuush-build-ime.sh` — build/check `shuush-ime` (`cargo build --release --locked`, into `~/.local/bin`)
  - `shuush_bench.py` / `shuush_bench_data.py` — `shuush bench`: read-aloud prompts, `record`/`import`/`public` clips, `run` (offline `voxtype transcribe` per model and option set, scored for WER, names, numbers, negations, last-word loss, peak VRAM; `--cleanup` only on request), `models` (Hex/voxtype candidates). Docs: `docs/accuracy-bench.md`. Never runs the daemon, never writes `~/.config/voxtype`
  - `shuush_reliability.py` — The take journal (`$XDG_STATE_HOME/shuush/outcomes.jsonl`: a `start` row per take, then its receipt), receipts Shuush writes itself (cancel; `settle` after a stop: nothing heard, silent microphone, daemon died), `shuush stats reliability` with the true denominator, `shuush recover --list`
  - `shuush_do.py` — The Do key (`shuush do press|release|tap|say|confirm|dismiss`, docs/VOICE-FIRST.md phases 1 and 2): a tap sends Enter into the last take's own window (Hyprland `send_shortcut` by address; sway/niri + `wtype` only while focused), after the take's receipt says it was typed. A hold is a command take: `voxtype record start --file=<take>/heard.txt --no-post-process --profile do` (no typing, no preedit; fork cap `command_take`), the target window captured at key-down, armed after `SHUUSH_DO_ARM_MS` (180); at release the words are routed (keys by window, focus, workspace, close, kuwai's `agents go`), destructive ones raise a card (`do_ask.json`, 6 s; a tap or "confirm" answers). Receipts in `$XDG_RUNTIME_DIR/voxtype/do.json` (the island) and `do.jsonl` (counts, no text); misses in `do-misses.jsonl` (never private). Command take dirs carry a `command` marker and stay out of the journal
  - `shuush_agents.py` — Agents by voice (phase 3): a grammar module the router asks before the core grammar (allow / allow always / deny by the request's id, agent *n*, go to an agent, tell, stop, status, slash). Agents and answers through kuwai's `kuwai-agents` (`SHUUSH_AGENTS_BIN`), captured at key-down in the take's `agents.json`; cards only a voice answers (`voice`)
  - `shuush_command.py` — The closed command grammar (whole utterance or a miss), its vocabulary (`[profiles.do]`, written by `shuush wire` on the fork) and the owner's aliases (`~/.config/shuush/command-aliases.tsv`, `heard<TAB>means`)
  - `shuush_voice.py` — `shuush stats voice`: voice share (spoken actions ÷ spoken + the desktop's counted binds, kuwai's `bind-counts.tsv`) and prompt text by voice (terminal dictation ÷ the terminal agents' own prompt logs, lengths only)
  - `voxtype-toggle.sh` — Push-to-talk / tap-for-handsfree / command-mode launcher; captures target window, primary selection, clipboard baseline, and background AT-SPI/kitty screen+draft context at record start
  - `voxtype-postprocess.sh` — Cleanup pipeline (`[output.post_process]`), DATA-framed prompt, failover chain (`local`, `groq`, `groq2`, `cerebras`, `opencode`, `openrouter`), budget control, streaming support, clipboard leak guard, and history/review dispatch
  - `voxtype_pp_gate.py` — Single-call deterministic `prepare` batch (privacy guard, hallucination strip, snippets, sure-name `hard_apply`, secret redaction, XML tag neutralization, screen terms, hints), anti-paraphrase span gate (`constrain` / `constrain-check` with negation, digit, numeric-value, and first-person invariants), vocabulary `finish`, and `fallback_clean`
  - `shuush_format.py` — Deterministic formatting around the model (`pre_llm`: spoken punctuation, self-corrections, emails/URLs/paths/flags, numbers/dates/times/money, lists; `post_llm`: destination touches, entity spellings), destination styles (`resolve_style`, `~/.config/voxtype/styles.toml`), the field (`read_field`, `field_block`, `join`). Pure and fast; called from the gate's `prepare` and last step, and from `shuush_deliver.apply_smart_join`
  - `voxtype_pp_stream.py` — Sentence-level SSE streaming aligner + span gate + invariant guard
  - `voxtype_screen_ctx.py` — Bounded AT-SPI2 reader for focused draft text, text before the caret (smart join), visible screen text, the focused field (edit watcher), and the field's privacy: `private` unless the field is known (a focused editable text-like AT-SPI node, a terminal whose ptys are not at a no-echo prompt, or a `PP_TEXT_APPS` editor with no tree); a password field by role or `text-input-type`. The toggle writes the take's `privacy` (`pending`, then `known:*`, `unknown:*` or `private`) before reading the selection, clipboard or screen; postprocess waits for it, lets the input method's `field_text.json` know an unknown field, and checks `pp_private` before every provider call
  - `voxtype-llm-proxy.py` — Persistent warm-TLS HTTP proxy with multi-key 429 failover, two pooled connections per upstream, `/warm?hold=S` for a long take, and an `/openrouter/v1` route
  - `shuush_speed.py` + `shuush_speed_hook.sh` — Speed paths (docs/speed.md): already-clean takes skip the model (gate `prepare`), speculative cleanup while speaking (`PP_SPECULATIVE=1`; the toggle starts it, `speed_context` stitches at stop), fast-model routing (`PP_FAST_MODEL`), two-part paste for long streamed takes in Shuush's delivery
  - `voxtype_learn.py` — Grounded phonetic self-learning (`corrections.tsv`, `learn-candidates.json`, `learn-rejected.json`, `config.toml` `[text]` replacement sync)
  - `voxtype-review.py` — History writer (`history.jsonl`), swap tally, starts the edit watcher, review notifications
  - `voxtype_edit_watch.py` — Re-reads the target field for 5 min after a take; names you fix by hand go to `voxtype_learn.tally` (`PP_WATCH_EDITS`)
  - `voxtype-studio.py` — Native GTK4 + Libadwaita Studio (History + overlay Inspector, Insights, Learning Inbox, Vocabulary, Snippets, Settings)
  - `voxtype-live-osd.sh` / `voxtype-outline.sh` / `voxtype-waybar.sh` / `voxtype-cancel.sh` — OSD watcher, Hyprland border indicator, Waybar widget, cancel helper
- `osd/kitsune-hud/` — Quickshell HUD pill (`KitsuneHud.qml`, `voxtype-osd.toml`)
- `config/` — `postprocess.env.example` and starter config templates
- `tests/eval/shuush_eval.py` — Formatting/context evaluation on the owner's own cases (`tests/eval/cases.local.jsonl`, gitignored; copy in `~/.local/state/shuush/eval/`): `run` (offline, or `--live` with the owner's providers, paced and budgeted via `results/calls.log`), `score [--judge]`, `compare BEFORE AFTER`, `bench` (pre-model latency). See `docs/evaluation.md`
- `tests/test_sandbox.sh` — Isolated multi-environment sandbox test suite (never touches live `~/.config/voxtype`)
- `packaging/aur/shuush-git/` — AUR `PKGBUILD`, `.SRCINFO`, install script
- `web/` — Astro marketing & documentation site (`https://shuush.kitsunekode.in`, deployed on Cloudflare Pages)

### Companion Fork (`~/Projects/voxtype-fork`)
Branch `kitsune/pill-preview` adds the live pill preview (`streaming_commit = "on_stop"`), the Parakeet full-context final pass, CUDA idle VRAM unload, and non-spinning ONNX threads. `kitsune/hex-asr` builds on it with the Hex-derived ASR work (final-pass padding, pause limiting in the live stream, acoustic vocabulary rescoring from `vocabulary.txt` + `corrections.tsv`); `kitsune/live` adds the input-method-v2 live preedit (`[output] preedit`, `preedit` cargo feature) and media restore that survives players re-creating their stream; the installed build comes from `kitsune/live`. Build the GPU variant with `CARGO_TARGET_DIR=target/cpu` too when adding the `preedit` feature (the GPU `target/` would rebuild whisper-rs-sys, which needs libclang). Build with the cached `target/` dirs only (no libclang here) and `ORT_DYLIB_PATH` pointing at `~/.local/lib/voxtype-fork/libonnxruntime.so` for tests.

### Testing
Run the full isolated test suite before committing:
```bash
bash tests/test_sandbox.sh
python3 -m pytest -q tests
```
Nothing in the tests runs the real voxtype: `tests/fixtures/fake-voxtype` answers from the real stock and fork `config schema --json` keys (`tests/fixtures/schema-*.json`), and the scripts reach it through `SHUUSH_VOXTYPE_BIN`.
