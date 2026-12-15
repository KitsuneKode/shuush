#!/usr/bin/env python3
"""Words to kuwai act steps (plan.v1), stages 0 and 1 of the F10 loop.

    parse(text, catalog, alts=(), alias=None) -> Parse | None

Stage 0: of the heard words, the owner's alias for them (command-aliases.tsv)
and any alternatives the recogniser offers, the first that parses whole wins.
Stage 1: closed templates with slots, filled from kuwai's catalog
(`kuwai act catalog --principal owner-voice`: monitors, apps, panels), chained
with "then", "and", commas, or one command straight after another ("monitor 1
workspace 1 open chrome come back here"). "Come back here", "back to where I
was" is origin.return: the place the owner was at key-down.

Every clause must parse, or nothing does (None: the caller keeps today's
grammar). A negation, a question or a clause no template covers is None. Known
mishearings ("Monday" for "monitor", "work screen" for "workspace") are
rewritten only to a noun that a number must then follow, and the parse says so
(`repaired`). Apps are named through ALIASES (spoken name to desktop ids, the
first installed wins), an app's own id, or its desktop entry's exact name;
never a guess between two.

Pure: no I/O but the alias file, which the caller may pass instead.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_command as grammar  # noqa: E402

MAX_STEPS = 6

ALIASES: dict[str, tuple[str, ...]] = {
    "chrome": ("google-chrome", "chromium"),
    "google chrome": ("google-chrome",),
    "google": ("google-chrome",),
    "the browser": ("google-chrome", "zen", "firefox", "brave-browser"),
    "browser": ("google-chrome", "zen", "firefox", "brave-browser"),
    "firefox": ("firefox",),
    "zen": ("zen",),
    "zen browser": ("zen",),
    "brave": ("brave-browser",),
    "t3": ("t3code",),
    "t3 code": ("t3code",),
    "t3code": ("t3code",),
    "kitty": ("kitty",),
    "terminal": ("kitty", "com.mitchellh.ghostty", "foot", "alacritty", "org.wezfurlong.wezterm"),
    "a terminal": ("kitty", "com.mitchellh.ghostty", "foot", "alacritty"),
    "the terminal": ("kitty", "com.mitchellh.ghostty", "foot", "alacritty"),
    "ghostty": ("com.mitchellh.ghostty",),
    "whatsapp": ("com.rtosta.zapzap",),
    "whats app": ("com.rtosta.zapzap",),
    "zapzap": ("com.rtosta.zapzap",),
    "zap zap": ("com.rtosta.zapzap",),
    "telegram": ("org.telegram.desktop",),
    "discord": ("vesktop", "discord"),
    "vesktop": ("vesktop",),
    "obsidian": ("obsidian",),
    "notes": ("obsidian",),
    "zed": ("dev.zed.Zed",),
    "cursor": ("cursor",),
    "antigravity": ("antigravity",),
    "claude": ("com.anthropic.Claude",),
    "claude desktop": ("com.anthropic.Claude",),
    "chatgpt": ("chatgpt",),
    "chat gpt": ("chatgpt",),
    "files": ("org.kde.dolphin", "org.gnome.Nautilus", "thunar"),
    "file manager": ("org.kde.dolphin", "org.gnome.Nautilus", "thunar"),
    "dolphin": ("org.kde.dolphin",),
    "yazi": ("yazi",),
    "music": ("cider", "com.github.th-ch.youtube-music"),
    "cider": ("cider",),
    "youtube music": ("com.github.th-ch.youtube-music",),
    "obs": ("com.obsproject.Studio",),
    "gimp": ("org.gimp.GIMP",),
    "blender": ("blender",),
    "vlc": ("vlc",),
    "mpv": ("mpv",),
    "task manager": ("io.missioncenter.MissionCenter",),
    "mission center": ("io.missioncenter.MissionCenter",),
    "btop": ("btop",),
    "htop": ("htop",),
    "password manager": ("com.onepassword.OnePassword",),
    "1password": ("com.onepassword.OnePassword",),
    "one password": ("com.onepassword.OnePassword",),
    "reaper": ("io.github.kitsunekode.Reaper", "reaper"),
    "volume control": ("org.pulseaudio.pavucontrol",),
    "pavucontrol": ("org.pulseaudio.pavucontrol",),
    "easy effects": ("com.github.wwmm.easyeffects",),
    "kdenlive": ("org.kde.kdenlive",),
    "okular": ("org.kde.okular",),
    "pdf viewer": ("org.kde.okular",),
    "neovim": ("org.neovim.nvim",),
    "shuush studio": ("shuush-studio",),
    "studio": ("shuush-studio",),
    "zoom": ("Zoom",),
    "localsend": ("localsend",),
    "local send": ("localsend",),
}

PANEL_WORDS: dict[str, str] = {
    "calendar": "calendar", "power": "power", "power menu": "power", "launcher": "launcher",
    "app launcher": "launcher", "settings": "settings", "system": "system", "theme": "theme", "themes": "theme",
    "keys": "keys", "switcher": "switcher", "window switcher": "switcher", "updates": "updates", "media": "media",
    "media player": "media", "timer": "timer", "agents": "agents", "usage": "usage", "read": "read",
    "cleanup": "cleanup", "meeting": "meeting", "commands": "commands", "kura": "kura",
    "notifications": "notifications", "controls": "controls", "control center": "controls",
    "quick settings": "controls", "sound": "sound", "audio": "sound", "clipboard": "clipboard",
    "assistant": "assistant",
}

MONITOR_WORDS = {
    "laptop": "laptop", "laptop's": "laptop", "built in": "laptop", "internal": "laptop", "small": "laptop",
    "external": "external", "big": "external", "large": "external", "left": "left", "right": "right",
}

MISHEARD = {
    "monday": "monitor", "mondays": "monitor", "monitors": "monitor", "monitor's": "monitor", "money tor": "monitor",
    "monitor a": "monitor", "work screen": "workspace", "work space": "workspace", "workspaces": "workspace",
    "work spaces": "workspace", "works base": "workspace", "workplace": "workspace", "most piece": "workspace",
    "work piece": "workspace", "works space": "workspace", "work base": "workspace",
    "come back hair": "come back here", "come back hear": "come back here", "back hear": "back here",
    "comeback": "come back", "come bake": "come back", "where i were": "where i was",
    "crome": "chrome", "krome": "chrome", "chrome's": "chrome", "chromes": "chrome", "grome": "chrome",
    "tea three": "t3", "t three": "t3", "tee three": "t3", "t 3": "t3", "t3's": "t3", "kitty's": "kitty",
    "what's app": "whatsapp", "whatsapps": "whatsapp", "go too": "go to", "go two": "go to", "goto": "go to",
    "got to": "go to", "gotta": "go to",
}
NOUN_ONLY = {"monitor", "workspace"}

LEAD = ("hey kuu", "kuu", "hey", "okay", "ok", "alright", "right", "so", "and", "then", "please", "can you",
        "could you", "would you", "will you", "can we", "i want to", "i'd like to", "i would like to", "let's",
        "lets", "go ahead and", "just", "now")
TRAIL = ("please", "for me", "now", "thanks", "thank you", "right now")
NEGATION = re.compile(r"\b(?:not|never|no|don't|dont|do not|doesn't|shouldn't|can't|cannot|won't|without|instead|"
                      r"wait|cancel|stop it|nevermind|never mind)\b")
QUESTION = re.compile(r"^(?:what|which|where|who|why|how|is|are|am|do|does|did|was|were|should|have|has)\b")
SPLIT = re.compile(r"\s*(?:[,;.!?]|\band then\b|\bthen\b|\band\b|\bafter that\b|\balso\b)\s*")

STARTS = {"open", "launch", "start", "run", "go", "switch", "jump", "focus", "move", "send", "put", "throw", "come",
          "back", "take", "bring", "pull", "show", "close", "mute", "unmute", "volume", "set", "turn", "pause", "play",
          "resume", "next", "skip", "previous", "lock", "fullscreen", "full", "make", "float", "tile", "unfloat",
          "center", "centre", "exit", "leave", "toggle", "monitor", "screen", "display", "workspace", "desktop",
          "louder", "quieter", "softer", "return", "get", "head", "where", "undo"}

UNITS = {"zero": 0, "oh": 0, "one": 1, "won": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
         "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
         "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
        "eighty": 80, "ninety": 90}
SLOT_SLIPS = {"to": 2, "too": 2, "for": 4, "fore": 4, "tree": 3, "free": 3, "ate": 8, "won": 1, "wan": 1}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "ninth": 9, "tenth": 10}
SLOT_NOUNS = ("monitor", "screen", "display", "workspace", "desktop")

UNDO = re.compile(r"^(?:undo|reverse|revert) (?:that|this|it|that move|the move|the last (?:one|thing|command|action|"
                  r"move|step)|what you (?:just )?did)$|^(?:put|set) (?:it|that|things|everything|it all) back$|"
                  r"^take that back$")


@dataclass
class Catalog:
    """The slots kuwai fills from the live desk, for the owner's voice."""
    actions: set[str] = field(default_factory=set)
    apps: list[str] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    panels: set[str] = field(default_factory=set)
    monitors: list[str] = field(default_factory=list)
    phrases: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def from_doc(cls, doc: dict | None, names: dict[str, str] | None = None) -> "Catalog | None":
        if not isinstance(doc, dict) or not isinstance(doc.get("actions"), list):
            return None
        c = cls(names={fold(k): v for k, v in (names or {}).items() if fold(k)})
        for a in doc["actions"]:
            if not isinstance(a, dict) or not isinstance(a.get("id"), str):
                continue
            c.actions.add(a["id"])
            props = (a.get("args") or {}).get("properties") or {}
            if a["id"] == "app.open":
                c.apps = [x for x in (props.get("app") or {}).get("enum") or [] if isinstance(x, str)]
            if a["id"] == "panel.open":
                c.panels = {x for x in (props.get("panel") or {}).get("enum") or [] if isinstance(x, str)}
            if a["id"] == "monitor.focus":
                for alt in (props.get("monitor") or {}).get("oneOf") or []:
                    if alt.get("x-enum") == "monitors":
                        c.monitors = [x for x in alt.get("enum") or [] if isinstance(x, str)]
        for al in doc.get("aliases") or []:
            if isinstance(al, dict) and al.get("action") in c.actions and isinstance(al.get("phrase"), str):
                c.phrases[fold(al["phrase"])] = {"action": al["action"], "args": dict(al.get("args") or {})}
        return c

    def app(self, spoken: str) -> str | None:
        """One installed desktop id for a spoken app name, or None."""
        s = fold(spoken)
        if not s:
            return None
        have = set(self.apps)
        for want in ALIASES.get(s, ()):
            if want in have:
                return want
        if s in ALIASES:
            return None
        if s in self.names and self.names[s] in have:
            return self.names[s]
        hits = [a for a in self.apps if fold(a) == s or fold(a.split(".")[-1]) == s]
        return hits[0] if len(hits) == 1 else None


@dataclass
class Parse:
    steps: list[dict]
    stage: str = "s1"
    repaired: bool = False
    candidate: int = 0
    undo: bool = False

    def request(self, origin: dict | None = None, ref: str = "") -> dict:
        req = {"v": 1, "principal": "owner-voice", "steps": self.steps}
        if origin:
            req["origin"] = origin
        if ref:
            req["ref"] = ref[:64]
        return req


def fold(text: str) -> str:
    t = str(text or "").lower().replace("’", "'")
    t = re.sub(r"[-_]+", " ", t)
    t = re.sub(r"[^a-z0-9' .]+", " ", t)
    t = t.replace(".", " ")
    return re.sub(r"\s+", " ", t).strip()


def _strip(t: str) -> str:
    changed = True
    while changed and t:
        changed = False
        for w in LEAD:
            if t.startswith(w + " "):
                t, changed = t[len(w) + 1:], True
        for w in TRAIL:
            if t.endswith(" " + w):
                t, changed = t[: -len(w) - 1], True
    return t.strip()


def _clean(text: str) -> str:
    t = str(text or "").lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"(?<=[a-z])-(?=[a-z0-9])", " ", t)
    t = re.sub(r"(\d+)\s*%", r"\1 percent", t)
    t = re.sub(r"[^a-z0-9',;.!? ]+", " ", t)
    t = re.sub(r"\s*([,;.!?])\s*", r" \1 ", t)
    return re.sub(r"\s+", " ", t).strip()


def _number_words(words: list[str]) -> list[str]:
    """Spoken numbers to digits ("thirty five" -> "35", "a hundred" -> "100")."""
    out: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        if w in TENS:
            n = TENS[w]
            if i + 1 < len(words) and words[i + 1] in UNITS and 0 < UNITS[words[i + 1]] < 10:
                n += UNITS[words[i + 1]]
                i += 1
            out.append(str(n))
        elif w == "hundred" and out and out[-1] in ("a", "one"):
            out[-1] = "100"
        elif w in UNITS and w not in ("oh", "won"):
            out.append(str(UNITS[w]))
        else:
            out.append(w)
        i += 1
    return out


def _repair(t: str) -> tuple[str, bool, bool]:
    """(text, a mishearing was rewritten, one was rewritten to a bare noun a number must follow)."""
    out, noun = " " + t + " ", False
    for heard in sorted(MISHEARD, key=len, reverse=True):
        if " " + heard + " " in out:
            noun = noun or MISHEARD[heard] in NOUN_ONLY
            out = out.replace(" " + heard + " ", " " + MISHEARD[heard] + " ")
    out = out.strip()
    return out, out != t, noun


def _slots(words: list[str]) -> list[str]:
    """After a monitor or workspace noun: "to"/"too" are 2, "for" 4, an ordinal before one its number."""
    out = [w for i, w in enumerate(words) if not (w == "number" and i and words[i - 1] in SLOT_NOUNS)]
    for i, w in enumerate(out):
        if w in ORDINALS and i + 1 < len(out) and out[i + 1] in SLOT_NOUNS:
            out[i], out[i + 1] = out[i + 1], str(ORDINALS[w])
    for i in range(1, len(out)):
        if out[i - 1] in SLOT_NOUNS and out[i] in SLOT_SLIPS:
            nxt = out[i + 1] if i + 1 < len(out) else ""
            if not nxt or nxt in SLOT_NOUNS or nxt in STARTS or nxt in ("on", "of", "in", ",", ";", ".", "!", "?"):
                out[i] = str(SLOT_SLIPS[out[i]])
    return out


def prepare(text: str) -> tuple[str, bool, bool]:
    """(clause-ready text, a known mishearing was rewritten, one was rewritten to a bare noun)."""
    t, fixed, noun = _repair(_clean(text))
    return " ".join(_slots(_number_words(t.split()))), fixed, noun


MON = r"(?:monitor|screen|display)"
WS = r"(?:workspace|desktop|space)"
GO = r"(?:(?:go|switch|jump|move|get|head|take me|bring me|get me)(?: over)? to |show(?: me)? |focus(?: on)? |over to |to )?"
MW = r"(?:the )?(" + "|".join(sorted(map(re.escape, MONITOR_WORDS), key=len, reverse=True)) + r")(?: " + MON + r")?"
MWN = r"(?:the )?(" + "|".join(sorted(map(re.escape, MONITOR_WORDS), key=len, reverse=True)) + r") " + MON
THIS = r"(?:this|this window|the window|it|that|that window|this one)"
BACK = re.compile(r"^(?:(?:come|go|get|head|take me|bring me|jump|switch) )?back(?: here| to here| to where i was| to "
                  r"where i started| where i was| to my spot| to the start| to my window| to where we were)?$|"
                  r"^(?:return|go home)(?: here| to where i was)?$|^(?:to )?where i was$")


def _mon(word: str) -> str | int | None:
    if word.isdigit():
        n = int(word)
        return n if 1 <= n <= 8 else None
    return MONITOR_WORDS.get(word)


def _ws(word: str) -> int | None:
    if word.isdigit() and 1 <= int(word) <= 10:
        return int(word)
    return None


def _target(t: str) -> dict | None:
    """A place: {"workspace": n, "monitor": m} (either may be missing)."""
    m = re.fullmatch(r"(?:the )?" + MON + r" (\d+)(?: and)?(?: on)?(?: the)? " + WS + r" (\d+)", t)
    if m:
        return _place(m[2], m[1])
    m = re.fullmatch(WS + r" (\d+)(?: on| of| in| at)(?: the)? " + MON + r" (\d+)", t)
    if m:
        return _place(m[1], m[2])
    m = re.fullmatch(WS + r" (\d+)(?: on| of| in| at) " + MW, t)
    if m:
        return _place(m[1], m[2])
    m = re.fullmatch(MW + " " + WS + r" (\d+)", t)
    if m:
        return _place(m[2], m[1])
    m = re.fullmatch(r"(?:the )?" + WS + r" (\d+)", t)
    if m:
        return _place(m[1], None)
    m = re.fullmatch(r"(?:the )?" + MON + " " + WS + r" (\d+)", t)
    if m:
        return _place(m[1], None)
    m = re.fullmatch(r"(?:the )?" + MON + r" (\d+)", t)
    if m:
        mon = _mon(m[1])
        return {"monitor": mon} if mon is not None else None
    m = re.fullmatch(MWN, t)
    if m:
        return {"monitor": MONITOR_WORDS[m[1]]}
    return None


def _place(ws: str | None, mon: str | None) -> dict | None:
    out: dict = {}
    if ws is not None:
        n = _ws(ws)
        if n is None:
            return None
        out["workspace"] = n
    if mon is not None:
        m = _mon(mon)
        if m is None:
            return None
        out["monitor"] = m
    return out or None


def _go(place: dict) -> dict:
    if "workspace" in place:
        args = {"workspace": place["workspace"]}
        if "monitor" in place:
            args["monitor"] = place["monitor"]
        return {"action": "workspace.go", "args": args}
    return {"action": "monitor.focus", "args": {"monitor": place["monitor"]}}


def _window(word: str | None, prev: list[dict], cat: Catalog):
    if not word:
        return None
    if re.fullmatch(r"(?:it|that|that window|that one)", word) and prev and prev[-1]["action"] in ("app.open", "app.focus_or_open"):
        return "$last.window"
    if re.fullmatch(THIS, word):
        return "$origin.window"
    app = cat.app(re.sub(r"^the ", "", word))
    return {"app": app} if app else None


def clause(t: str, cat: Catalog, prev: list[dict]) -> list[dict] | None:
    """One clause -> its steps (one, or two for "open chrome on workspace 3"), or None."""
    t = _strip(t)
    if not t:
        return None
    if t in cat.phrases:
        return [dict(cat.phrases[t], args=dict(cat.phrases[t]["args"]))]
    if BACK.fullmatch(t):
        return [{"action": "origin.return", "args": {}}] if "origin.return" in cat.actions else None
    if re.fullmatch(r"(?:go )?(?:back to )?(?:the )?(?:previous|last) " + WS + r"|" + WS + r" back", t):
        return [{"action": "workspace.back", "args": {}}]
    m = re.fullmatch(GO + r"(.+)", t)
    place = _target(m[1] if m else t)
    if place:
        return [_go(place)]

    m = re.fullmatch(r"(?:open|launch|start|run)(?: up)? (?:a new |another new |a |an |the |new |another )?(.+?)"
                     r"(?: on| in| at)(?: the)? (.+)", t)
    if m:
        place = _target(m[2])
        app = cat.app(re.sub(r" (?:window|app)$", "", m[1]))
        if place and app:
            return [_go(place), {"action": "app.open", "args": {"app": app}}]
    m = re.fullmatch(r"(?:open|launch|start|run)(?: up)? (?:a new |another new |a |an |the |new |another )?(.+?)", t)
    if m:
        app = cat.app(re.sub(r" (?:window|app|application)$", "", m[1]))
        if app:
            return [{"action": "app.open", "args": {"app": app}}]
    m = re.fullmatch(r"(?:bring up|pull up|show me|show|switch to|go to|jump to|take me to|get me|bring)(?: the| my)? "
                     r"(.+?)(?: up)?", t)
    if m:
        app = cat.app(re.sub(r" (?:window|app|application)$", "", m[1]))
        if app:
            return [{"action": "app.focus_or_open", "args": {"app": app}}]
    m = re.fullmatch(r"focus(?: on)?(?: the| my)? (.+)", t)
    if m:
        app = cat.app(re.sub(r" (?:window|app|application)$", "", m[1]))
        if app:
            return [{"action": "window.focus", "args": {"window": {"app": app}}}]

    m = re.fullmatch(r"(?:move|send|put|throw|take) (.+?) (?:over )?to (.+)", t)
    if m:
        win = _window(m[1], prev, cat)
        place = _target(m[2])
        if win is not None and place:
            if "workspace" in place:
                args = {"window": win, "workspace": place["workspace"]}
                if "monitor" in place:
                    args["monitor"] = place["monitor"]
                return [{"action": "window.move_to_workspace", "args": args}]
            return [{"action": "window.move_to_monitor", "args": {"window": win, "monitor": place["monitor"]}}]

    m = re.fullmatch(r"(?:make |put )?(?:(.+?) )?(?:go )?(?:into |in )?full ?screen", t) \
        or re.fullmatch(r"full ?screen (.+)", t)
    if m and (m[1] or "") not in ("exit", "leave", "un", "no", "stop", "toggle", "quit", "get out of"):
        win = _window(m[1], prev, cat) if m[1] else "focused"
        if win is not None:
            return [{"action": "window.fullscreen", "args": {"window": win, "state": "on"}}]
    if re.fullmatch(r"(?:exit|leave|un|stop|quit|get out of) ?full ?screen", t):
        return [{"action": "window.fullscreen", "args": {"window": "focused", "state": "off"}}]
    if re.fullmatch(r"toggle full ?screen", t):
        return [{"action": "window.fullscreen", "args": {"window": "focused", "state": "toggle"}}]
    m = re.fullmatch(r"(?:make )?(?:(.+?) )?(float|floating|tile|tiled|unfloat|stop floating)", t) \
        or re.fullmatch(r"(float|tile|unfloat)( .+)", t)
    if m:
        if m[1] in ("float", "tile", "unfloat"):
            word, how = m[2].strip(), m[1]
        else:
            word, how = m[1], m[2]
        win = _window(word, prev, cat) if word else "focused"
        if win is not None:
            return [{"action": "window.float", "args": {"window": win,
                                                        "state": "on" if how in ("float", "floating") else "off"}}]
    m = re.fullmatch(r"(?:cent(?:er|re))(?: (" + THIS + r"))?(?: window)?", t)
    if m:
        return [{"action": "window.center", "args": {"window": _window(m[1], prev, cat) if m[1] else "focused"}}]

    m = re.fullmatch(r"(open|show|show me|close|hide|toggle)(?: the| my)? (.+?)(?: panel| page| menu)?", t)
    if m:
        p = PANEL_WORDS.get(m[2])
        if p and p in cat.panels:
            act = {"open": "panel.open", "show": "panel.open", "show me": "panel.open", "close": "panel.close",
                   "hide": "panel.close", "toggle": "panel.toggle"}[m[1]]
            return [{"action": act, "args": {"panel": p}}]
    if re.fullmatch(r"(?:close|hide) (?:the |this )?panel", t) and "panel.close" in cat.actions:
        return [{"action": "panel.close", "args": {}}]

    m = re.fullmatch(r"(?:set |put |turn )?(?:the )?(?:volume|sound)(?: level)? (?:to |at )?(\d+)(?: percent)?", t) \
        or re.fullmatch(r"(?:set |put |turn )(?:the )?(?:volume|sound) (?:to |at )(\d+)(?: percent)?", t)
    if m and 0 <= int(m[1]) <= 100:
        return [{"action": "volume.set", "args": {"level": int(m[1])}}]
    m = re.fullmatch(r"(?:turn )?(?:the )?(?:volume|sound|it) (up|down)(?: by (\d+)(?: percent)?)?|"
                     r"turn (?:the )?(?:volume|sound|it) (up|down)(?: by (\d+)(?: percent)?)?", t)
    if m:
        way, by = m[1] or m[3], m[2] or m[4]
        n = int(by) if by else 10
        if 1 <= n <= 50:
            return [{"action": "volume.step", "args": {"delta": n if way == "up" else -n}}]
    if t in ("louder", "quieter", "softer"):
        return [{"action": "volume.step", "args": {"delta": 10 if t == "louder" else -10}}]
    m = re.fullmatch(r"(mute|unmute)(?: the)?(?: sound| volume| audio| speakers?| everything)?", t)
    if m:
        return [{"action": "volume.mute", "args": {"state": "on" if m[1] == "mute" else "off"}}]

    m = re.fullmatch(r"(pause|play|resume|stop)(?: the)?(?: music| song| track| playback| media| it)?", t)
    if m and not (m[1] == "stop" and t == "stop"):
        cmd = {"pause": "pause", "stop": "pause", "play": "play", "resume": "play"}[m[1]]
        return [{"action": "media.control", "args": {"command": cmd}}]
    m = re.fullmatch(r"(?:next|skip)(?: the)? (?:track|song)|skip(?: this)?(?: one)?|(?:previous|last) (?:track|song)", t)
    if m:
        cmd = "previous" if t.startswith(("previous", "last")) else "next"
        return [{"action": "media.control", "args": {"command": cmd}}]
    if re.fullmatch(r"lock (?:the |my )?(?:screen|computer|laptop|session|desktop)", t):
        return [{"action": "session.lock", "args": {}}]
    return None


def _segment(words: list[str], cat: Catalog, prev: list[dict], depth: int = 0) -> list[dict] | None:
    """The words as one or more commands back to back, each starting on a command word."""
    t = " ".join(words)
    whole = clause(t, cat, prev)
    if whole is not None:
        return whole
    if depth >= MAX_STEPS - 1:
        return None
    for i in range(len(words) - 1, 0, -1):
        if words[i] not in STARTS:
            continue
        head = _segment(words[:i], cat, prev, depth + 1)
        if head is None:
            continue
        tail = _segment(words[i:], cat, prev + head, depth + 1)
        if tail is not None:
            return head + tail
    return None


def _merge(steps: list[dict]) -> list[dict]:
    """"Monitor 2, workspace 3": focusing a monitor, then a workspace with none named, is that workspace there."""
    out: list[dict] = []
    for s in steps:
        if out and s["action"] == "workspace.go" and "monitor" not in s["args"] \
                and out[-1]["action"] == "monitor.focus":
            out[-1] = {"action": "workspace.go", "args": dict(s["args"], monitor=out[-1]["args"]["monitor"])}
            continue
        out.append(s)
    return out


def _steps(text: str, cat: Catalog) -> tuple[list[dict], bool] | None:
    t, fixed, noun = prepare(text)
    if not t or NEGATION.search(t) or QUESTION.match(_strip(t)):
        return None
    if noun and not re.search(r"\b\d+\b", t):
        return None
    steps: list[dict] = []
    for part in [p for p in SPLIT.split(t) if p.strip()]:
        words = _strip(part).split()
        if not words:
            continue
        got = _segment(words, cat, steps)
        if got is None:
            return None
        steps += got
    steps = _merge(steps)
    if not steps or len(steps) > MAX_STEPS or any(s["action"] not in cat.actions for s in steps):
        return None
    return steps, fixed


def is_undo(text: str) -> bool:
    return bool(UNDO.fullmatch(_strip(re.sub(r"[,;.!?]", " ", prepare(text)[0]).strip())))


def candidates(text: str, alts=(), alias: dict | None = None) -> list[str]:
    """Stage 0's choices in order: the words, the owner's alias for them, the recogniser's alternatives."""
    out = [str(text or "")]
    alias = grammar.aliases() if alias is None else alias
    norm = grammar.normalise(text)
    if norm in alias:
        out.append(alias[norm])
    out += [str(a) for a in alts if isinstance(a, str)]
    seen, uniq = set(), []
    for c in out:
        k = grammar.normalise(c)
        if k and k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq


def parse(text: str, cat: Catalog | None, alts=(), alias: dict | None = None) -> Parse | None:
    if cat is None:
        return None
    for i, cand in enumerate(candidates(text, alts, alias)):
        got = _steps(cand, cat)
        if got is not None:
            return Parse(steps=got[0], stage="s1" if i == 0 else "s0", repaired=got[1], candidate=i)
    return None


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "parse":
        cat = Catalog.from_doc(json.load(sys.stdin))
        p = parse(" ".join(argv[1:]), cat, alias={})
        print(json.dumps(None if p is None else {"steps": p.steps, "stage": p.stage, "repaired": p.repaired}))
        return 0 if p else 1
    print("usage: shuush_act_words.py parse WORDS < catalog.json", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
