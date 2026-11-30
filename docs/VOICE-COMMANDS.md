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
| Screens | next monitor · previous monitor · focus the left screen · monitor 2 · move this to monitor 2 · move this to the other screen |
| Workspaces | workspace 4 · move this to workspace 4 (you follow) · send this to workspace 4 (you stay) · next / previous workspace · empty workspace · last workspace |
| Windows | fullscreen · maximise · float this · tile this · pin this · unpin this · centre this · bigger · smaller · wider · narrower · taller · shorter · focus left / right / up / down · swap left / right · minimise this · restore · scratchpad · move this to the scratchpad · close this window (asks) |
| Apps | open Firefox · launch Spotify · start Discord (goes to its window when it is open) · new terminal · new Zen window · close Spotify (asks) |
| Shell (kuwai) | open the launcher · search for *words* · notifications · clipboard · open settings · keyboard settings · open Wi-Fi · open Bluetooth · open sound · open displays · open agents / usage / system / cleanup / meetings / media / calendar / themes / shortcuts · close the panel · screenshot · screenshot this window · screenshot the screen · screenshot everything · lock the screen |
| Media and hardware | play · pause · next track · previous track · volume up · volume down · volume up three times · mute · unmute · mute the mic · brightness up · brightness down · do not disturb · turn off do not disturb |
| Any shortcut (kuwai) | run *what the shortcuts sheet calls it*: "run next wallpaper", "run picture in picture next corner". The description alone works too when only one shortcut has it: "next wallpaper", "mission control", "emoji", "caffeine" |
| Editing what you highlighted | make this more formal · more casual · shorter · fix the grammar · translate this to Hindi (any language) · turn this into bullets · make this a table · rephrase this · summarize this · proofread this |
| Agents | allow · deny · allow always · agent 3 · go to agent kuwai · tell codex *words* · stop claude · status · slash compact (docs/configuration.md, "Agents by voice") |
| Answering | confirm · yes · no · cancel · never mind · one · two · the second one |

Numbers can be said as words or digits ("workspace four", "workspace 4",
"the fourth workspace"). "Please", "um" and "now" around a command are ignored.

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
words, then the names of the apps open now (most recent first), the installed
apps, and kuwai's shortcut descriptions, at most 128 terms. Shuush writes them
to `~/.local/state/shuush/do-vocabulary.json` at each take's start; the fork
(capability `profile_vocab_reload`) reads that file again whenever it changed.
`shuush wire` sets it up:

```toml
[profiles.do.vocabulary]
terms = ["send", "submit", …]        # the command words, always
terms_file = "/home/you/.local/state/shuush/do-vocabulary.json"
```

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
