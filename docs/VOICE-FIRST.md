# Voice first: a day's work without going back to the keyboard

Status: design, 2026-11-28; phases 0 to 2 built by 2026-11-29 (`shuush_do.py`,
`shuush_command.py`, docs/configuration.md "The Do key's commands"); phase 3, agents,
on 2026-11-29 (`shuush_agents.py`, kuwai's `kuwai-agents`, "Agents by voice"); the desktop
families (screens, workspaces, windows, apps, panels, media, any bind by its
description) and the per-take vocabulary on 2026-11-29 (docs/VOICE-COMMANDS.md). It covers three projects that
already work together: the voxtype fork (speech), Shuush (cleanup, delivery,
learning) and kuwai (the island, Hyprland, the Agents panel).

## The short version

Dictation today is good at one thing: long prompts. It is used about eight times
a day. Everything around a prompt still needs a hand on the keyboard: sending
it, fixing a word, moving to another window, answering an agent, scrolling.
Going from here to "voice for 90% of the day" is therefore not mostly an
accuracy problem. It is three things, in this order:

1. **A second key that does things.** One key writes what you say (Talk, F9,
   as now). One key does what you say (Do, new). Nothing said under Talk is ever
   run, and nothing said under Do is ever typed. That split is what makes
   commands safe without a magic word.
2. **A small command set that covers the real day:** send, scratch that, go to
   a window, answer an agent, scroll, plus "press *key*" for everything else.
3. **A reliability floor that makes falling back unnecessary:** every take ends
   with a receipt, text arrives under 1.5 s, and a command lands in the window
   it was spoken for or nowhere.

What to build first: the Do key with one job, **tap to send**, and a receipt for
every take. It needs no new speech recognition, removes the most frequent reason
the hand returns to the keyboard, and proves the target-binding that every later
command depends on.

## 1. What still forces the keyboard

### What was measured

Read-only, aggregates only. No dictated text is quoted here.

**Dictation** (`~/.local/state/voxtype/history.jsonl`, 2026-10-10 to 2026-11-28):

| | |
|---|---|
| Takes | 381 on 40 of 50 days. About 50 are microphone tests (a greeting, repeated), so about 330 real takes: **8 a day** |
| Words | 21,204. Median take 31 words, mean 56, longest 450 |
| Lengths | up to 3 words: 50 (mostly tests) · 4–10: 74 · 11–30: 64 · 31–80: 100 · 81–200: 74 · over 200: 19 |
| Where | 203 default profile, 178 terminal profile |
| Shape | 31% end in a question. Prose only: no spoken "new line", no spoken punctuation, no spoken "send" or "submit", one self-correction phrase in 381 takes |
| Rhythm | 26% of takes follow another within a minute; 31% come after a gap of more than 30 minutes |
| Repairs | 74 takes (19%) had words repaired from context; 2 cleanups failed and were typed as heard |
| A hint | A handful of two-word takes are not prose at all: they name an app or a panel, or ask for a new one. Commands were already being spoken into dictation, where they can only be typed |

**Typed, same period** (for scale):

| | |
|---|---|
| Claude Code in a terminal | 1,059 prompts on 32 days (33 a day), about 281,000 characters. 204 of them (19%) are 20 characters or shorter: a yes, a number, "continue". 183 (17%) are slash commands |
| Codex | 119 prompts, about 33,000 characters |
| T3 Code approvals | 227 requests in eight weeks (145 to run a command, 75 questions, 7 for files); 61 in the last seven days. An agent waited a median of 39 s for the answer, and one in ten waited half an hour |
| T3 Code prompts | Not usable: the message table mixes hand-written prompts with briefs agents send each other |

Dictation carried about 111,000 characters in that time, across every app.
The terminal agents alone took 314,000 typed. So voice carries **about a
quarter of prompt text at most**, and close to none of the actions.

**Speed** (`shuush stats latency`): cleanup 589 ms p50, 1,126 ms p90 over 377
takes. Only six takes have per-stage timing so far (2026-11-28). Five short
ones took 1.45 to 2.36 s from key-up to text (median 1.82 s). One 36-second
take took 10.8 s, of which 8.1 s was the final recognition pass.

**Reliability** (`shuush stats reliability`, a ledger that began 2026-11-28):
11 takes, 6 delivered, **5 with no receipt** (4 in T3 Code, 1 in kitty). One
day, on a machine where the stack itself was being worked on, so it is not a
rate. It is still the first number to drive to zero.

**Binds** (`hyprctl binds -j`): 286 live. Workspaces 50, windows 43, the
shell's panels 37, columns 21, apps 21, hardware 18, capture 12, launch 11,
media 9, dictation 8, screens 7, zoom 5, and 35 inside submaps. Hyprland keeps
no count of which bind fires, so use is estimated below, not measured.

### What that says

- Voice is a tool picked up for long prompts, not a mode lived in. Short
  replies, the 19% of prompts under 20 characters, are typed: holding a key,
  speaking one word and then pressing Enter by hand is slower than typing it.
- Every take ends with a hand on the keyboard. Nothing spoken sends a prompt,
  so 100% of takes into an agent or a chat need Enter.
- The owner speaks prose and lets the cleanup punctuate. That is the right
  habit, and the design should keep it: no spoken punctuation to learn, no
  command words mixed into prose.
- Agents wait on a person. A median of 39 s per approval is attention cost on
  both sides.

### Keyboard and mouse actions, by estimated use

Counts marked *m* are measured above; the rest are estimates from the shape of
the day (ten workspaces, two screens, several agents at once) and stay
estimates until the bind counter in phase 0 exists.

| # | Action | A day | Today |
|---|---|---|---|
| 1 | Send a prompt or message | 60–150 (33 *m* in Claude Code alone, plus T3, chat, search) | Enter |
| 2 | Move to a window, app or workspace | 150–400 | Super+letter, Super+1…0, Alt+Tab, arrows |
| 3 | Go to the agent that needs you, or a given pane or thread | 40–100 | Super+Ctrl+A, kittymux keys, mouse |
| 4 | Answer an agent: allow, deny, pick an option | 15–60 (9 *m* in T3, more in kitty) | 1 / 2 / y / n / Enter in its pane |
| 5 | Short reply: yes, continue, a number | 6–20 (*m*: 19% of prompts) | typed |
| 6 | Fix what was just written: a word, a sentence, all of it | 15–30 (19% of takes are repaired by the model; hand fixes are not counted yet) | mouse, arrows, Backspace |
| 7 | Scroll and page | constant | wheel, PageDown |
| 8 | Browser: tab new, close, next; back; address bar; find | 50–150 | Ctrl+T/W/Tab/L/F, mouse |
| 9 | Interrupt or steer an agent: Esc, Shift+Tab, slash commands | 10–30 (*m*: 6 slash commands a day) | keys |
| 10 | Copy, paste, clipboard history, screenshot into a prompt | 20–60 | Ctrl+C/V, Super+V, Super+P |
| 11 | Open something: launcher, a panel, settings | 10–30 | Super+A and the panel keys |
| 12 | Click a link or a button | many | mouse |
| 13 | Volume, media, brightness, lock | 5–20 | media keys |

Rows 1, 4, 5, 6 and 9 are the ones that pull the hand back *right after
speaking*. They come first. Row 2 has the largest count but each use costs a
third of a second on the keyboard; voice wins there only for jumps by name
("the one that needs me", "the docs tab"). Row 12 is the hard one and comes
last.

## 2. The command vocabulary

### Two keys, two meanings

| | Hold and speak | Tap |
|---|---|---|
| **Talk** (F9) | Your words are written. Never run | Hands-free: keeps listening until the next tap |
| **Do** (new) | Your words are a command. Never written as prose | "Go": send what is in the field; confirm the card you just raised; in a hands-free take, finish and send |

`Esc` cancels whatever is live: a take, a command, a card.

Why a key and not a prefix word: a prefix ("computer, …") has to be recognised
before anything is safe, it sits in every command for ever, and prose that
happens to start with it becomes a command. A key is certain. It is also what
the tools worth copying do: Talon keeps command and dictation as separate
modes, Wispr Flow puts its command mode on its own key, Apple's Voice Control
keeps a dictation mode and a command mode apart.

A tap on Do never answers an agent. It is too easy to tap by reflex just as an
ask appears.

### How a command take runs

```
Do down    the target is captured: window address, class, the kitty window id,
           the agent asks pending right now · the island shows the command mark
speaking   the live words show in the island, never in the field
Do up      final transcript → normalise → grammar → exactly one of:
             act    run it against the captured target → receipt → one line in the island
             ask    two or more things fit, or it is destructive → a card with numbered answers
             miss   nothing fits → nothing happens; the island says what it heard
```

Rules that make it safe:

1. **The whole utterance must parse.** A closed grammar, matched by code, the
   way a `.talon` file is. No model decides whether something is a command.
   An utterance that does not parse does nothing. It is never typed, and never
   guessed at.
2. **A command take has no way to type.** It runs under its own voxtype profile
   whose output is a file (the daemon's `file` output mode), with the live
   preedit off, so even a crash between hearing and acting cannot put "send" in
   a text field. The preedit switch per profile needs checking in the fork.
3. **The target is fixed at key-down.** Keys go to that window by address
   (Hyprland's `send_shortcut` takes a window; kitty's remote control takes a
   window id). If that window is gone or changed, the command is dropped and
   the island says so. Same rule as a take whose window changed.
4. **Slots are matched against live lists.** "go to *X*" is matched against the
   windows and apps that exist right now, by exact word, then alias, then sound
   (the learner's phonetic match). The best match must beat the second by a
   margin; otherwise the island asks, with numbers.
5. **Free text is only ever a tail.** `tell <agent> …`, `find …`, `search for …`
   and `replace … with …` take words; the head still has to parse.
6. **The model is only behind edit verbs.** "rewrite", "make it", "translate
   to", "fix", "turn it into" hand the selection and the instruction to the
   edit model that Super+Ctrl+E uses today. Its output replaces a selection,
   and undo brings it back.
7. **No cleanup model on the path.** Fixed commands skip the LLM, so key-up to
   action is the release tail, the final pass and a lookup: 400 ms at p90 is
   the bar.
8. **Recognition is biased toward the grammar.** The command phrases and the
   live slot values (window titles, app names, agent names) are that take's
   vocabulary for the fork's acoustic rescoring. If a profile cannot carry its
   own vocabulary file, that is a fork change.
9. **Misses are kept** (the heard words, locally, never for a private field).
   Settings shows them with "make this mean …", which is how aliases grow from
   real use and not from guesses.

### Three kinds of command

| Kind | Examples | What happens |
|---|---|---|
| Free | go to, workspace, scroll, open a panel, copy, next agent | Runs at once |
| Writes or sends | send, new line, paste, scratch that, delete word, press, tell an agent, stop an agent | Runs at once, on the captured target only; the island names what it did and where |
| Can't be taken back | close a window, allow or deny a tool call, quit, power, "always allow" | See below |

**Closing and quitting** raise a card out of the island (the alarm card's
shape): the window's name, two answers. Tap Do, or say "confirm" under Do, or
click. Six seconds, then it goes.

**Answering an agent** is different, because the agent's ask *is* the
confirmation card. The island already shows what is asked (the tool and the
command, from kittymux's ask file or T3's request). Then:

- "allow" raises the voice card with the ask written out, and "yes" answers
  it. Only the ask in the kitty pane that had focus at key-down is picked on
  its own; anywhere else (and every T3 ask) the island shows a numbered
  "Allow which?" card, and a number only answers a card that shows numbers.
  An ask too long to show in full gets "Can't read it all · go to it".
- Agent decisions need the key-down capture; without it, "Say it again".
- The answer carries the ask's own id (kittymux's `asks/<pane>.answer` with the
  request id; T3's `runtime-request.respond` with the request id). If the ask
  changed while you spoke, the id no longer matches and nothing happens. Both
  paths exist in kuwai today (`Kittymux.answer`, `bin/kuwai-t3-answer`).
- An ask whose text can't be read is never answered by voice; "next agent"
  takes you to it.
- "allow for the session" raises a card. There is no "allow all".

### The words

Twelve to learn on day one. One way to say each; aliases come from the miss
log.

| Say | Does |
|---|---|
| **send** (or tap Do) | Enter in the target |
| **new line** | A line break that does not send (Shift+Enter where Enter sends) |
| **scratch that** | Removes the last take from the field |
| **undo** · **redo** | The app's undo |
| **go to** *name* | Focuses the window or app; launches the app if it isn't running |
| **workspace** *n* | That workspace |
| **next agent** | The one that needs you longest (Super+Ctrl+A) |
| **allow** · **deny** | Answers the pending ask |
| **scroll down** · **scroll up** | About a page |
| **copy** · **paste** | The app's own |
| **press** *key* | Any key or chord: "press escape", "press control c", "press shift tab", "press up three times" |
| **what can I say** | The commands that apply here, in the island |

"press" is the escape hatch. With it, nothing is unreachable from day one, and
the miss log shows which presses deserve a word of their own.

The rest, by family:

| Family | Say |
|---|---|
| Fix | delete word · delete *n* words · delete sentence · delete line · clear this · select *words* · select sentence / paragraph / all · replace *X* with *Y* · rewrite … · make it … · translate to … · fix … · learn that (teach the last fix) · bring it back (a cancelled or kept take) |
| Windows | back (the window before) · left / right / up / down · next / previous workspace · move this to workspace *n* · full screen · close this · minimise this |
| Open | open *app* · launcher · search for *words* (the island's launcher, filled in) · notifications · agents · clipboard · calendar · settings · studio · screenshot |
| Agents | agent *n* · agent *name* · tell *agent* *words* · stop agent · status · new claude here · new codex here · new thread · slash *command* |
| Browser | new tab · close tab · next tab · previous tab · back · forward · reload · address · find *words* · search the web for *words* |
| Read | page down / up · top · bottom · keep scrolling · stop |
| System | volume up / down · mute · pause · play · next track · do not disturb · lock |
| Anything bound | the description of any of the 250 top-level binds, as the shortcuts sheet prints it: "screenshot a region", "next wallpaper", "tile two side by side" |

The last row matters most for coverage. kuwai's binds each carry a description
and go through one registry (`K.bind`). The router can run a bind by its
description, so every shortcut is speakable the day the router exists, and a
new bind needs no second entry anywhere.

### How each command reaches its target

| Mechanism | Used for | Notes |
|---|---|---|
| The bind registry (`hypr/kuwai/core.lua`, `actions.lua`) | Workspaces, focus, move, fullscreen, launch-or-focus an app, every existing bind | Voice and keys call the same function, so they can't drift |
| Hyprland `send_shortcut` with a window | send, new line, press, undo, copy, paste, browser and T3 shortcuts | Present in the 0.57 binary. Whether Chromium and Electron take keys this way when unfocused must be proven in the e2e harness; the fallback is "focused and still the captured window, then a typed key" |
| kitty remote control (`listen_on` is set, socket only) | Keys and text to one pane by window id; `scroll-window`; `get-text` to read what is on screen; `focus-window`, `focus-tab` | Never depends on focus |
| kittymux | `tabs --json` and `pick --json` (who is running, who waits); `answer KEY allow\|deny\|text …` (only while that prompt is on screen); `inbox jump`; `spawn` | Already what the Agents panel uses |
| T3 Code | `bin/kuwai-t3` (threads, states, the last reply); `bin/kuwai-t3-answer` (approve by request id); `t3code://threads/…` links; its own shortcuts through `send_shortcut`, read from its keybindings, not hard-coded | |
| The shell's IPC (`qs ipc … call island / agents / …`) | Open a panel, the launcher with a query, "go to the one that needs you", the island's command line | A new `voice` target shows heard → did |
| The input method (`shuush-ime`) | scratch that, delete, replace: see section 3 | Needs three additions |
| AT-SPI | Reading the field and the screen (in use); moving the caret and selecting where the app allows it; later, pressing a named button | GTK, Qt and Firefox-family apps. Electron only with `--force-renderer-accessibility` |
| `Links.safeLink` | search the web for … | Only the web and mail, as everywhere in kuwai |

Where it lives: the grammar, the router and the receipts belong in Shuush
(plain code, sandbox-testable, useful on any compositor), with adapters for
Hyprland, kitty and a generic "typed key" fallback. kuwai adds its adapter (the
bind registry, the Agents service, the island) the same way it hosts the pill
today.

## 3. Editing by voice in the field

### What the input method can and cannot do

`zwp_input_method_v2` gives a helper bound to the focused field exactly this:

- **Read:** the text around the caret (up to 4,000 bytes; the app chooses how
  much), the caret and the selection's other end.
- **Write:** insert a string; delete *n* bytes before and *m* bytes after the
  caret; show a preedit.
- **Not:** move the caret, make a selection, or group an undo.

So the input method alone gives one precise operation: **rewrite around the
caret**. Delete back to where the change starts, insert the new text plus
whatever followed, and the caret ends where it was. That is enough for scratch
that, delete word or sentence, and "replace X with Y" whenever X is inside the
text the app reports.

What `shuush-ime` has today: it reads the field (`read-field`), inserts, and
deletes before the caret. What it needs:

1. the selection's other end kept (the event carries it; the model drops it),
2. delete after the caret,
3. one `edit` request: "the text before the caret must end with *this*; then
   delete *b* before and *a* after and insert *s*". The check and the change in
   one step, so an edit computed from stale text never runs.

Moving the caret or leaving a visible selection ("select the last sentence")
needs keys: the text is known, so the number of Shift+Ctrl+Left presses is
computed, sent to that window, and **the result is read back**. If the
selection is not the words intended, it is dropped and the island says so.
Where AT-SPI can set the caret and the selection directly, that is used
instead. Read, act, read again is the difference between this working nine
times in ten and working always.

### Edit the take, not the field

Most fixes are to what was just dictated. Shuush knows exactly what it wrote
last, in which window, and how many characters. So the main route does not
search the field at all:

- **scratch that** removes the last take: one checked delete where the field
  can be read; the same number of Backspaces where it can't.
- **replace X with Y**, **delete the last sentence**, **make it shorter** are
  applied to the take's text, and the field's copy is swapped for the result
  in one delete and one insert.
- A fix made this way is a known pair (heard, wanted), so it feeds learning
  directly. Today's edit watcher has to infer that from re-reading the field.

Only edits to older text need the field route, and that is where surfaces
differ.

### What is possible where

| Surface | Read the field | Rewrite around the caret | Caret and selection | Verdict |
|---|---|---|---|---|
| T3 Code, VS Code, Obsidian, Discord (Electron with an input method) | Yes. Already used for learning from hand fixes | Yes. Needs proving per editor: rich editors (ProseMirror, Lexical) turn a delete into their own transaction, and a commit with a line break already needs care in the fork | Keys, then read back | Full editing; test each composer in the harness |
| Zen, Firefox (GTK input method) | Yes in text boxes and most editable pages | Yes | Keys and read back; AT-SPI when accessibility is on | Full in ordinary fields. Canvas editors (Google Docs) give nothing |
| GTK and Qt apps | Yes | Yes | AT-SPI sets both directly | Full, and the most dependable |
| kitty at a shell prompt | No. `kitty @ get-text` reads the screen; shell integration says whether the pane is at a prompt | No. Readline's own keys to that pane: delete word, kill line, undo | Readline keys, blind | The last take: yes. Older text: by word and line only |
| Claude Code, Codex, kiro in kitty | Screen only | Their own input keys, kept in a per-agent table that the harness checks against the real program | Blind | The last take: yes (delete and retype). Arbitrary "replace X with Y" inside a long prompt: not reliably |
| Password fields | Never | Never | Never | No words shown, no edits, as now |

A terminal edit is checked the only way it can be: the take went to that kitty
window id, the pane's visible text still ends with the end of the take, and
nothing else has been delivered there since. If any of that fails, "scratch
that" does nothing and says why.

### The draft, for places that fight back

For long prompts in a terminal agent, the dependable way to edit is to not be
in the terminal yet. "draft" (or a setting per destination) holds takes in the
island's expanded view. The shell owns that text, so every edit command works
on it at full fidelity, by voice alone, and the island still never takes the
keyboard. "send" types it into the target once. This is Dragon's dictation box
without the window, and it is the answer for canvas editors too. It comes
late in the plan because the take-level edits above cover most fixes.

## 4. Working with agents

The pieces exist: kuwai's Agents service knows every kitty pane, T3 thread and
hooked desktop agent, what state each is in and what it asks; answers go
through ids. Voice only needs to reach them.

| You want to | Say or do | Path |
|---|---|---|
| Prompt the agent in front of you | Hold Talk, speak, tap Do | The take as today, then Enter to the take's window |
| A short answer | Hold Talk, "yes, go ahead", tap Do | Same. Under two seconds, which is what makes the 19% of short prompts worth speaking |
| A long prompt, hands in your lap | Tap Talk, speak, tap Do | Finish, deliver, send, in that order; Enter is held until the text is known to be in the field |
| Move between agents | "next agent" · "agent two" · "go to kuwai claude" | `Agents.goNeeds`, kitty `focus-window`, a T3 thread link. "agent" alone puts numerals on the island's agent marks |
| Prompt one without leaving your window | "tell codex run the tests again" | kitty `send-text` to that pane and Enter, or `kittymux answer KEY text …`. The island shows who got it. Refused if the name fits two |
| Approve or refuse | "allow" · "deny" · "allow two" | Ask ids, as in section 2 |
| Answer a question with choices | "option two", or Talk a free answer and tap Do | The hook's answer file, or keys to that pane |
| Stop one | "stop agent" | Esc to that pane or thread; the island names it |
| Change how it works | "press shift tab" · "slash compact" · "slash model" | Keys to the pane; "slash …" writes the command and waits for send |
| Start one | "new claude here" · "new codex here" · "new thread" | The existing binds |
| Know where things stand | "status" | The Agents panel opens without taking the keyboard: who works, who waits, for what |
| Hear it instead | "read status" · "read the reply" | Optional, off by default: a local voice reads the tally or the last reply (`kuwai-t3 reply` already fetches it). Not needed for the 90%; useful away from the screen |

While an agent waits, the island already shows it. With voice the loop is: the
card grows, you read one line, you say one word, and the next one comes up.
The 39-second median wait becomes a few seconds, without the window ever
changing.

## 5. The reliability bar

Voice replaces the keyboard only if it is never the reason to reach for it.
Each line is a promise, how it is checked, and what is still open.

| Promise | Measure | Built | Missing |
|---|---|---|---|
| **No take is ever lost** | 0 takes without a receipt; any take of the last day can be brought back | Raw words typed when cleanup fails or runs out of time; the clipboard copy; `history.jsonl`; `last_take.wav`; a cancelled take kept 10 minutes; `shuush recover`; the island's "Kept · the window changed" | Find why 5 of 11 takes had no receipt on 2026-11-28, before anything else. Take state lives in `$XDG_RUNTIME_DIR` and dies with a reboot or a crash: a small durable journal (id, time, window, outcome, where the audio is). Recover offers only the latest: "bring it back" should list the last few. No ending exists for "the daemon died": the island needs one sentence and a Bring back |
| **Never the wrong window** | 0 deliveries to a window other than the one captured | Target captured at key-down; focus checked before delivery; a moved take is kept, not typed; the ring on the target; private fields skipped | Commands under the same rule (section 2); keys sent by window, not by focus; Enter after a take only once the take is confirmed delivered |
| **Fast** | Key-up → text ≤ 1.5 s p90 for takes up to 15 s; key-up → action ≤ 0.4 s p90 for commands | Adaptive release tail; warm mic; warm connections; clean takes skip the model; the 2026-11-28 script trims (measured in the sandbox, not yet on real takes) | Short takes are at 1.45–2.36 s. Budget: tail 0.1 + final pass 0.3 + cleanup 0.7 + hand-over 0.05 + insert 0.05. The final pass is 0.33–0.74 s on short takes and 8 s on a 36 s take: cap it, or keep the streamed words for the part already stable. The paste that sleeps before, not after (Hex's order, a fork change). Decide on speculative cleanup from a day of its own logs. Keep the model in memory while the session is in use (it unloads after 120 s idle now) |
| **It says what happened, in words** | Every ending has one plain sentence; none names a helper, a path or a code | Nine endings in the island; muted mic and "too quiet" caught while speaking | Endings for a command (did, asked, nothing fit, target gone); the no-receipt ending |
| **Commands do the right thing or nothing** | Right action ≥ 98% of utterances; wrong action < 0.5%; wrong and irreversible: 0 | The gate's habit of deterministic checks; ids on answers | A command bench like the accuracy bench: the command list read aloud, scored for right, miss and wrong; the miss log |
| **Private stays private** | No words from a password field anywhere; no command echo while the screen is shared | The private guard, `sensitive_field`, the island's rule for a shared screen | A command take in a sensitive field acts but shows the action only, never the field |
| **It is checked every night** | The e2e scenarios pass | 17 scenarios (short, long, multi-line, streamed, cancel and recover, focus switched, window closed, queue, private, provider down, daemon restart, mic missing, first key, release tail) | Scenarios for commands: send after a focus switch, an answer with a stale id, scratch in a field and in a terminal, a miss that must not type, Do during a take |
| **You can see the goal** | Voice share: takes and commands ÷ (those + counted key actions that have a spoken form) | Studio Insights; `shuush stats` | A bind counter in kuwai (which bind, how often, nothing else), and voice share as one number in Insights. This replaces the estimates in section 1 |

## 6. How it should feel

**One place.** A command lives in the island, in the same slot as a take. No
second pill, no toast, no window.

- **While Do is held:** the mark is the accent colour, not the red of
  recording, with no level bars (nothing is being written). The words heard so
  far sit beside it in secondary text. They always show here, because a
  command's words go nowhere else.
- **On release:** the words resolve into what was done, in two to four words
  with the target's mark: "Sent · T3 Code", "Workspace 3", "Allowed · run
  tests", "Kept · that window closed". Held 1.4 s, like "Cancelled" today.
- **A miss** is quiet and exact: "Nothing matched" with the words heard under
  it and the nearest command if one is close. Never an error tone.
- **An ask** grows out of the island as the alarm card does: orange mark, what
  will happen in one line, two answers, text rising in order. With several
  candidates it is a list of at most five with numerals.
- **The ring** that marks a take's window also marks a command's target while
  Do is held, in the accent colour. For "allow" it rings the agent's window.
  For commands with no target window (workspace, open) there is none.
- **Numbers on demand.** "agent" on its own, or any ambiguous name, puts small
  numerals on the things it could mean. They go when the command ends. This is
  Voice Control's "show numbers", only when asked for.
- **Finding the words.** Hold Do and say nothing for 600 ms: the island lists
  up to eight commands that apply to the app in front. The shortcuts sheet
  (Super+/) gains a "Say" column. Settings → Dictation gains Commands: the
  list, a switch per family, your aliases, recent misses.
- **Sound.** The start and stop sounds a take has; nothing new by default.
- **Reduced motion:** the mark doesn't breathe, the card doesn't rise, the
  words change in place.

**Two keys.**

| Key | Now | Then |
|---|---|---|
| F9 | Hold to dictate, tap for hands-free | The same: Talk |
| F10 | Mute (a second copy of the hardware mute key) | **Do.** Free at the compositor: F1–F6, F11 and F12 are, but apps use every one of them. F7 and F8 are a pair (dimmer, brighter) that reads better kept whole. Mute keeps its own key and becomes a spoken command. The owner's call |
| Esc | Cancels a take | Cancels a take, a command or a card |
| Super+Ctrl+D | Toggle | Stays as the laptop's spare for Talk |
| Super+Shift+D, Super+Ctrl+Alt+D, Super+Ctrl+Shift+D, Super+Ctrl+E, Super+Alt+D | Cancel, bring back, teach a fix, edit the selection, Studio | Each becomes a spoken command (Esc, "bring it back", "learn that", "rewrite …", "open studio"). The chords keep working; the sheet lists them under More |

Both keys can also sit on the two side buttons of the mouse, so a reading or
browsing hand never moves. Hyprland binds mouse buttons the same way.

**Words on screen** follow the rest of kuwai: a sentence, no helper names, no
uppercase labels, lengths that hold text in `Theme.sp`.

## 7. The plan

Each phase ships alone and is worth having if the next never comes. Effort is
for one person who knows the three codebases.

| Phase | What ships | Effort | Risk | Why here |
|---|---|---|---|---|
| **0. Receipts and counts** | The cause of the takes without a receipt, fixed. A durable take journal and "bring it back" for the last few. Per-stage timing watched for a week. The model kept in memory while the session is used. A bind counter in kuwai and voice share in Insights. The friction log, used | 3–4 days | Low | Nothing else matters while a take can vanish. The counter turns section 1's estimates into numbers and may reorder phases 3–5 |
| **1. The Do key: send** | Do exists. Tap = Enter in the take's window, sent by window, only after the take is confirmed in the field. In a hands-free take: finish and send. The island's "Sent" line. No command recognition yet | 2–3 days | Low. Open: keys by window into Electron (fallback ready) | The most frequent action, removed with no recognition risk. It also builds the target-binding everything else uses |
| **2. The command take** | The `do` profile that cannot type. Grammar, router, receipts, miss log, command bench. The twelve day-one commands, with "scratch that" for the last take. The island's command line, the silent-hold list | 1.5 weeks | Medium: short-utterance recognition, the per-profile preedit and vocabulary in the fork | After this the hand has no reason to return for send, fix-the-last-take, navigation or any single key |
| **3. Agents** | allow, deny and options by id; agent *n* and by name with numerals; tell; stop agent; status; new claude, codex, thread; slash | 1 week | Medium. The answer paths exist; the work is the one-ask rule and the cards | Highest value per use, and it shortens the agents' own waiting |
| **4. Editing** | `shuush-ime`: the selection's other end, delete after, checked `edit`. Take-level replace and delete everywhere; field-level select and replace in Electron, Zen and GTK; the edit verbs under Do. Fixes made by voice feed learning | 2 weeks | Medium to high: each rich editor behaves its own way | Needs phase 2's router. Until then "scratch that" and re-dictating cover the common fix |
| **5. Browser and everything bound** | The browser family; "search the web for"; open and launcher by voice; system and media; any bind by its description | 1 week | Low to medium | Mostly table entries once the router and key delivery are proven |
| **6. The long tail** | The draft in the island. Numbers on links and buttons (AT-SPI where the app has it, hints in the browser). Read-back | 2–4 weeks, each part optional | High | Only what phase 0's counts still show as a reason to touch the keyboard or mouse |

Phases 0 and 1 together are about a week and already change the day: every
prompt is spoken and sent without a hand moving, and no take is ever in doubt.

## What to borrow (ideas only, no code)

| From | Take | Leave |
|---|---|---|
| **Talon** | Command and dictation as separate modes. A grammar of fixed heads with slots filled from live lists (running apps, window titles). "press *key*" as the universal escape hatch. A history of what was heard and done. "Scratch that" from the tool's own record of what it inserted. Continuous scroll with a spoken stop. Commands that apply only in one app. Plain-text, user-editable aliases | The phonetic alphabet and the size of the vocabulary: the goal here is twelve words, not four hundred. An always-open microphone |
| **Wispr Flow** | Command mode on its own key, acting on the selection (already here). The hands-free lock (already here). A fix spoken as an instruction, not a re-dictation | Commands riding inside dictated prose ("…press enter"): the two-key split is safer and costs one tap |
| **Apple Voice Control** | "Show commands", "show numbers", only on request. A whole utterance must match to be a command. Confirmation before what can't be undone. One small indicator that shows what was heard. "Replace X with Y" with numbered choices when X appears twice | The grid for pointing; an always-listening mode |
| **Hex** | Insert first, do everything else after; paste the moment the clipboard is set (in the speed notes already). Rules before a model, and no model at all where rules are enough: exactly the command path. Output modes per destination (taken) | Deterministic cleanup as the default for prose: this owner's vocabulary needs the model |
| **Dragon** | The dictation box for surfaces that can't be edited in place (the draft) | Its window |

## Open questions for the owner

1. **Do = F10?** Or a side button on the mouse as well, or instead.
2. **Tap Do sends.** Agreed as the default, or should send always be spoken?
3. **Per-destination auto-send** (a chat sends on release, as `PP_AUTO_SUBMIT`
   can today): wanted at all, given tap Do?
4. **Read-back by voice:** in scope, or leave the island silent?
5. **Where the router lives:** proposed as Shuush core with a kuwai adapter, so
   other compositors get commands too. The alternative is kuwai-only and
   smaller.
