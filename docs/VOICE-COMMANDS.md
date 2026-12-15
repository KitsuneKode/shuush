# Voice commands

Hold the Do key (F10 on kuwai), say a command, let go. It is done in the window
you were in when you pressed. Nothing said this way is ever typed: if the words
are not a command, nothing happens and the island says what it heard.

Talk (F9) writes. Do (F10) does. A tap of Do sends what you just dictated, or
answers the card the island is showing.

## What you can say

The full list, searchable, is in the island: say **"what can I say"**, or open
Settings → Dictation → Voice commands. `shuush do list` prints it.

| Area | Say |
|---|---|
| Writing | send · new line · new paragraph · scratch that · undo · redo · copy that · paste · cut that · select all · delete last word · delete three words · delete the last sentence · delete line · press escape · press control c · press up three times · scroll down / up / to the top |
| Going places | go to Zen · switch to T3 Code · next window · previous window · next agent · go back |
| Screens | next monitor · the other monitor · previous monitor · monitor 2 · the second screen · laptop screen · main screen · the Acer screen · focus the left screen · the big screen · move this to monitor 2 · move this to the other screen · move this to the big screen |
| Workspaces | workspace 4 (this screen's) · monitor 2 workspace 3 · workspace 3 monitor 2 · workspace 3 on the laptop screen · second monitor workspace three · move this to workspace 4 (you follow) · send this to workspace 4 (you stay) · move this to workspace 4 on the laptop screen · send this to monitor 1 workspace 5 · next / previous workspace · empty workspace · last workspace |
| Windows | fullscreen · maximise · float this · tile this · pin this · unpin this · centre this · bigger · smaller · wider · narrower · taller · shorter · focus left / right / up / down · swap left / right · minimise this · restore · scratchpad · move this to the scratchpad · close this window (asks) |
| Apps | open Firefox · launch Spotify · start Discord (goes to its window when it is open; with kuwai, its launcher opens it, so an app hidden in the tray comes back) · new terminal · new Zen window · close Spotify (asks) |
| Shell (kuwai) | open the launcher · search for *words* · notifications · clipboard · open settings · keyboard settings · open Wi-Fi · open Bluetooth · open sound · open displays · open agents / usage / system / cleanup / meetings / media / calendar / themes / shortcuts · close the panel · screenshot · screenshot this window · screenshot the screen · screenshot everything · lock the screen |
| Music (Cider) | play song River on Cider · play album Abbey Road on Cider · play the artist Queen on Cider · next · like this song · what's playing · pause on Cider |
| Media and hardware | play · pause · next track · previous track · volume up · volume down · volume up three times · mute · unmute · mute the mic · brightness up · brightness down · do not disturb · turn off do not disturb |
| Any shortcut (kuwai) | run *what the shortcuts sheet calls it*: "run next wallpaper", "run picture in picture next corner". The description alone works too when only one shortcut has it: "next wallpaper", "mission control", "emoji", "caffeine" |
| Editing what you highlighted | make this more formal · more casual · shorter · fix the grammar · translate this to Hindi (any language) · turn this into bullets · make this a table · rephrase this · summarize this · proofread this |
| Agents | allow · deny · allow always · agent 3 · go to agent kuwai · tell codex *words* · stop claude · status · slash compact (docs/configuration.md, "Agents by voice") |
| Answering | confirm · yes · no · cancel · never mind · one · two · the second one |

Numbers can be said as words or digits ("workspace four", "workspace 4",
"the fourth workspace"). "Please", "um" and "now" around a command are ignored.

### Screens and their workspaces

Screens are numbered the way the island shows them: from the left (then from
the top), so with the laptop on the left and a monitor on its right, "monitor
1" is the laptop and "monitor 2" the monitor. "Left" and "right" are the
leftmost and rightmost screens. "Laptop" is the built-in panel, "main" and
"external" the first other screen, "big" the largest, and a screen can be
named by its maker, as the island labels it ("the Acer screen").

With kuwai, each screen has its own workspaces 1 to 10 (its pills). "Workspace
3" is this screen's third; "monitor 2 workspace 3", in either order and with
or without "on", is the second screen's third, focused there. A screen said
without its number or name ("monitor workspace 2") is not guessed. What the
recogniser writes for "monitor" right before a number ("Monday two", "pointer
one") is heard as monitor.

## Editing the highlighted text

Highlight some text, hold Do and say how to change it: "make this more
formal", "shorter", "fix the grammar", "translate this to Hindi", "turn this
into bullets". It runs the same edit as Super+Ctrl+E (the cleanup's command
mode, with the highlighted text as what to rewrite) and types the result over
the highlight, in the window you were in.

- Nothing highlighted: nothing is done, and the island says "Select something first".
- In a terminal ("Not in a terminal"), or in a field that may be private (a
  password field, a sign-in page, one nobody can tell), nothing is read or sent.
- If focus moved while the edit ran, it is not typed ("Not typed · focus moved").
- "Shorter" on its own is also the window command: it edits only when something
  is highlighted.
- The highlight is the primary selection. An app that keeps an old primary
  selection after you click away could make an edit insert instead of
  replace; highlight again if that happens.

## What asks first

Closing a window or an app, quitting, killing, logging out and anything else
that can't be taken back raises a card answered only by voice: say "yes" or
"confirm" within six seconds of pressing Do ("no" leaves it). A tap never
answers it. Ctrl+C or Ctrl+D into a terminal running an agent asks too.

A command for a window (fullscreen, move this, float this…) is done only while
that window still has focus. If you moved away during the take, a card asks
"Do it in …?"; saying yes goes back to that window first. Nothing is pressed
or run on a window while a kuwai panel (the launcher, Settings…) has the
keyboard.

## When it hears you wrong

- Close words are fixed for you when the rest of the command is clear:
  "scroll town" is scroll down, "nest window" is next window, "work space
  four" is workspace 4. At most one word in three is changed, and the result
  must be a whole command.
- A single word is never guessed. When what was heard is near a command, the
  island asks **"Did you mean …?"**: tap Do to do it, and from then on those
  words mean that command (a line in `~/.config/shuush/command-aliases.tsv`).
- `shuush do teach "nest window" "next window"` does the same by hand.
- Misses are kept in `~/.local/state/shuush/do-misses.jsonl` (never from a
  private field): the place to look for phrases worth an alias.

## How recognition is helped

Each command take is biased toward the words it can contain: the command
words, then the names of the apps open now (most recent first) and a few words
from their titles (never a terminal's), Cider's and the screens' words, the
installed apps (the ones kuwai's launcher opened most lately first), and kuwai's
shortcut descriptions, at most 128 terms. Shuush writes them to
`$XDG_RUNTIME_DIR/voxtype/do-vocabulary.json` (0600, gone at logout: titles
never reach the disk) at each take's start; the fork (capability
`profile_vocab_reload`) reads that file again whenever it changed. `shuush wire`
sets it up, and moves a `terms_file` it set before to this place:

```toml
[profiles.do.vocabulary]
terms = ["send", "submit", …]        # the command words, always
terms_file = "/run/user/1000/voxtype/do-vocabulary.json"
```

An app name that was heard wrong ("open ghost teep") is offered back by how it
is spelled and sounds ("Did you mean “open Ghostty”?"); choosing it keeps the
alias. A command heard twice in one take ("open Zen open Zen") counts once.

## Cider

"… on Cider" goes to Cider's own API on `127.0.0.1:10767` (Settings →
Connectivity → enable the web socket API). With "API tokens required" on, add a
token named `shuush` there: shuush reads it from
`~/.config/sh.cider.genten/spa-config.yml` (read only; with a single token it
uses that one) and sends it only as a header. A search with one exact match
plays it; several raise a numbered card. "like this song" and "what's playing" mean
Cider without "on Cider"; play, pause, next and the track keys go to Cider when
its config is there, to the current player (playerctl) otherwise.
When Cider is not answering, nothing else is played.

## Optional wake phrase (kuwai, experimental)

**Hey Kuwai** (hey koo-WHY) is off by default. There is no service, autostart,
GPU model or network inference. From the Shuush checkout, check the detector or
try a local file without touching the microphone or desktop:

```sh
uv run --no-project --with pocketsphinx==5.1.1 --with numpy bin/shuush wake --check
uv run --no-project --with pocketsphinx==5.1.1 --with numpy bin/shuush wake --wav sample.wav
```

Use mono 16 kHz signed 16-bit PCM with silence between phrases and at the end.
`uv` may fetch dependencies the first time; add `--offline` after installation.
With matching Shuush and kuwai installed, replace `--check` with `--listen` to
open the default PipeWire input in the foreground. Say **Hey Kuwai**, pause for
Kuu (kuwai's floating desktop companion), then within five seconds say
**open launcher**, **open settings**, **show shortcuts**, **show system**,
**show calendar**, **show displays**, **open controls** or **show sound**. Use
the whole phrase, not just the noun.

`--listen` proposes one card. Click it or hold F10 to say yes. The old
`--phrase "hey desktop"` PocketSphinx grammar stays card-only. Add
`--hands-free` to skip the card **only for the eight Hey Kuwai destinations**.
Add `--repeat` to keep listening for a fresh wake after navigation or timeout.
Ctrl+C stops the listener. Right-click Kuu during a request to cancel it and
stop listening. A kuwai lock flag, busy recorder, sensitive-field marker,
pending card or long scheduling gap ends the session. The listener is not a
password-field detector or speaker authentication. Anyone nearby or recorded
audio could open a panel and change focus. No audio or free transcript is
saved; normal Do receipts still record the action. No arbitrary text, aliases,
agent actions, Enter, approval or destructive commands are reachable by wake.

### Optional local voice

Generate eight short replies once. Use a trusted local Piper voice and its
adjacent `.onnx.json` file. To obtain the example voice (network required),
run `uv run --python 3.12 --no-project --with piper-tts==1.9.1 python -m piper.download_voices --download-dir "$HOME/.cache" en_US-amy-low`.

```sh
uv run --python 3.12 --no-project --with piper-tts==1.9.1 bin/shuush wake --prepare-voice "$HOME/.cache/en_US-amy-low.onnx"
uv run --no-project --with pocketsphinx==5.1.1 --with numpy bin/shuush wake --listen --hands-free --repeat --speak
```

The first command only renders WAVs into `$XDG_CACHE_HOME/shuush/voice`
(default `~/.cache/shuush/voice`). Only the second opens the mic. It closes
the input before dispatch, then plays a fixed reply via `pw-play` on success.
While `pw-play` runs, Shuush atomically writes
`$XDG_RUNTIME_DIR/voxtype/wake-speaking.json` with only `at_ms` and the exact
lowercase navigation command (no free text) so kuwai's floating Kuu companion
can react to spoken replies, and removes it as soon as playback finishes, is
cancelled (including right-clicking Kuu), or is interrupted.
It never reads screen text aloud or holds a speech synthesizer in memory.

### Reproduce the acoustic model

`libexec/kuwai-voice.npz` is a quadratic kernel ridge classifier trained on
synthetic speech, not a personalized model. PocketSphinx 5.1.1 segments
speech, NumPy pools spectral features, and the model rejects low scores,
ambiguous matches and wake candidates too close to negative templates. This
is separate from the optional F10 text intent model. Training replaces the
model file unless you supply `--model PATH`. With `espeak-ng` and local
Piper voices, from the repository root:

```sh
uv run --no-project --python 3.12 --with piper-tts==1.9.1 --with numpy python tests/eval/wake_audio.py --train --voice en_US-lessac-medium.onnx --voice en_GB-alan-low.onnx
uv run --no-project --with pocketsphinx==5.1.1 --with numpy python tests/eval/wake_audio.py
```

The model includes 18 additional regional examples of the wake phrase only.
Pass `--extra` to the evaluation command to check six other synthetic voices.
Both reports separate missed wakes from rejected commands. The regression
set includes synthetic accents used during tuning. Its
negative clips are repeated at two speeds with clean and noisy variants,
not independent real-world trials. Test your voice and unrelated room audio
with `--wav` before relying on hands-free mode.

To measure another voice without training on it, put nine separate mono
16-bit WAV clips in a directory: `Hey Kuwai.wav`, `Open launcher.wav`,
`Open settings.wav`, `Show shortcuts.wav`, `Show system.wav`,
`Show calendar.wav`, `Show displays.wav`, `Open controls.wav` and
`Show sound.wav`. Pass `--samples DIR` to the evaluation command. It
resamples locally and varies the pause in 5 ms increments across one
endpoint frame. The 48 trials reuse eight pairs, not 48 speakers.
A missed wake, rejection or wrong destination exits nonzero. Nothing
is dispatched and the model is not updated.

## Several steps, through kuwai act

With `SHUUSH_DO_ACT=1` (off until the owner's recorded set passes its gate), a
command the act grammar (`libexec/shuush_act_words.py`) parses whole runs through
kuwai's executor (`kuwai act`, kuwai's docs/ACT.md) instead of shuush's own:

- At key-down shuush asks `kuwai act state --origin` beside the take
  (`origin.json`), so "come back here" means where you were when you pressed Do.
- The words become a `plan.v1` request (principal `owner-voice`): commands chained
  with "then", "and", commas, or straight after one another ("monitor 1 workspace
  1, open Chrome and come back here"). Monitors, workspaces, apps and panels come
  from `kuwai act catalog`; apps by the names in `ALIASES` (Chrome, T3, the
  terminal, WhatsApp for ZapZap, …), their own id or their desktop entry's name.
  A known mishearing ("Monday workspace 1", "work screen two") is rewritten only
  to a monitor or workspace noun that a number then follows.
- `kuwai act plan` and `kuwai act apply` run in one private `kuwai act serve` child
  started at key-up. When the desktop changed since the plan, the plan kuwai
  returns is applied once; a question from kuwai (two windows fit) is a card
  answered by a tap or "one"/"two". No effect is retried.
- The pill shows the plan's steps, each ticked once its check passed.
  "Undo that" runs `kuwai act undo` on that plan while it is the last thing done
  (after a dictation it is the take's scratch, as before).

Anything that does not parse whole, a negation or a question keeps the grammar
below, unchanged. `tests/eval/f10_owner.py` measures both on the owner's recorded
commands (`shuush commands record`) or a synthetic set.

## Measuring it

`tests/e2e/command_bench.py` (`hear`, `score`, `model`, `latency`) speaks the
confusion set through the fork's CPU build offline and scores what the router
would do on the fake desk. `score --owner` adds your own takes: put what the
recogniser wrote under the Do key, and what you meant, in
`tests/commands/owner.local.tsv` (gitignored; a copy in
`~/.local/state/shuush/eval/commands.local.tsv`). `latency` reads each stage
from your receipts (`do.jsonl`).

## Where it goes

| | |
|---|---|
| kuwai | its own key binds by description (voice and keys run the same function), its shell over `qs ipc` (panels, settings, launcher, Do Not Disturb, lock) |
| Hyprland | its dispatchers, by window, built from checked values only |
| apps | the desktop entry's own Exec line, started on its own, so nothing that restarts closes it |
| anything else | playerctl, wpctl, loginctl |

On sway and niri the writing commands, go to, workspaces and windows by name
work; the rest says it needs kuwai.

## Accuracy

`tests/e2e/command_bench.py` speaks every command in three espeak voices, has
the real recogniser (the fork's CPU build, offline) write down what it heard,
and routes each transcript through the grammar on a fake desktop
(`tests/commands/`). The bar: 95% of commands done right, and nothing done for
anything out of the grammar.

Measured 2026-11-29, 161 phrases (483 takes) in the grammar, 40 out of it (120):

| | done right | done wrong | out of grammar done |
|---|---|---|---|
| phase 2's grammar, its own 37 phrases | 88.3% | 0 | 0 |
| phase 2's grammar, all 161 | 20.3% | 0 | 0 |
| this grammar, the inline vocabulary | 93.4% | 0 | 0 |
| this grammar, the per-take vocabulary | 93.4% | 0 | 0 |
| typed, as a recogniser would write them exactly | 100% | 0 | 0 |

By voice: US English 95.7%, British 98.8%, espeak's Scottish 85.7%. The misses
are words the recogniser did not get near ("Write this up" for "brightness up",
"Floatness" for "float this"); every one of them asks or does nothing. The
75 written mishearings in `misheard.tsv` are all done right (phase 2's grammar:
7). espeak is not a person: the voices that matter are the owner's own, and
the miss log and the "Did you mean …?" card are how those get measured.
