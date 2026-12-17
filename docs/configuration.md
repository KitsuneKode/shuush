# Configuration

Shuush reads two files in `~/.config/voxtype/`, next to voxtype's own `config.toml`:

- `postprocess.env` — the settings below. Studio's **Settings** tab edits the common ones.
- `secrets.env` — API keys, one per line (`GROQ_API_KEY=...`), mode `600`. Studio's **API keys** popover writes it.

Changes apply to the next dictation; nothing needs restarting.

## Cleanup providers

| Setting | Default | What it does |
|---|---|---|
| `PP_ORDER` | `local` | Providers, from `local` (Ollama), `groq`, `groq2` (a second Groq key, `GROQ_API_KEY2`), `cerebras`, `mistral`, `openrouter`, `opencode`. Local is always tried first (`PP_ROUTE_POLICY`); the cloud ones after it, in this order, only where the route allows. A provider that is down is skipped at once, and one out of quota until its reset ([providers.md](providers.md)). `shuush route` shows what each take kind goes to. |
| `PP_ROUTE_POLICY` | `local-first` | `local-first`: rules alone for short takes and shell commands, the local model for the rest, a cloud provider only as a fallback for a long prompt to an agent. `order`: the providers exactly as `PP_ORDER` lists them, every take to the first one (the behaviour before 2026-12-15). |
| `PP_RULES_MAX_WORDS` | `8` | A take of at most this many words is typed from the rules alone (no model), unless the rules left a self-correction in it, it has a sound-alike hint, or it goes to an email or a document. |
| `PP_CLOUD_MIN_WORDS` | `40` | A prompt of at least this many words to an agent (T3 Code, Claude Code, Codex, ChatGPT…) may fall back to the cloud when the local model does not answer. Nothing shorter, and nothing outside an agent, ever reaches the cloud. |
| `PP_CLOUD_FALLBACK` | `route` | `route` (`hard` is the same): as above. `any`: any take the local model did not answer. `off`: never. |
| `PP_OFFLINE` | `0` | `1`: nothing leaves this computer: no cloud for cleanup, edits, cleanup while speaking, re-cleaning or the hedge, and no cloud warm-up at key-down. Studio's **Local only** sets it. |
| `PP_INTERACTIVE_BUDGET_MS` | `3000` | The whole cleanup of a take the cloud may not clean (every dictation but a long agent prompt): the local model, its retry and the chunks of a long take all fit inside it; nothing is added for a fallback. |
| `PP_CLOUD_RESERVE_MS` | `2500` | For a long agent prompt, the local model stops this long before the deadline so the cloud fallback still fits in `PP_BUDGET_MS`. |
| `PP_POOL` | `order` | `measured`: among the providers not out of quota, the best measured on the test set goes first. |
| `PP_OPENROUTER_PRIVATE` | `1` | OpenRouter routes only to providers that keep no data (`provider.data_collection: deny`). |
| `PP_BUDGET_MS` | `6000` | Time for all providers together on a long agent prompt (15 ms a word more past 100 words, at most 20 s); other takes get `PP_INTERACTIVE_BUDGET_MS`. When it runs out, your words are typed as heard (never lost). |
| `PP_GROQ_MODEL` | `qwen/qwen3.8-27b` | Model for `groq` / `groq2`. |
| `PP_CEREBRAS_MODEL` | `qwen-3.8-27b` | Model for `cerebras` (`CEREBRAS_API_KEY`). |
| `PP_OPENROUTER_MODELS` | two free Gemma models | Space-separated; OpenRouter moves to the next when one is busy (`OPENROUTER_API_KEY`). |
| `PP_OPENCODE_MODEL` | `deepseek-v4.1-flash` | OpenCode Zen model (`OPENCODE_API_KEY`). Zen's free models only answer inside the OpenCode app, so this needs Zen credits. |
| `PP_LOCAL_URL`, `PP_LOCAL_MODEL` | `http://127.0.0.1:11434`, `hf.co/superwhisper/s1-mini-GGUF:Q4_K_M` | Ollama for `local`: S1-mini by Superwhisper, on the CPU (`PP_LOCAL_NUM_GPU=0`). |
| `PP_LOCAL_COMMAND_MODEL` | (none) | The model for edits (`Super+Ctrl+E`, "make this more formal"). S1-mini only cleans dictation, so without one an edit goes to a cloud provider in `PP_ORDER`, or does not run (and says so). Any instruction-following Ollama model. |
| `PP_STREAM_MIN_WORDS` | `60` | With the companion fork's streaming cleanup, dictations at least this long are typed sentence by sentence; shorter ones in one piece. |
| `PP_SPEAKER_BIO` | — | One line about you and what you dictate, given to the model as context. |

See [models.md](models.md) for which provider to pick. `PP_SMART_ROUTE` and `PP_SMART_LOCAL_WORDS` were never read by Shuush; `shuush doctor` names them (and any other option this version does not read) so they can be removed. The route policy above is what they were meant to do.

## Context and privacy

| Setting | Default | What it does |
|---|---|---|
| `PP_APP_CONTEXT` | `1` | Use the focused app's name and window title to recognise project and file names. `0` sends no context from your desktop at all: none of the screen, field, selection or clipboard text below. |
| `PP_SCREEN_CONTEXT` | `1` | Read visible text, the text field you are typing into, and highlighted text (AT-SPI), so names on screen are spelled right. `0` turns off all screen, selection and clipboard context. |
| `PP_CLIPBOARD_CONTEXT` | `1` | Use text you copied within the last 15 seconds (needs the two settings above). A password manager's copy, or a copied word shaped like a password, is never used, and credentials in URLs are removed. |
| `PP_PRIVATE_GUARD` | `1` | Password fields, password managers, sign-in pages and `sudo` prompts: the take is typed exactly as heard, never sent to a model, not saved to history or the clipboard. |

The field you type into, read by an input method (`field_text.json`: the fork's `read_field` / `preedit`, or `shuush-ime`), goes to the model around the cursor (600 characters before, 200 after, redacted) under `PP_SCREEN_CONTEXT`; the window title (addresses and long numbers removed) under `PP_APP_CONTEXT`. See [How cleanup works](how-cleanup-works.md#the-field-you-type-into).

## Formatting and destination styles

| Setting | Default | What it does |
|---|---|---|
| `PP_FORMAT` | `1` | Format the heard words before the model: spoken punctuation, self-corrections, emails, URLs, paths, numbers, dates, times, money and lists ([details](how-cleanup-works.md#before-the-model-formatting)). |
| `PP_STYLES` | `1` | Pick a destination style (chat, email, docs, code, agent) from the app and its window title, and give the model its guide and examples. `0`: the profile decides the prompt, as before. |

### Destination styles

`~/.config/voxtype/styles.toml` (optional) adds apps and sites to a style, or rewrites its guide and examples. A section per style; every key is optional:

```toml
[chat]
apps = ["mattermost-desktop"]      # window classes (exact, or a regular expression)
sites = ["mattermost", "zulip"]    # words in a browser tab's title
guide = "A chat message. Lowercase, no closing period."
shots = [["ok see you at 8", "ok see you at 8"]]   # heard -> typed, up to four
final_period = false               # a one-line message ends without a period

[code]
command_case = true                # a one-line shell command is lowercase, no period
steps = ["punctuation", "entities", "numbers"]   # only these rules before the model, in this order

[email]
recipients = ["Rao Legal"]         # a name in the window title picks this style, in any app
apps = ["org.kde.kmail2"]
replacements = { "kind regards" = "Kind regards", "acme corp" = "ACME Corp." }   # whole words, any case
polish = true                      # after the model: no space before punctuation, sentence capitals, "I"

[docs]
model = false                      # rules only: no provider is asked for this style
```

The steps, in their default order: `punctuation` (spoken punctuation and quotes), `fillers` (um, uh, erm, ah, hmm), `backtrack` (self-corrections), `entities` (emails, URLs, paths, flags), `lists`, `numbers`. A style's `replacements` run after them. With `model = false` the text is typed from the steps, the style's touches and the join alone, like a take no provider answered (it shows as `rules` in history). `polish` is on for every style but `chat` and `code`.

`recipients` is for the people you write to differently from the app's usual style: a Slack DM titled "Rao Legal (DM) - Acme - Slack" under `[email]` gets the email style, and a name under `[chat]` makes an email to that person casual. It only works where the window title names them (Slack, Discord, Telegram and most mail compose windows do; WhatsApp's desktop apps do not).

A broken file is ignored (the built-in styles apply). `shuush doctor` shows the styles in use, and for the ones you changed their steps, whether the model runs, and how many replacements they have.

The per-style steps, the model switch and the replacements follow [Hex](https://github.com/anomalyco/hex)'s Output modes (MIT, © 2026 Christopher Langton): ideas only, no code taken.

## Learning

| Setting | Default | What it does |
|---|---|---|
| `PP_AUTO_LEARN` | `1` | A mishearing seen twice is learned automatically (with guards against ordinary English words). Seen once, it waits in Studio's **Learning Inbox**. |
| `PP_SYNC_REPLACEMENTS` | `0` | Also copy learned corrections into `[text] replacements` in voxtype's `config.toml`. Off: the running daemon reads that table only when it starts, and applies it in every app without context, while the cleanup already applies `corrections.tsv` on every take. A rule whose heard words are all ordinary English ("way bar", "four four") is never copied, and outside a fix you typed yourself (`shuush learn fix`) it is a hint for the model, not a blind rewrite. |
| `PP_WATCH_EDITS` | `1` | For a few minutes after a take, a name you fix by hand in that field counts as a mishearing. Reads the field through AT-SPI, or through an input method (that also covers Electron apps): Shuush's own (`PP_IME=shuush`, below), or the [companion fork](voxtype-fork.md)'s with `read_field = true` or `preedit = true` under `[output]`. |

### Sounds like

`~/.config/voxtype/sounds-like.tsv` says how your own words get misheard: a term, a tab, then what the recogniser hears instead, separated by commas.

```
kuwai	kawaii, kowai
shiori	shee or ree
```

Each heard phrase is written as its term before the model sees the text: whole words only, any spacing between a phrase's words, in the case you said it ("Kawaii" at the start of a sentence becomes "Kuwai") unless the term has capitals of its own. Shuush refuses any phrase containing a negation or a number. It also refuses phrases made up entirely of function words, such as "of the" or "she or he", regardless of length. Edit it in Studio (**Rules → Sounds like**), try it in **Try**, or from a terminal: `python3 ~/.local/share/shuush/libexec/shuush_sounds_like.py add kuwai "kawaii, kowai"`.

## Typing

| Setting | Default | What it does |
|---|---|---|
| `PP_SMART_JOIN` | `1` | Fit a dictation into the text already in the field: a leading space when it continues a line, lowercase when it continues a sentence (names keep their capitals), no closing period when text follows the cursor on the same line, a list item written like the one above. Reads the input method's field text, else the AT-SPI text before the caret. When voxtype says you typed, clicked or moved the pointer since the last take (`VOXTYPE_USER_ACTED_SINCE_LAST_TAKE=1`, the companion fork's `ext_idle_notifier_v1` watch), only text read for this take counts, never a field file left from before it; on `0` or without the signal it joins as always. Needs `trim = false` under `[output.post_process]` in `config.toml`. |
| `PP_KEEP_ON_CLIPBOARD` | `1` | Also put each dictation on the clipboard, so it is never lost. The copy waits until the daemon has typed or pasted the take (its paste owns the clipboard until then). `0` leaves your clipboard alone. |
| `PP_CLIP_WAIT_MS` | 4000 + 15 per character, at most 25000 | How long that copy waits for the daemon's delivery before copying anyway. |
| `PP_RELEASE_TAIL_MS` | `200` | Keep recording this long after you release push-to-talk, so the last syllable is not clipped. Skipped when the daemon has voxtype-fork's adaptive `release_tail_ms` (`shuush caps has release_tail_ms`) and it is set (in `[audio]` or as `VOXTYPE_RELEASE_TAIL_MS`), which does this natively. A daemon without it ignores both, so the tail applies. |

To press Enter after a dictation, end it with the word "submit" and set `smart_auto_submit = true` under `[text]` in `config.toml` (a voxtype feature; in `PP_DELIVERY=shuush` mode, use `PP_SMART_AUTO_SUBMIT=1` in `postprocess.env` instead).

## Speed

| Setting | Default | What it does |
|---|---|---|
| `PP_DAEMON` | `0` | Run the cleanup's Python steps (the gate's `prepare` and `constrain-finish`, the terminal command check, timing marks, the take's vocabulary at the press, …) in `shuushd.service`, one warm process, instead of starting Python for each. The output is byte-identical; a step runs as a command whenever the service is down, slow or out of date. Needs `shuush-call`, which `./install.sh` builds when `rustc` is installed. `shuush doctor` reports it. See [shuushd.md](shuushd.md). |

## Sound clips (`PP_SOUND_CLIPS`, off by default)

Sounds you make while dictating (a growl, "bonk") become WAV clips with a placeholder in the text ("[bonk]"), attached in T3 Code, as paths in a terminal, a receipt elsewhere. Needs the companion fork's kept take audio; word times from its warm model need `PP_DELIVERY=shuush`. See [Sound clips](sound-clips.md).

| Setting | Default | What it does |
|---|---|---|
| `PP_SOUND_CLIPS` | `0` | Turn sound clips on (Studio: **Settings → Cleanup → Sound clips**). |
| `PP_SOUND_CLIPS_MAX`, `PP_SOUND_CLIPS_MAX_MS` | `6`, `3000` | Most sounds a take, longest clip. |
| `PP_SOUND_CLIPS_DAYS`, `PP_SOUND_CLIPS_MAX_MB` | `7`, `200` | Retention of `~/.local/share/shuush/clips/` (`shuush clips`). |
| `PP_SOUND_CLIPS_AGENT` | `attach` | `path`: type the clips' paths into T3 Code instead of attaching them. |

## Shuush delivery (`PP_DELIVERY=shuush`, opt-in)

By default (`PP_DELIVERY=daemon`), `voxtype-postprocess.sh` prints the cleaned text back to `voxtype` and `voxtype` types or pastes it. Setting `PP_DELIVERY=shuush` hands each take to Shuush's ordered delivery service (`shuush-deliver.service`) and returns empty stdout so stock `voxtype` (with `fallback_on_empty = false`) goes idle immediately after recognition.

| Setting | Default | What it does |
|---|---|---|
| `PP_DELIVERY` | `daemon` | `daemon` (voxtype delivers) or `shuush` (Shuush's ordered queue delivers). Degrades to `daemon` automatically if the worker is unreachable or `fallback_on_empty` is not `false`. |
| `PP_PASTE_OVER_CHARS` | `300` | In `shuush` delivery mode, non-private takes longer than this many characters are pasted instead of typed (`0` = always type). Private takes never use the clipboard. |
| `PP_STREAM_TYPING` | `1` | Stream-type verified sentences as cleanup arrives when the target supports it (non-private, focused, `>= PP_STREAM_MIN_WORDS`, within `PP_PASTE_OVER_CHARS`). |
| `PP_PASTE_KEYS` | `auto` | Paste shortcut: `auto` (`ctrl+shift+v` for terminals, `ctrl+v` elsewhere), `shift+insert`, `ctrl+v`, `ctrl+shift+v`, or `super+v`. |
| `PP_AUTO_SUBMIT` | `0` | Press Enter after every non-empty delivered take (replaces `[output] auto_submit`). |
| `PP_SMART_AUTO_SUBMIT` | `0` | Strip a trailing "submit" and press Enter (replaces `[text] smart_auto_submit`). |
| `PP_APPEND_TEXT` | `""` | Append a suffix string to every delivered take (replaces `[output] append_text`). |

Switching on: set `PP_DELIVERY=shuush` in `~/.config/voxtype/postprocess.env`, run `shuush wire`, enable `systemctl --user enable --now shuush-deliver.service`, and restart `voxtype`. Switching off: set `PP_DELIVERY=daemon` and run `shuush wire` (which restores any `auto_submit`, `smart_auto_submit`, and `append_text` keys from `~/.config/shuush/wired.json`). `shuush doctor` shows which mode is active, and `shuush stats latency` prints per-stage p50/p90/p95 latency breakdowns.

### Shuush's input method (`PP_IME`, off by default)

`PP_IME=shuush` hands the focused field to `shuush-ime`, a small helper Shuush starts for each take (build it with `shuush build-ime`; check it with `shuush build-ime --check`). It needs a compositor with input-method-v2 (Hyprland, Sway, niri) and a field with text-input-v3; anywhere else the take is typed as before.

- It binds as the input method only while a take is live, and for up to two minutes after on the field the text went into (so smart join and learning from your fixes can read it), then exits. At rest it is not running, so fcitx5 or ibus keep the seat. A seat they already hold means typing, as without it.
- With the companion fork's live text (`streaming_preview_file = "auto"`), the words heard so far show underlined in the field, the last ~240 bytes of them; `live_in_field` tells the pill to leave them out. A password or PIN field never shows them: `sensitive_field` appears instead and the take is private.
- The final text goes into the field in one input-method commit, with no keys typed, when the daemon takes an empty answer as "nothing to type" (`fallback_on_empty = false`, which `shuush wire` sets). Text with newlines, a `terminal` / `chat` / `command` profile take and a private take are typed as before, after the live words are gone.
- It reads the field into `field_text.json`, like the fork's `read_field`, also in Electron apps.

Turn it on with `PP_IME=shuush` in `postprocess.env`, then `shuush wire` and `systemctl --user restart voxtype`: wire turns the daemon's own `[output] preedit` and `read_field` off (two input methods cannot share a seat) and records them; with `PP_IME` off again, `shuush wire` gives them back.

To press Enter after a dictation, end it with the word "submit" and set `smart_auto_submit = true` under `[text]` in `config.toml` (a voxtype feature).

## In `config.toml`

`shuush wire` (or `./install.sh --wire-config`) sets these up, after a timestamped backup. The keys are written with `voxtype config set` (validated, comments kept) and `shuush wire --dry-run` prints what it would set without writing anything. Shuush records the value each key had before, and the one it set, in `~/.config/shuush/wired.json`; `shuush unwire` puts every key back the way it was (a key you changed since stays yours unless you pass `--force`), and `shuush wire --status` and `shuush doctor` report one that changed. The profile lines are the one exception to `voxtype config set`, because voxtype has no settable key for a profile: they are edited in `config.toml` directly, as exact line changes the record can undo.

```toml
[output.post_process]
command = "~/.local/share/shuush/libexec/voxtype-postprocess.sh"
timeout_ms = 20000
trim = false   # keep smart join's leading space; Shuush trims the model's own

[profiles.terminal]   # terminals and editors: commands and code kept verbatim
post_process_command = "~/.local/share/shuush/libexec/voxtype-postprocess.sh terminal"
# [profiles.chat] and [profiles.command] likewise
```

With the [companion fork](voxtype-fork.md), `streaming = true` under `[output.post_process]` types long dictations sentence by sentence as the cleanup streams (stock voxtype types the whole cleaned text at once).

## The pill

How the KitsuneHud pill shows a take. A shell that draws the pill itself
(kuwai: Settings → Dictation words) says so in
`$XDG_RUNTIME_DIR/kuwai/voxtype-pill.json`; without one, set it in the OSD's
environment:

| `VOXTYPE_OSD_PILL` | While you speak |
|---|---|
| `ticker` (default) | The field shows the words; the pill sits on the line under the target window, reaching at most 8 px into it, with only the newest words on one line at every text size. A window with no room under it (maximised, fullscreen) gets it just inside its bottom-right corner, clear of a terminal's prompt and a centred composer. When the window moves, the pill glides with the host's ring on the same spring (`glide` in the host's file; none with reduced motion). Where the field can't show the words it opens to the whole take. Needs a host that knows the window; otherwise it stays at the bottom of the screen. |
| `field` | The field shows the words (voxtype's `[output] preedit = true`); the pill shows them only where the field can't, after a short wait for the field's marker. |
| `words` | Every word in the pill, the newest sliding in and the oldest fading out at the top left. Meant for `preedit = false`, so the words are in one place. |
| `status` | The pill never shows words: the level, the state and the time. The host shows a terminal's words in a caption on the window. |
| `island` | Only from a host: the pill stays hidden and the host shows the take itself (kuwai's island: the state, the time, where it goes, and the words only where the field can't). It holds only while the host named in `$XDG_RUNTIME_DIR/kuwai/voxtype-host.pid` is running; a host that died leaves the wishes behind, and the pill shows in its own style again (`VOXTYPE_OSD_PILL`, else the ticker). |

`VOXTYPE_OSD_TEXT_SCALE` (1 to 2) enlarges the pill's text and its room with it.
A host may also send `palette` (`listening`, `writing`, `done`, `warn`, `bad`, each `#rrggbb`): the pill's bars, dot, check and warnings then take the host's colours, so its own island and window ring match the pill. Anything missing or malformed keeps the pill's own colour.
Every style but `field` also lays the bars down into one breathing line between
words, glows behind them with your voice, and says "Too quiet · speak up" in
amber when three seconds pass with sound but no words.

### Every take, every ending

The pill shows the Do key's commands too. With KitsuneHud as the OSD, a held Do
runs with the OSD on (any other OSD keeps `--no-osd`; `SHUUSH_DO_OSD=0|1`
forces it): the pill listens in the writing colour, shows the words heard,
scans while they are matched, then says the result ("Pressed Enter", "Didn’t
catch that" with the words, "Sent · T3 Code" for a tap). It reads
`do.json` for that; the wording and colours are `osd/kitsune-hud/pill.mjs`
(tests: `bun test tests/hud`).

Every ending has its line, its colour and a mark the meter gathers into:
typed, "Copied · paste it", "Kept · the window changed" (with **Bring it back**),
"Private · not typed", "Couldn’t write that out", "Couldn’t type it",
"Stopped · nothing typed" (the daemon went away mid-take), "Didn’t hear
anything", "Cancelled · nothing typed". With queued takes on, "+1" beside the
clock counts a take still being written.

A card that asks first ("Close kitty?", "Allow which?", "Do it in T3 Code?",
"Did you mean …?") shows its buttons and stays for its whole time; a click
runs `shuush do answer ASK OPTION` or `shuush do leave ASK` with the card's own
ids. While buttons show, the pill takes the pointer over them only. A private
field, or a host that says its screen is shared (`hide` in the host's file),
shows no words, names or asks: a numbered card shows its numbers.

When a take hears nothing, the pill asks `shuush mic --json` once and says why
in plain words ("Your microphone isn’t reaching dictation", "Your microphone is
muted") with **Open Sound**: the host's own Sound panel when it watches
`$XDG_RUNTIME_DIR/kuwai/voxtype-pill-ask`, else `shuush mic --open` (a mixer).
`shuush doctor` runs the same check.

A host's key binds may write `<kind> <n>` (`hold`, `release`, `toggle`,
`command`, `cancel`) to `$XDG_RUNTIME_DIR/kuwai/vox-press` before any helper
runs: the pill answers in a frame and adopts the take when the daemon says so.
`contrast` in the host's file makes the glass solid and the text stronger;
`still` is reduced motion.

## The Do key's commands

Hold the Do key (kuwai: F10; `shuush do press` / `shuush do release` on any compositor) and say a command; let go to do it in the window that had focus when you pressed. The grammar is closed (`shuush_command.py list`): send, new line, new paragraph, scratch that, undo, redo, press *key* (enter, escape, tab, shift tab, control *letter*, arrows, page up/down, F1 to F12, "… three times"), go to *app or window*, workspace *n*, next / previous window, scroll up / down / to the top / bottom, copy that, paste, cut that, delete last word, delete *n* words, delete the last sentence, delete the line, select all, close window, next agent, what can I say, confirm, no, cancel, and a number to choose. Beyond those, the desktop: screens, workspaces, windows, apps, kuwai's panels, media and hardware, and any kuwai shortcut by its description (docs/VOICE-COMMANDS.md has them all). Anything else does nothing; the words go to `~/.local/state/shuush/do-misses.jsonl` (never from a private field). A near miss is offered back as a card ("Did you mean …?"); tapping Do does it and keeps the alias. A line `heard<TAB>means` in `~/.config/shuush/command-aliases.tsv` (or `shuush do teach HEARD MEANS`) makes words mean a command from then on.

| Variable | Default | |
|---|---|---|
| `SHUUSH_TAP_MS` | 300 | shorter is a tap (send), longer a hold (a command). A tap sends once per take, within 60 s of the take being typed; in a kitty that listens for remote control, only into the pane the take went into |
| `SHUUSH_DO_ARM_MS` | 180 | how long after the press the command take starts recording, so a tap never starts one |
| `SHUUSH_DO_ASK_MS` | 6000 | how long a card waits for an answer, counted to the key-down of the take that answers it. Closing, quitting and Ctrl+C / Ctrl+D into a terminal are answered only by voice ("yes"), never by a tap; a key whose window lost focus asks first ("Do it in …?"), and while a kuwai panel that takes the keyboard is open (the launcher; kuwai writes `$XDG_RUNTIME_DIR/kuwai/keys`) no key is pressed, no tap sends and shuush's delivery keeps the take instead of typing. A command take never released stops after 20 s |
| `SHUUSH_DO_COMMANDS` | 1 | 0: a hold does nothing and says so |
| `SHUUSH_DO_ADAPTER` | auto | `hyprland`, `sway`, `niri` or `key` |
| `SHUUSH_DO_KUWAI` | 1 | 0: never use kuwai's binds or shell, only the compositor and the usual tools |
| `SHUUSH_DO_ACT` | 0 | 1: a command the act grammar parses whole (several steps, "come back here", "undo that") runs through kuwai's `kuwai act` executor, with each step's check on the pill (docs/VOICE-COMMANDS.md, "Several steps, through kuwai act"); anything else keeps the grammar below |
| `SHUUSH_KUWAI_BIN` | `kuwai` on `PATH` | the kuwai CLI `SHUUSH_DO_ACT` asks |

### Agents by voice

With kuwai (its `kuwai-agents`; `SHUUSH_AGENTS_BIN` names another), the Do key reaches your agents: kitty panes kittymux sees, T3 Code threads and the desktop agents kuwai's Agents panel lists. The list is taken when the command take starts, so "allow" answers what was pending as you began to speak; the island shows that approval (who, the tool, the command) while you hold the key.

| Say | Does |
|---|---|
| allow · deny | The approval in the kitty pane you pressed over. Anywhere else (another app, another pane, T3 Code), a numbered "Allow which?" card, even for one; say its number. "allow" always raises a card with the ask written out ("Allow?", "· it can't be undone" when it would destroy); say "yes" or "allow" again. deny needs no card |
| deny claude · allow kuwai | One of several, by its agent's name or project (a misheard name still finds it by sound). "allow 2" raises the numbered card: a number answers only a card that shows it |
| allow always | T3 Code's allow for the session. Asks once more |
| agent 3 · go to agent kuwai · go to kuwai claude | The agent the island and the Agents panel number 3, or by name. "go to *name*" means an agent only when it names one and no app |
| tell codex run the tests again | Preview the recipient and exact message. Say yes or click to send to that kitty pane without moving focus. Private takes, ambiguous recipients, pending approvals and messages too long to preview are refused |
| stop claude · stop agent | Escape to that agent (kitty panes). Asks first |
| status · what are agents doing | Who needs you and who works, in the island. `SHUUSH_DO_READ_STATUS=1` (environment or `postprocess.env`) also reads it aloud |
| slash compact · slash clear | Preview the command, then say yes or click to send. Switching windows or a new approval cancels the send |

Every answer carries the request's own id: kuwai re-reads the request before it answers and does nothing when the id no longer matches (the prompt changed while you spoke, it was answered elsewhere, the agent is gone). "allow always" and a command that can destroy something (rm -r, git push --force, sudo, …) raise a card that only a spoken "yes" / "confirm" (or a click) answers: a tap on Do never answers an agent, and "yes" on a card of several asks for the number. An ask whose text can't be read whole, that doesn't fit on the island (80 characters with the agent's name), or that is an edit showing only a path is never answered by voice ("Can't read it all · go to it"). allow, deny, allow always, stop and tell act only on the agents captured when Do went down: when that capture failed, nothing is done and the island says "Say it again". Every card has its own id: a click names the card the island shows (`shuush do answer ASK OPTION`, `shuush do leave ASK`), a tap or a spoken yes / no / number the card that was up when Do went down; when another card has taken its place, nothing is done ("That question changed"). "scratch that" in a terminal acts only where the take can be read back at the caret; otherwise it does nothing ("Can’t undo here"). `do.jsonl` keeps the action and the ids (`ref`: `kitty:w123.4#<request id>`), never what was asked or said.

Command takes need the fork (`shuush caps has command_take`): its `record start --no-post-process` is what keeps them from ever reaching the typing path. Run `shuush wire` once after updating to give them the `[profiles.do]` vocabulary; with a fork that reads a profile's terms file again at each take (`shuush caps has profile_vocab_reload`), wire also sets `terms_file` to `$XDG_RUNTIME_DIR/voxtype/do-vocabulary.json`, which `shuush do` rewrites at each command take with the apps, window titles and shortcuts there are now (run wire again after updating from a shuush that kept it in `~/.local/state/shuush/`).
