#!/usr/bin/env python3
"""The command grammar for the Do key (docs/VOICE-FIRST.md, phase 2).

    shuush_command.py parse "go to t3 code"     the parse, as JSON (no window list: names stay unresolved)
    shuush_command.py terms                     the words a command take is biased toward, one per line
    shuush_command.py list                      what can be said

A closed grammar matched by code, the way a .talon file is. The whole utterance
must parse; anything else is a miss and does nothing. No model decides whether
something is a command, and nothing here ever produces text to type.

parse(words) -> {"verb", ...slots} or {"verb": "miss", "near": "send"|""}

Verbs (a slot in <>):
  send                      Enter in the target
  newline <n>               Shift+Enter, n times (new line 1, new paragraph 2)
  scratch                   the last take, removed from the field it went into
  keys <chord> <times>      any key or chord ("press control c", "press up three times")
  focus <name>              go to a window or app by name
  workspace <n>             that workspace (1 to 10)
  cycle <+1|-1>             next / previous window on the target's workspace
  scroll <up|down|top|bottom>
  copy · paste · cut · undo · redo · select_all
  delete_word <n> · delete_sentence · delete_line
  close                     the target window (always asks first)
  agent                     the agent that needs you longest (kuwai's Agents)
  help                      what can be said
  confirm · deny · pick <n> · cancel
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
from pathlib import Path

LEAD = ("um", "uh", "er", "erm", "hmm", "okay so", "ok so", "so", "and", "now", "please")
TRAIL = ("please", "thanks", "thank you", "now")
MAX_TIMES = 20

NUMBERS = {
    "zero": 0, "one": 1, "won": 1, "two": 2, "to": 2, "too": 2, "three": 3, "tree": 3, "four": 4, "for": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "ate": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}

MODS = {"control": "CTRL", "ctrl": "CTRL", "shift": "SHIFT", "alt": "ALT", "option": "ALT"}

KEYS = {
    "enter": "Return", "return": "Return", "escape": "Escape", "esc": "Escape", "tab": "Tab",
    "space": "space", "spacebar": "space", "space bar": "space", "backspace": "BackSpace", "back space": "BackSpace",
    "delete": "Delete", "del": "Delete", "home": "Home", "end": "End",
    "page up": "Prior", "page down": "Next", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "up arrow": "Up", "down arrow": "Down", "left arrow": "Left", "right arrow": "Right",
    "arrow up": "Up", "arrow down": "Down", "arrow left": "Left", "arrow right": "Right",
    "slash": "slash", "period": "period", "dot": "period", "comma": "comma", "minus": "minus", "dash": "minus",
}
LETTERS = {
    "a": "a", "ay": "a", "b": "b", "be": "b", "bee": "b", "c": "c", "see": "c", "sea": "c", "d": "d", "dee": "d",
    "e": "e", "f": "f", "ef": "f", "eff": "f", "g": "g", "gee": "g", "h": "h", "aitch": "h", "i": "i", "eye": "i",
    "j": "j", "jay": "j", "k": "k", "kay": "k", "l": "l", "el": "l", "ell": "l", "m": "m", "em": "m", "n": "n",
    "en": "n", "o": "o", "oh": "o", "p": "p", "pee": "p", "pea": "p", "q": "q", "queue": "q", "cue": "q",
    "r": "r", "are": "r", "ar": "r", "s": "s", "es": "s", "ess": "s", "t": "t", "tea": "t", "tee": "t",
    "u": "u", "you": "u", "v": "v", "vee": "v", "w": "w", "double u": "w", "x": "x", "ex": "x", "y": "y",
    "why": "y", "z": "z", "zed": "z", "zee": "z",
}
for _n in range(1, 13):
    KEYS[f"f{_n}"] = f"F{_n}"
for _w, _n in NUMBERS.items():
    if 1 <= _n <= 12 and _w not in ("to", "too", "for", "won", "ate", "tree"):
        KEYS[f"f {_w}"] = f"F{_n}"

# Phrases under one meaning. The first of each is what the help list shows.
PHRASES: dict[str, tuple[str, ...]] = {
    "send": ("send", "send it", "send that", "send this", "submit", "submit it", "send message"),
    "newline": ("new line", "newline", "line break", "next line"),
    "paragraph": ("new paragraph", "next paragraph", "paragraph"),
    "scratch": ("scratch that", "undo that", "scratch it", "scratch this", "strike that", "delete that"),
    "undo": ("undo", "undo it"),
    "redo": ("redo", "redo it", "redo that"),
    "copy": ("copy that", "copy", "copy it", "copy this"),
    "paste": ("paste", "paste it", "paste that", "paste here"),
    "cut": ("cut that", "cut", "cut it", "cut this"),
    "select_all": ("select all", "select everything"),
    "delete_sentence": ("delete last sentence", "delete the last sentence", "delete sentence", "delete that sentence"),
    "delete_line": ("delete line", "delete the line", "delete last line", "delete the last line", "clear line"),
    "close": ("close window", "close this", "close this window", "close the window", "close it", "close app", "close this app"),
    "agent": ("next agent", "go to the next agent", "agent that needs me"),
    "help": ("what can i say", "what can i say here", "show commands", "commands", "help"),
    "confirm": ("confirm", "yes", "yes do it", "do it", "go ahead"),
    "deny": ("no", "don't", "do not", "no thanks"),
    "cancel": ("cancel", "never mind", "nevermind", "forget it", "stop"),
    "next_window": ("next window", "other window", "switch window"),
    "previous_window": ("previous window", "last window", "prior window"),
    "scroll_down": ("scroll down", "page down", "scroll down a page", "scroll down a bit", "scroll more", "keep scrolling"),
    "scroll_up": ("scroll up", "page up", "scroll up a page", "scroll up a bit"),
    "scroll_top": ("scroll to the top", "scroll to top", "go to the top", "top of the page"),
    "scroll_bottom": ("scroll to the bottom", "scroll to bottom", "go to the bottom", "bottom of the page"),
}
SIMPLE = {p: verb for verb, ps in PHRASES.items() for p in ps}

GO = ("go to", "switch to", "focus", "jump to", "show me", "take me to")
PRESS = ("press", "hit", "push", "key", "tap")
WORKSPACE = ("workspace", "desktop", "space")
TIMES_RE = re.compile(r"^(?P<chord>.+?)(?: (?P<n>[a-z0-9]+) times| (?P<w>once|twice|thrice))$")

HELP = (
    "send", "new line", "scratch that", "press escape", "go to T3 Code", "workspace 3",
    "next window", "scroll down", "copy that", "paste", "delete last word", "select all",
)


def normalise(text: str) -> str:
    t = str(text or "").lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"(?<=[a-z])-(?=[a-z0-9])", " ", t)
    t = t.replace("+", " ")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    t = re.sub(r"(?<![a-z])'|'(?![a-z])", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    changed = True
    while changed and t:
        changed = False
        for w in LEAD:
            if t.startswith(w + " ") and len(t) > len(w) + 1:
                t, changed = t[len(w) + 1:], True
        for w in TRAIL:
            if t.endswith(" " + w) and len(t) > len(w) + 1:
                t, changed = t[: -len(w) - 1], True
    return t


def aliases(path: Path | None = None) -> dict[str, str]:
    """The owner's own: `heard<TAB>means` lines in ~/.config/shuush/command-aliases.tsv."""
    path = path or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "shuush" / "command-aliases.tsv"
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "\t" not in line or line.lstrip().startswith("#"):
                continue
            heard, means = line.split("\t", 1)
            heard, means = normalise(heard), normalise(means)
            if heard and means:
                out[heard] = means
    except OSError:
        pass
    return out


def number(word: str, lo: int = 1, hi: int = MAX_TIMES) -> int | None:
    w = word.strip()
    n = int(w) if w.isdigit() else NUMBERS.get(w)
    return n if n is not None and lo <= n <= hi else None


def chord(words: str) -> dict | None:
    """'control shift t' -> {"mods": ["CTRL", "SHIFT"], "key": "t"}; None when it is not a chord."""
    toks = words.split()
    mods: list[str] = []
    while toks and toks[0] in MODS:
        m = MODS[toks.pop(0)]
        if m in mods:
            return None
        mods.append(m)
    rest = " ".join(toks)
    if rest.endswith(" key") and rest[:-4] in KEYS:
        rest = rest[:-4]
    if rest in KEYS:
        key = KEYS[rest]
    elif rest in LETTERS and mods:
        key = LETTERS[rest]
    elif rest.isdigit() and len(rest) == 1 and mods:
        key = rest
    else:
        return None
    return {"mods": mods, "key": key}


def chord_name(c: dict) -> str:
    names = {"CTRL": "Ctrl", "SHIFT": "Shift", "ALT": "Alt"}
    keys = {"Return": "Enter", "Prior": "Page Up", "Next": "Page Down", "BackSpace": "Backspace", "space": "Space"}
    k = keys.get(c["key"], c["key"])
    k = k.upper() if len(k) == 1 else k
    return "+".join([names[m] for m in c["mods"]] + [k])


def _press(rest: str) -> dict | None:
    m = TIMES_RE.match(rest)
    times = 1
    if m:
        if m.group("w"):
            times = {"once": 1, "twice": 2, "thrice": 3}[m.group("w")]
        else:
            n = number(m.group("n"))
            if n is None:
                return None
            times = n
        rest = m.group("chord")
    c = chord(rest)
    if not c:
        return None
    return {"verb": "keys", "chord": c, "times": times}


def _delete_words(t: str) -> dict | None:
    m = re.fullmatch(r"delete (?:the )?(?:last )?(?:(?P<n>[a-z0-9]+) )?words?", t)
    if not m:
        return None
    n = 1
    if m.group("n"):
        n = number(m.group("n"))
        if n is None:
            return None
    elif t.endswith("words"):
        return None
    return {"verb": "delete_word", "times": n}


def parse(text: str, alias: dict[str, str] | None = None) -> dict:
    t = normalise(text)
    if not t:
        return {"verb": "nothing"}
    alias = aliases() if alias is None else alias
    t = alias.get(t, t)
    if t in SIMPLE:
        v = SIMPLE[t]
        if v == "newline":
            return {"verb": "newline", "times": 1}
        if v == "paragraph":
            return {"verb": "newline", "times": 2}
        if v in ("next_window", "previous_window"):
            return {"verb": "cycle", "step": 1 if v == "next_window" else -1}
        if v.startswith("scroll_"):
            return {"verb": "scroll", "to": v[len("scroll_"):]}
        return {"verb": v}
    m = re.fullmatch(r"(?:(?:go to|switch to) )?(?:the )?(?:%s) (?:number )?(?P<n>[a-z0-9]+)" % "|".join(WORKSPACE), t)
    if m:
        n = number(m.group("n"), 1, 10)
        return {"verb": "workspace", "n": n} if n else miss(t)
    m = re.fullmatch(r"(?:(?:number|option) )?(?P<n>[a-z0-9]+)|(?:the )?(?P<o>first|second|third|fourth|fifth)(?: one)?", t)
    if m:
        n = number(m.group("n"), 1, 5) if m.group("n") else ORDINALS[m.group("o")]
        if n:
            return {"verb": "pick", "n": n}
    for p in PRESS:
        if t.startswith(p + " "):
            r = _press(t[len(p) + 1:])
            return r or miss(t)
    r = _delete_words(t)
    if r:
        return r
    for g in GO:
        if t.startswith(g + " "):
            name = t[len(g) + 1:].strip()
            if name.startswith("the "):
                name = name[4:]
            if name.endswith(" window"):
                name = name[:-7]
            return {"verb": "focus", "name": name} if name else miss(t)
    return miss(t)


def phrases() -> list[str]:
    return sorted({p for ps in PHRASES.values() for p in ps} | {g for g in GO} | {p for p in PRESS})


def miss(t: str) -> dict:
    best, score = "", 0.0
    for p in sorted(SIMPLE):
        s = difflib.SequenceMatcher(None, t, p).ratio()
        if s > score:
            best, score = p, s
    for head in ("press escape", "press enter", "go to ", "workspace "):
        if t.split(" ")[0] == head.split(" ")[0] and head.strip() != t:
            best, score = head.strip(), max(score, 0.7)
            break
    return {"verb": "miss", "near": best if score >= 0.7 else ""}


def terms() -> list[str]:
    """What a command take's recognition is biased toward ([profiles.do] vocabulary)."""
    words = [
        "send", "submit", "new line", "new paragraph", "scratch that", "undo that", "undo", "redo",
        "press", "enter", "escape", "tab", "shift tab", "control c", "control", "shift", "alt",
        "go to", "switch to", "workspace", "next window", "previous window", "scroll down", "scroll up",
        "copy that", "paste", "cut that", "delete last word", "delete last sentence", "select all",
        "close window", "next agent", "what can I say", "confirm", "cancel", "never mind",
        "page up", "page down", "backspace", "arrow", "T3 Code", "Zen", "kitty",
    ]
    return words


def main(argv: list[str]) -> int:
    verb = argv[0] if argv else ""
    if verb == "parse" and len(argv) > 1:
        print(json.dumps(parse(" ".join(argv[1:]))))
        return 0
    if verb == "terms":
        print("\n".join(terms()))
        return 0
    if verb == "list":
        print("\n".join(HELP))
        return 0
    print("usage: shuush_command.py parse WORDS | terms | list", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
