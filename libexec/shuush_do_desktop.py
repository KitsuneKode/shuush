#!/usr/bin/env python3
"""The desktop as a grammar module of the Do key's router (shuush_do.MODULES, after the
agents): route(text, ctx) claims what shuush_command_desktop parses (and a key bind said by
its description), act(plan, ...) runs its own plans, terms(ctx) and groups() add its words
to the command profile's vocabulary and to "what can I say".

Asked before the core grammar, it leaves the core what the core parses whole ("workspace
three", "close this window", "press escape") and the core's "go to <name>".

Three ways to reach the desktop, in this order:

  kuwai     Its key binds by description (`hyprctl repl 'return kuwai.palette()'`,
            run with `hyprctl dispatch "kuwai.run('bN')"`): voice and keys run the same
            function. Its shell over `qs ipc` (panels, settings, launcher, Do Not Disturb,
            lock).
  Hyprland  Lua dispatchers built from checked values only (an address, a number, a
            screen name, a word from a fixed list), by window where Hyprland can.
  the rest  playerctl, wpctl, brightnessctl, loginctl; an app's own Exec line, detached.

A bind that acts on "the focused window" runs only while the window captured at
key-down still has focus (else a card asks "Do it in …?", answered by voice, and goes
back to that window first) and never while a kuwai panel has the keyboard. Closing,
quitting and killing ask first, answered only by voice. Apps start detached.

Plans (in do_ask.json, run by shuush_do.act): bind, launch, ipc, op, teach.
"""
from __future__ import annotations

import configparser
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import shuush_cider
import shuush_command as grammar
import shuush_command_desktop as words

KINDS = ("bind", "launch", "ipc", "op", "teach", "cmd")
BIND_ID = re.compile(r"^b[0-9]{1,4}$")
SCREEN_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,40}$")
DESKTOP_ID = re.compile(r"^[A-Za-z0-9_.+-]{1,120}\.desktop$")
IPC_WORD = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
DESTRUCTIVE = re.compile(r"\b(quit|kill|close|exit|log ?out|shut ?down|reboot|restart|power ?off|suspend|"
                         r"delete|remove|uninstall)\b")
SPELL = {"colour": "color", "centre": "center", "maximise": "maximize", "minimise": "minimize",
         "behaviour": "behavior", "favourite": "favorite", "organise": "organize", "grey": "gray",
         "minimised": "minimized", "maximised": "maximized"}
WINDOW_GROUPS = ("Windows", "Columns", "Screens", "Capture")

# verb -> (group, text) of kuwai's bind, the same function its keys run.
BINDS = {
    ("monitor", "next"): ("Screens", "Next screen"),
    ("monitor", "previous"): ("Screens", "Previous screen"),
    ("move_monitor", "left"): ("Screens", "Window to the screen on the left"),
    ("move_monitor", "right"): ("Screens", "Window to the screen on the right"),
    ("workspace_step", 1): ("Workspaces", "Next workspace"),
    ("workspace_step", -1): ("Workspaces", "Previous workspace"),
    ("workspace_empty", None): ("Workspaces", "First empty workspace on this screen"),
    ("workspace_back", None): ("Windows|Focus", "Previous workspace"),
    ("window", "fullscreen"): ("Windows", "Fullscreen"),
    ("window", "maximise"): ("Windows", "Maximise (bar and gaps stay)"),
    ("window", "float"): ("Windows", "Float / tile"),
    ("window", "tile"): ("Windows", "Float / tile"),
    ("window", "pin"): ("Windows", "Pin on every workspace"),
    ("window", "unpin"): ("Windows", "Pin on every workspace"),
    ("window", "bigger"): ("Windows|Resize", "Wider"),
    ("window", "smaller"): ("Windows|Resize", "Narrower"),
    ("window", "wider"): ("Windows|Resize", "Wider"),
    ("window", "narrower"): ("Windows|Resize", "Narrower"),
    ("window", "taller"): ("Windows|Resize", "Taller"),
    ("window", "shorter"): ("Windows|Resize", "Shorter"),
    ("window", "minimise"): ("Workspaces|Scratchpad", "Minimise window"),
    ("window", "restore"): ("Workspaces|Scratchpad", "Bring back the last minimised"),
    ("window", "scratchpad"): ("Workspaces|Scratchpad", "Move window to scratchpad"),
    ("scratchpad", None): ("Workspaces|Scratchpad", "Scratchpad"),
    ("new", "terminal"): ("Launch", "Terminal"),
    ("panel", "wifi"): ("Shell", "Wi-Fi networks"),
    ("panel", "bluetooth"): ("Shell", "Bluetooth"),
    ("panel", "clipboard"): ("Shell", "Clipboard"),
    ("screenshot", "area"): ("Capture", "Screenshot a region and annotate"),
    ("screenshot", "window"): ("Capture", "Screenshot the window you're in"),
    ("screenshot", "screen"): ("Capture", "Screenshot this monitor"),
    ("screenshot", "all"): ("Capture", "Screenshot every monitor"),
    ("media", "play_pause"): ("Hardware|Media", "Play / pause"),
    ("media", "next"): ("Hardware|Media", "Next track"),
    ("media", "previous"): ("Hardware|Media", "Previous track"),
    ("volume", "up"): ("Hardware|Audio", "Volume up"),
    ("volume", "down"): ("Hardware|Audio", "Volume down"),
    ("volume", "mute"): ("Hardware|Audio", "Mute"),
    ("volume", "unmute"): ("Hardware|Audio", "Mute"),
    ("mic", "mute"): ("Hardware|Audio", "Microphone on/off"),
    ("brightness", "up"): ("Hardware|Brightness", "Brighter"),
    ("brightness", "down"): ("Hardware|Brightness", "Dimmer"),
}
for _d in ("left", "right", "up", "down"):
    BINDS[("focus_dir", _d)] = ("Windows|Focus", f"Focus {_d}")
    BINDS[("swap", _d)] = ("Windows|Move", f"Move window {_d}")
for _n in range(1, 11):
    BINDS[("move_workspace", _n, False)] = ("Workspaces", f"Move window to workspace {_n}")
    BINDS[("move_workspace", _n, True)] = ("Workspaces", f"Send window to workspace {_n} (stay)")

SAY = {
    "fullscreen": "Fullscreen", "maximise": "Maximised", "float": "Floating", "tile": "Tiled", "pin": "Pinned",
    "unpin": "Unpinned", "centre": "Centred", "bigger": "Bigger", "smaller": "Smaller", "wider": "Wider",
    "narrower": "Narrower", "taller": "Taller", "shorter": "Shorter", "minimise": "Minimised",
    "restore": "Brought back", "scratchpad": "In the scratchpad",
}
PANEL_SAY = {"agents": "Agents", "usage": "Usage", "system": "System", "cleanup": "Cleanup", "meeting": "Meeting",
             "media": "Now Playing", "calendar": "Calendar", "power": "Power", "theme": "Themes", "keys": "Shortcuts",
             "updates": "Software Update", "activities": "More activities", "switcher": "Windows",
             "welcome": "Welcome", "read": "Read", "dictation": "Dictation", "launcher": "Search",
             "notifications": "Notifications", "sound": "Sound", "controls": "Controls", "wifi": "Wi-Fi",
             "bluetooth": "Bluetooth", "clipboard": "Clipboard", "commands": "Voice commands"}


def _do():
    import shuush_do
    return shuush_do


def _run(cmd: list[str], timeout: float = 3.0) -> tuple[int, str]:
    return _do()._run(cmd, timeout)


def fold(text: str) -> str:
    t = grammar.normalise(text)
    return " ".join(SPELL.get(w, w) for w in t.split())


# ── kuwai ────────────────────────────────────────────────────────────────────────


class Kuwai:
    """kuwai's binds, shell and app launcher. Absent (available() False) on any other desktop."""

    def __init__(self):
        self._palette: list[dict] | None = None

    def palette(self) -> list[dict]:
        if self._palette is None:
            self._palette = []
            if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
                code, out = _run(["hyprctl", "repl", "return kuwai.palette()"])
                line = next((ln for ln in reversed(out.splitlines()) if ln.startswith("[")), "")
                try:
                    doc = json.loads(line) if code == 0 and line else []
                except ValueError:
                    doc = []
                self._palette = [e for e in doc if isinstance(e, dict) and e.get("kind") == "bind"
                                 and BIND_ID.match(str(e.get("id") or ""))]
        return self._palette

    def available(self) -> bool:
        return bool(self.palette())

    def find(self, text: str, group: str = "") -> dict | None:
        hits = [e for e in self.palette() if str(e.get("text") or "") == text]
        if group:
            hits.sort(key=lambda e: 0 if str(e.get("group") or "") == group else 1)
        return hits[0] if hits else None

    def run(self, entry: dict) -> bool:
        bid = str(entry.get("id") or "")
        if not BIND_ID.match(bid):
            return False
        code, out = _run(["hyprctl", "dispatch", f"kuwai.run('{bid}')"])
        return code == 0 and out.startswith("ok")

    def shell(self) -> str:
        return _do().kuwai_shell()

    def has_app_launcher(self) -> bool:
        if not self.available() or not shutil.which("qs"):
            return False
        code, out = _run(["qs", "ipc", "-p", self.shell(), "show"])
        return code == 0 and bool(re.search(r"(?m)^target apps\n(?:[ \t]+[^\n]*\n)*?[ \t]+function open\(", out))

    def ipc(self, target: str, fn: str, *args: str) -> bool:
        if not shutil.which("qs") or not (IPC_WORD.match(target) and IPC_WORD.match(fn)):
            return False
        code, out = _run(["qs", "ipc", "-p", self.shell(), "call", target, fn, *[str(a) for a in args]], timeout=3)
        return code == 0 and out.strip() != "false"


class NoKuwai(Kuwai):
    def palette(self) -> list[dict]:
        return []

    def ipc(self, target: str, fn: str, *args: str) -> bool:
        return False


_KUWAI: Kuwai | None = None


def kuwai(ad=None) -> Kuwai:
    """The adapter's own kuwai (a test's fake), the live one under the Hyprland adapter, else none."""
    global _KUWAI
    own = getattr(ad, "kuwai", None)
    if own is not None:
        return own
    if type(ad).__name__ != "Hyprland" or os.environ.get("SHUUSH_DO_KUWAI") == "0":
        return NoKuwai()
    if _KUWAI is None:
        _KUWAI = Kuwai()
    return _KUWAI


REAL = ("Hyprland", "Sway", "Niri", "Key")


def _real(ad) -> bool:
    """Only the real adapters reach the real desktop; anything else (a test's fake) must bring
    its own apps, launcher, player and kuwai, or gets none."""
    return type(ad).__name__ in REAL


def _apps(ad) -> list[dict]:
    fn = getattr(ad, "apps", None)
    if fn:
        return fn()
    if not _real(ad):
        return []
    if not hasattr(ad, "_installed_apps"):
        ad._installed_apps = apps()
    return ad._installed_apps


def _screens(ad) -> list[dict]:
    fn = getattr(ad, "monitors", None)
    return fn() if fn else []


def _probe(ad, argv: list[str]) -> tuple[int, str]:
    fn = getattr(ad, "probe", None)
    if fn:
        return fn(argv)
    return _run(argv, 1) if _real(ad) and shutil.which(argv[0]) else (127, "")


def _exec(ad, argv: list[str]) -> bool:
    fn = getattr(ad, "run_cmd", None)
    if fn:
        return bool(fn(argv))
    return _real(ad) and bool(shutil.which(argv[0])) and _run(argv)[0] == 0


# ── apps (desktop entries) ───────────────────────────────────────────────────────


def _app_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    return [d / "applications" for d in dirs]


def apps() -> list[dict]:
    """Installed apps: [{"id", "name", "generic", "keywords", "exec", "terminal"}], one per id
    (the user's own entry wins), hidden ones left out."""
    seen: dict[str, dict] = {}
    for d in _app_dirs():
        try:
            files = sorted(d.rglob("*.desktop"))
        except OSError:
            continue
        for f in files:
            did = str(f.relative_to(d)).replace("/", "-")
            if did in seen or not DESKTOP_ID.match(did):
                continue
            cp = configparser.RawConfigParser(interpolation=None, strict=False)
            try:
                cp.read_string(f.read_text(encoding="utf-8", errors="replace"))
            except (OSError, configparser.Error):
                continue
            if not cp.has_section("Desktop Entry"):
                continue
            e = cp["Desktop Entry"]
            seen[did] = {"id": did, "name": e.get("Name", "").strip(), "generic": e.get("GenericName", "").strip(),
                         "keywords": [k.strip() for k in e.get("Keywords", "").split(";") if k.strip()],
                         "exec": e.get("Exec", ""), "terminal": e.get("Terminal", "false").lower() == "true",
                         "hidden": e.get("NoDisplay", "false").lower() == "true" or e.get("Hidden", "false").lower() == "true"
                         or e.get("Type", "Application") != "Application",
                         "categories": e.get("Categories", "")}
    return [a for a in seen.values() if a["name"] and not a["hidden"]]


def app_names(entries: list[dict]) -> list[str]:
    return [a["name"] for a in entries]


def launch_counts(ad) -> dict:
    """kuwai's launcher counts ({desktop id: {n, t}}), read only; {} without kuwai."""
    fn = getattr(ad, "launch_counts", None)
    if fn:
        return fn()
    if not _real(ad):
        return {}
    try:
        doc = json.loads((_do().rel.state_dir() / "kuwai" / "launcher.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    counts = doc.get("counts", doc) if isinstance(doc, dict) else {}
    return counts if isinstance(counts, dict) else {}


def by_use(entries: list[dict], counts: dict, now_ms: float) -> list[dict]:
    """The apps most opened lately first (kuwai's launcher frecency: uses over weeks since)."""
    def score(a):
        u = counts.get(a["id"].removesuffix(".desktop"))
        if not isinstance(u, dict):
            return 0.0
        try:
            return float(u.get("n") or 0) / (1 + max(0.0, now_ms - float(u.get("t") or 0)) / 86400000 / 7)
        except (TypeError, ValueError):
            return 0.0
    return sorted(entries, key=lambda a: -score(a))


def match_app(name: str, entries: list[dict]) -> tuple[list[dict], str]:
    """(choices, how) for a spoken app name: one app on an exact name (or id), else on a close
    name with a clear margin; several when two fit as well; none when nothing fits."""
    n = fold(name)
    sq = re.sub(r"[^a-z0-9]", "", n)
    if not sq:
        return [], ""
    scored = []
    for a in entries:
        best = 0.0
        names = [a["name"], a["id"].removesuffix(".desktop").split(".")[-1]]
        for nm in names:
            s = re.sub(r"[^a-z0-9]", "", fold(nm))
            if not s:
                continue
            if s == sq:
                best = max(best, 1.0)
            else:
                best = max(best, grammar._similar(n, fold(nm)) * 0.95)
        if a["generic"] and re.sub(r"[^a-z0-9]", "", fold(a["generic"])) == sq:
            best = max(best, 0.8)
        if any(re.sub(r"[^a-z0-9]", "", fold(k)) == sq for k in a["keywords"]):
            best = max(best, 0.78)
        if best >= 0.78:
            scored.append((best, a))
    if not scored:
        return [], ""
    scored.sort(key=lambda x: -x[0])
    top = scored[0][0]
    if top >= 0.88:
        close = [a for s, a in scored if s >= top - 0.03]
    else:
        close = [a for s, a in scored if s >= top - 0.1]
    if len(close) == 1 and top >= 0.85:
        return close, "app"
    if top < 0.85 and len(close) == 1:
        return close, "ask"
    return close[:4], "ask"


def launch(entry: dict, ad=None) -> bool:
    did = str(entry.get("id") or "")
    if not DESKTOP_ID.match(did):
        return False
    fn = getattr(ad, "launch", None)
    if fn:
        return bool(fn(entry))
    if not _real(ad):
        return False
    try:
        argv = [a for a in shlex.split(str(entry.get("exec") or "")) if not re.fullmatch(r"%[a-zA-Z%]", a)]
    except ValueError:
        return False
    if not argv or not shutil.which(argv[0]):
        return False
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except OSError:
        return False
    return True


# ── binds by description ─────────────────────────────────────────────────────────


def variants(text: str) -> list[tuple[str, float]]:
    """The ways a bind's description can be said, each with how exact it is."""
    full = fold(text)
    out = [(full, 1.0)]
    bare = fold(re.sub(r"\([^)]*\)", " ", text))
    if bare and bare != full:
        out.append((bare, 0.97))
    if ":" in text:
        head, tail = text.split(":", 1)
        for part in (head, re.sub(r"\([^)]*\)", " ", tail)):
            v = fold(part)
            if v and len(v.split()) >= 1 and v not in [o for o, _ in out]:
                out.append((v, 0.96))
    if "/" in text:
        v = fold(text.replace("/", " or "))
        out.append((v, 0.97))
    return [(v, s) for v, s in out if v]


SIDES = re.compile(r"\b(?:left|right|up|down|next|previous|in|out|on|off|[0-9]+|one|two|three|four|five|six|seven|"
                   r"eight|nine|ten)\b")


LEADING_SMALL = {"a", "an", "and", "do", "go", "in", "is", "it", "of", "on", "the", "to"}


def bind_phrases(entries: list[dict], short: bool = False) -> list[str]:
    """Every way the binds can be said. short: one phrase a bind, four words at most, and none
    that differs from another only by a side or a number ("focus left" / "focus right"): as
    the recogniser's bias such pairs pull one into the other; nor one that starts with a small word
    ("do not disturb" was heard as "do do not disturb")."""
    out = []
    for e in entries:
        vs = variants(str(e.get("text") or ""))
        if short:
            vs = sorted(vs, key=lambda x: len(x[0]))[:1]
            vs = [x for x in vs if len(x[0].split()) <= 4]
        for v, _ in vs:
            if v not in out:
                out.append(v)
    if short:
        shape = lambda v: SIDES.sub("_", v)
        seen: dict[str, int] = {}
        for v in out:
            seen[shape(v)] = seen.get(shape(v), 0) + 1
        out = [v for v in out if seen[shape(v)] == 1 and v.split()[0] not in LEADING_SMALL]
    return out


def _singular(text: str) -> str:
    """Plural s dropped from every word ("next wallpapers" -> "next wallpaper"): a recogniser
    adds and drops it."""
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in text.split())


def match_bind(said: str, entries: list[dict], loose: bool) -> tuple[list[dict], float]:
    """Binds whose description fits what was said: exact (or one of its short forms) for the
    description alone; close enough, with a margin, after "run"."""
    t = fold(said)
    squashed = t.replace(" ", "")
    single = _singular(t)
    by_text: dict[str, tuple[float, dict]] = {}
    for e in entries:
        text = str(e.get("text") or "")
        best = 0.0
        for v, exact in variants(text):
            if v == t or v.replace(" ", "") == squashed:
                best = max(best, exact)
            elif _singular(v) == single:
                best = max(best, exact - 0.005)
            elif loose:
                best = max(best, grammar._similar(t, v) * 0.9)
        if best and (text not in by_text or best > by_text[text][0]):
            by_text[text] = (best, e)
    ranked = sorted(by_text.values(), key=lambda x: -x[0])
    if not ranked:
        return [], 0.0
    top = ranked[0][0]
    if not loose and top < 0.97 and set(t.split()) <= lexicon():
        return [], top
    floor = 0.96 if not loose else 0.78
    if top < floor:
        return [], top
    close = [e for s, e in ranked if s >= top - (0.0 if top >= 0.96 else 0.05)]
    return close[:4], top


# ── the router ───────────────────────────────────────────────────────────────────


INTERNAL = ("edp", "lvds", "dsi")


def screen_label(m: dict) -> str:
    """What the island calls a screen: "Laptop", else its maker's first word ("Acer"), else its name."""
    if str(m.get("name") or "").lower().startswith(INTERNAL):
        return "Laptop"
    make = str(m.get("make") or "").split(" ")[0]
    return make if re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,30}", make) else str(m.get("name") or "")


def screen_for(to, screens: list[dict], origin: int | None = None) -> dict | None:
    """The screen a spoken target means. Screens are numbered left to right (then top to bottom),
    the order the island shows them in; "left" and "right" are the leftmost and rightmost."""
    if not screens:
        return None
    screens = sorted(screens, key=lambda m: (m.get("x", 0), m.get("y", 0), m["name"]))
    if isinstance(to, int):
        return screens[to - 1] if 1 <= to <= len(screens) else None
    if to in ("next", "other", "previous"):
        if origin is None:
            here = next((i for i, m in enumerate(screens) if m.get("focused")), 0)
        else:
            here = next((i for i, m in enumerate(screens) if m.get("id") == origin), None)
        if here is None or len(screens) < 2:
            return None
        step = -1 if to == "previous" else 1
        return screens[(here + step) % len(screens)]
    if to in ("left", "right"):
        return (screens[0] if to == "left" else screens[-1]) if len(screens) > 1 else None
    if to == "big":
        sized = sorted(screens, key=lambda m: m.get("area", 0), reverse=True)
        if all(m.get("area") for m in sized) and (len(sized) == 1 or sized[0]["area"] > sized[1]["area"]):
            return sized[0]
        return None
    if to == "laptop":
        return next((m for m in screens if m["name"].lower().startswith(INTERNAL)), None)
    if to in ("main", "external"):
        return next((m for m in screens if not m["name"].lower().startswith(INTERNAL)), None)
    if isinstance(to, str) and to.startswith("named:"):
        word = to[len("named:"):]
        hits = [m for m in screens if word in re.split(r"[^a-z0-9]+", " ".join(
            str(m.get(k) or "") for k in ("make", "model", "description", "name")).lower())
            or grammar._close(word, screen_label(m).lower()) >= 0.85]
        return hits[0] if len(hits) == 1 else None
    return None


def screen_say(to, s: dict) -> str:
    """"Screen 2 · Acer", "Laptop screen", "Acer screen"."""
    label = screen_label(s)
    if isinstance(to, int):
        return f"Screen {to} · {label}"
    return f"{label} screen" if label != s["name"] else f"Screen {s['name']}"


def _state(ad, addr: str) -> dict:
    return next((w for w in ad.windows() if w.get("address") == addr), {})


def bind_plan(key, say: str, verb: str, cls: str, addr: str = "", times: int = 1) -> dict | None:
    spec = BINDS.get(key)
    if not spec:
        return None
    group, text = spec
    return {"do": "bind", "group": group, "text": text, "say": say, "verb": verb, "class": cls,
            "needs": addr if group.split("|")[0] in WINDOW_GROUPS or verb in ("move_workspace", "window", "swap") else "",
            "times": times}


def op_plan(op: str, say: str, verb: str, cls: str, **args) -> dict:
    return {"do": "op", "op": op, "say": say, "verb": verb, "class": cls, **args}


def cmd_plan(argv: list[str], say: str, verb: str, cls: str) -> dict:
    return {"do": "cmd", "argv": argv, "say": say, "verb": verb, "class": cls}


def act(plan: dict, rt: Path, ad, take: str = "", do=None) -> dict | None:
    """Run a plan this module made; None for anyone else's."""
    kind = plan.get("do")
    if kind == "cider_item":
        client = cider_client(ad)
        def receipt(result, say):
            return (do or _do()).emit(result, take, str(plan.get("class") or ""), rt=rt, verb="cider", say=say)
        return shuush_cider.play(plan, client, receipt) if client else receipt("not", "Cider isn’t available")
    if kind not in KINDS:
        return None
    do = do or _do()
    do.stage("action_start")
    cls = str(plan.get("class") or "")
    say = str(plan.get("say") or "")
    verb = str(plan.get("verb") or kind or "")
    if kind == "bind":
        k = kuwai(ad)
        entry = k.find(str(plan.get("text") or ""), str(plan.get("group") or ""))
        if not entry:
            return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · no such shortcut")
        need = str(plan.get("needs") or "")
        if need:
            if ad.exists(need) is False:
                return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · window closed")
            front = ad.focused()
            if front is None:
                return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · can’t tell what’s in front")
            if do.panel_has_keys():
                return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · a panel has the keyboard")
            if front != need:
                if not plan.get("anyway"):
                    app = do.friendly(cls) or "that window"
                    return do.ask(rt, take, cls, f"Do it in {app}?", [dict(plan, anyway=True)], verb=verb, voice=True,
                                  what=f"{app} isn’t in front any more · {say}")
                if not ad.focus(need):
                    return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · couldn’t go back to it")
        for _ in range(max(1, min(10, int(plan.get("times") or 1)))):
            if not k.run(entry):
                return do.emit("failed", take, cls, "the bind did not run", rt=rt, verb=verb, say="Couldn’t do that")
        return do.emit("did", take, cls, via="kuwai", rt=rt, verb=verb, say=say)
    if kind == "ipc":
        args = [str(a) for a in plan.get("args") or []]
        if not kuwai(ad).ipc(str(plan.get("target") or ""), str(plan.get("fn") or ""), *args):
            return do.emit("failed", take, cls, "the shell did not answer", rt=rt, verb=verb, say="Couldn’t do that")
        return do.emit("did", take, cls, via="kuwai", rt=rt, verb=verb, say=say)
    if kind == "launch":
        entry = next((a for a in _apps(ad) if a["id"] == plan.get("id")), None)
        if not entry or not launch(entry, ad):
            return do.emit("failed", take, cls, "the app did not start", rt=rt, verb=verb, say="Couldn’t open that")
        return do.emit("did", take, cls, rt=rt, verb=verb, say=say)
    if kind == "cmd":
        argv = [str(a) for a in plan.get("argv") or []]
        if not argv or argv[0] not in ("playerctl", "wpctl", "brightnessctl", "loginctl"):
            return do.emit("not", take, cls, rt=rt, verb=verb, say="Not here")
        for _ in range(max(1, min(10, int(plan.get("times") or 1)))):
            if not _exec(ad, argv):
                return do.emit("failed", take, cls, "the command failed", rt=rt, verb=verb, say="Couldn’t do that")
        return do.emit("did", take, cls, rt=rt, verb=verb, say=say)
    if kind == "op":
        addr = str(plan.get("address") or "")
        if addr and ad.exists(addr) is False:
            return do.emit("not", take, cls, rt=rt, verb=verb, say="Not done · window closed")
        fn = getattr(ad, "op", None)
        if not fn or not fn(str(plan.get("op") or ""), plan):
            return do.emit("failed", take, cls, f"{plan.get('op')} failed", rt=rt, verb=verb, say="Couldn’t do that")
        return do.emit("did", take, cls, rt=rt, verb=verb, say=say)
    if kind == "teach":
        heard, means = str(plan.get("heard") or ""), str(plan.get("means") or "")
        teach(heard, means)
        r = do.route(means, plan.get("window") or {}, rt, ad, take=take)
        return r
    return None


def teach(heard: str, means: str, path: Path | None = None) -> bool:
    """heard -> means, kept as the owner's alias (command-aliases.tsv)."""
    h, m = grammar.normalise(heard), grammar.normalise(means)
    if not h or not m or h == m or "\t" in heard + means or "\n" in heard + means:
        return False
    path = path or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "shuush" / "command-aliases.tsv"
    have = grammar.aliases(path)
    if have.get(h) == m:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write("# heard\tmeans (the Do key's aliases; a line per phrase)\n")
        f.write(f"{h}\t{m}\n")
    return True


def _launch_or_bind(name: str, cls: str, verb: str, ad, new: bool = False) -> list[dict]:
    """Plans that open an app by name: kuwai's own bind for it, else its desktop entry."""
    k = kuwai(ad)
    n = fold(name)
    if not new and getattr(k, "has_app_launcher", lambda: False)():
        choices, how = match_app(name, _apps(ad))
        if choices:
            return [{"do": "ipc", "target": "apps", "fn": "open", "args": [a["id"].removesuffix(".desktop")],
                     "say": "Open " + a["name"], "verb": verb, "class": cls, "ask": how == "ask"} for a in choices]
    if k.available():
        hit = [e for e in k.palette() if str(e.get("group") or "").split("|")[0] in ("Apps", "Launch")
               and fold(str(e.get("text") or "")) == n]
        if hit and not new:
            e = hit[0]
            return [{"do": "bind", "group": e.get("group"), "text": e.get("text"), "say": f"Open {e.get('text')}",
                     "verb": verb, "class": cls, "needs": ""}]
    choices, how = match_app(name, _apps(ad))
    return [{"do": "launch", "id": a["id"], "say": ("New " if new else "Open ") + a["name"], "verb": verb,
             "class": cls, "ask": how == "ask"} for a in choices]


def lexicon() -> set[str]:
    return grammar.lexicon() | set(words.WORDS) | {w for ps in words.PHRASES.values() for p in ps for w in p.split()}


def parse_said(text: str, alias: dict | None = None) -> dict | None:
    """The desktop parse of what was heard (the core's normalising, aliases and known slips
    first), or None: also None when the core parses it whole, which the core then does."""
    t = grammar.normalise(text)
    if not t:
        return None
    alias = grammar.aliases() if alias is None else alias
    t = alias.get(t, t)
    core = grammar._parse(t)
    if core["verb"] != "miss" and core["verb"] not in grammar.SLOTS:
        return None
    slipped = grammar._unslip(t)
    slot = None
    for cand in dict.fromkeys((t, slipped, alias.get(slipped, slipped))):
        r = words.parse(cand)
        if r and r["verb"] not in grammar.SLOTS:
            return r
        slot = slot or r
    if slot:
        return slot
    if core["verb"] != "miss" or grammar._parse(slipped)["verb"] != "miss":
        return None
    for cand in grammar.repairs(slipped, lexicon()):
        r = words.parse(cand)
        if r:
            return dict(r, heard_as=cand)
        if grammar._parse(cand)["verb"] not in ("miss", "pick"):
            return None
    return None


def route(text: str, ctx: dict) -> dict | None:
    """The router's call: a receipt when the words are a desktop command (or a key bind said
    by its description), None when they are not."""
    do = ctx.get("do") or _do()
    rt, ad, win, take = ctx["rt"], ctx["ad"], ctx["win"] or {}, ctx["take"]
    heard, private = ctx["heard"], ctx["private"]
    t = grammar.normalise(text)
    if not t:
        return None
    alias = grammar.aliases()
    p = parse_said(text, alias)
    if p is None:
        said = alias.get(t, t)
        if grammar._parse(said)["verb"] != "miss" or grammar._parse(grammar._unslip(said))["verb"] != "miss":
            return None
        return run_bind(said, win, rt, ad, take, heard, private, loose=False)
    if p.get("heard_as"):
        hit = run_bind(t, win, rt, ad, take, heard, private, loose=False)
        if hit:
            return hit
    return run_verb(p, win, rt, ad, take, heard, private)


def phrases(ad=None) -> list[str]:
    """Whole commands a near miss can be offered as: the desktop's phrases and the binds'."""
    return list(words.PHRASES["desktop"]) + bind_phrases(kuwai(ad).palette())


def groups() -> list[tuple[str, list[tuple[str, str]]]]:
    return list(words.GROUPS)


def terms(ctx: dict | None = None) -> list[str]:
    """The desktop's words for the recogniser, then (with ctx) the names that can be said now:
    the open windows' apps (most recently used first), then the installed apps and the key
    binds' phrases in turn."""
    out = ["Cider", "on Cider", "like this song", "what’s playing", "left screen", "right screen", "big screen", *words.TERMS]
    if not ctx:
        return out
    out.extend(f"{label} screen" for label in ctx.get("screens") or [] if label != "Laptop")
    for w in sorted(ctx.get("windows") or [], key=lambda w: w.get("rank", 99)):
        cls = str(w.get("class") or "")
        # A class is a word only when it can be said ("kitty", not "com.t3tools.T3Code").
        out.extend([w.get("app") or "", cls if re.fullmatch(r"[A-Za-z][A-Za-z ]{2,30}", cls) else ""])
    out.extend(ctx.get("titles", [])[:8])
    apps_, binds = list(ctx.get("apps") or []), list(ctx.get("binds") or [])
    while apps_ or binds:
        if apps_:
            out.append(apps_.pop(0))
        if binds:
            out.append(binds.pop(0))
    return [x for x in out if x]


def cider_client(ad):
    if hasattr(ad, "cider"):
        return ad.cider
    return shuush_cider.Cider() if _real(ad) else None


def run_verb(p: dict, win: dict, rt: Path, ad, take: str, heard: str, private: bool) -> dict | None:
    """One desktop verb, done or asked; None when the verb is not the desktop's."""
    do = _do()
    v = p.get("verb")
    cls = str(win.get("class") or "")
    addr = str(win.get("address") or "")
    k = kuwai(ad)
    has_k = k.available()

    def run(plan):
        return act(plan, rt, ad, take)

    def need_window():
        if not addr or not ad.valid(addr):
            return do.emit("not", take, cls, rt=rt, verb=v, say="Not done · no window had focus")
        if ad.exists(addr) is False:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Not done · window closed")
        return None

    origin = win.get("monitor_id")
    if v == "workspace_monitor":
        screen = screen_for(p["to"], _screens(ad), origin)
        if not screen:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Which screen?")
        return run(op_plan(v, f"Workspace {p['n']} · {screen_label(screen)}", v, cls, name=screen["name"], n=p["n"]))
    if v == "monitor":
        to = p["to"]
        if origin is None and has_k and (v, to) in BINDS:
            word = {"next": "Next screen", "previous": "Previous screen"}[to]
            return run(bind_plan((v, to), word, v, cls))
        s = screen_for(to, _screens(ad), origin)
        if not s:
            return do.emit("not", take, cls, rt=rt, verb=v, say="No screen there")
        return run(op_plan("focus_monitor", screen_say(to, s), v, cls, name=s["name"]))
    if v == "move_monitor":
        miss_ = need_window()
        if miss_:
            return miss_
        to = p["to"]
        if origin is None and has_k and (v, to) in BINDS:
            return run(bind_plan((v, to), f"Moved to the {to} screen", v, cls, addr))
        s = screen_for(to, _screens(ad), origin)
        if not s:
            return do.emit("not", take, cls, rt=rt, verb=v, say="No screen there")
        if s.get("focused") and ad.focused() == addr:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Already on that screen")
        return run(op_plan("move_monitor", f"Moved to {screen_label(s)}", v, cls, address=addr, name=s["name"]))
    if v == "move_workspace":
        miss_ = need_window()
        if miss_:
            return miss_
        n, stay = int(p["n"]), bool(p.get("stay"))
        s = screen_for(p["to"], _screens(ad), origin) if p.get("to") is not None else None
        if p.get("to") is not None and not s:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Which screen?")
        say = f"Sent to workspace {n}" if stay else f"Moved to workspace {n}"
        if s:
            return run(op_plan("move_workspace_monitor", f"{say} · {screen_label(s)}", v, cls, address=addr,
                               name=s["name"], n=n, follow=not stay))
        if has_k:
            return run(bind_plan((v, n, stay), say, v, cls, addr))
        return run(op_plan("move_workspace", say, v, cls, address=addr, n=n, follow=not stay))
    if v in ("workspace_step", "workspace_empty", "workspace_back"):
        key = (v, p.get("step"))
        if v != "workspace_step":
            key = (v, None)
        say = {"workspace_empty": "Empty workspace", "workspace_back": "Last workspace"}.get(
            v, "Next workspace" if p.get("step") == 1 else "Previous workspace")
        if has_k:
            return run(bind_plan(key, say, v, cls))
        return run(op_plan(v, say, v, cls, step=p.get("step") or 0))
    if v == "back":
        prev = sorted([w for w in ad.windows() if w.get("address") != addr], key=lambda w: w.get("rank", 99))
        if not prev:
            return do.emit("not", take, cls, rt=rt, verb=v, say="No window before this one")
        w = prev[0]
        return do.act({"do": "focus", "address": w["address"], "class": w["class"], "verb": "back",
                       "say": "Back to " + do.label(w)}, rt, ad, take)
    if v == "window":
        miss_ = need_window()
        if miss_:
            return miss_
        op = p["op"]
        st = _state(ad, addr)
        if op in ("float", "tile") and "floating" in st and bool(st["floating"]) == (op == "float"):
            return do.emit("not", take, cls, rt=rt, verb=v, say="Already floating" if op == "float" else "Already tiled")
        if op in ("pin", "unpin") and "pinned" in st and bool(st["pinned"]) == (op == "pin"):
            return do.emit("not", take, cls, rt=rt, verb=v, say="Already pinned" if op == "pin" else "Not pinned")
        if op in ("pin", "centre", "bigger", "smaller", "wider", "narrower", "taller", "shorter") and st.get("fullscreen"):
            return do.emit("not", take, cls, rt=rt, verb=v, say="Not while it fills the screen")
        if op == "centre":
            if st.get("floating") or not has_k:
                return run(op_plan("centre", SAY[op], v, cls, address=addr))
            plan = {"do": "bind", "group": "Columns", "text": "Centre column", "say": SAY[op], "verb": v,
                    "class": cls, "needs": addr}
            return run(plan)
        if has_k and (v, op) in BINDS:
            return run(bind_plan((v, op), SAY[op], v, cls, addr))
        return run(op_plan(op, SAY[op], v, cls, address=addr))
    if v in ("focus_dir", "swap"):
        d = p["dir"]
        say = f"Focus {d}" if v == "focus_dir" else f"Moved {d}"
        if v == "swap":
            miss_ = need_window()
            if miss_:
                return miss_
        if has_k:
            return run(bind_plan((v, d), say, v, cls, addr if v == "swap" else ""))
        return run(op_plan(v, say, v, cls, address=addr, dir=d))
    if v == "scratchpad":
        if has_k:
            return run(bind_plan((v, None), "Scratchpad", v, cls))
        return run(op_plan("scratchpad_show", "Scratchpad", v, cls))
    if v == "panel":
        name = p["name"]
        if not has_k:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Needs kuwai")
        if name == "close":
            return run({"do": "ipc", "target": "island", "fn": "close", "args": [], "say": "Closed", "verb": v,
                        "class": cls})
        if ("panel", name) in BINDS:
            return run(bind_plan(("panel", name), PANEL_SAY.get(name, name.title()), v, cls))
        return run({"do": "ipc", "target": "island", "fn": "open", "args": [name], "say": PANEL_SAY.get(name, name.title()),
                    "verb": v, "class": cls})
    if v == "settings":
        if not has_k:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Needs kuwai")
        page = str(p.get("page") or "")
        return run({"do": "ipc", "target": "island", "fn": "settings", "args": [page], "verb": v, "class": cls,
                    "say": "Settings" + (f" · {page.title()}" if page else "")})
    if v == "search":
        if not has_k:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Needs kuwai")
        return run({"do": "ipc", "target": "island", "fn": "launch", "args": [p["text"]], "say": "Search",
                    "verb": v, "class": cls})
    if v == "screenshot":
        if not has_k:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Needs kuwai")
        return run(bind_plan((v, p["what"]), "Screenshot", v, cls, addr if p["what"] == "window" else ""))
    if v == "lock":
        if has_k:
            return run({"do": "ipc", "target": "lock", "fn": "lock", "args": [], "say": "Locked", "verb": v, "class": cls})
        return run(cmd_plan(["loginctl", "lock-session"], "Locked", v, cls))
    if v in ("cider", "media"):
        client = cider_client(ad)
        if client and (v == "cider" or hasattr(ad, "cider") or client.config.is_file()):
            do.stage("action_start")
            return shuush_cider.run(p, {"do": do, "rt": rt, "take": take, "ad": ad, "win": win}, client)
        if v == "cider":
            return do.emit("not", take, cls, rt=rt, verb=v, say="Cider isn’t available")
    if v == "media":
        op = p["op"]
        say = {"play_pause": "Play / pause", "play": "Playing", "pause": "Paused", "next": "Next track",
               "previous": "Previous track"}[op]
        if op in ("play", "pause"):
            code, out = _probe(ad, ["playerctl", "status"])
            playing = out.strip().lower() == "playing"
            if code == 0 and playing == (op == "play"):
                return do.emit("not", take, cls, rt=rt, verb=v, say="Already playing" if op == "play" else "Already paused")
            if not has_k or code != 0:
                return run(cmd_plan(["playerctl", op], say, v, cls))
            return run(bind_plan(("media", "play_pause"), say, v, cls))
        if has_k:
            return run(bind_plan((v, op), say, v, cls))
        return run(cmd_plan(["playerctl", "play-pause" if op == "play_pause" else op], say, v, cls))
    if v in ("volume", "mic", "brightness"):
        op, n = p["op"], int(p.get("times") or 1)
        say = {("volume", "up"): "Volume up", ("volume", "down"): "Volume down", ("volume", "mute"): "Muted",
               ("volume", "unmute"): "Unmuted", ("mic", "mute"): "Microphone off",
               ("brightness", "up"): "Brighter", ("brightness", "down"): "Dimmer"}[(v, op)]
        if v == "volume" and op in ("mute", "unmute"):
            code, out = _probe(ad, ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
            if code == 0 and ("MUTED" in out) == (op == "mute"):
                return do.emit("not", take, cls, rt=rt, verb=v, say="Already muted" if op == "mute" else "Not muted")
        if has_k:
            plan = bind_plan((v, op), say, v, cls, times=n)
            plan["times"] = n
            return run(plan)
        argv = {("volume", "up"): ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"],
                ("volume", "down"): ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"],
                ("volume", "mute"): ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"],
                ("volume", "unmute"): ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
                ("mic", "mute"): ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1"],
                ("brightness", "up"): ["brightnessctl", "set", "5%+"],
                ("brightness", "down"): ["brightnessctl", "set", "5%-"]}[(v, op)]
        plan = cmd_plan(argv, say, v, cls)
        plan["times"] = n
        return run(plan)
    if v == "dnd":
        if not has_k:
            return do.emit("not", take, cls, rt=rt, verb=v, say="Needs kuwai")
        on = bool(p.get("on"))
        return run({"do": "ipc", "target": "notifs", "fn": "setDnd", "args": ["true" if on else "false"],
                    "say": "Do Not Disturb on" if on else "Do Not Disturb off", "verb": v, "class": cls})
    if v == "open":
        return open_named(p["name"], win, rt, ad, take, heard, private, v)
    if v == "new":
        name = p["name"]
        if name == "terminal" and has_k:
            return run(bind_plan(("new", "terminal"), "New terminal", v, cls))
        if name == "terminal":
            terms_ = [a for a in _apps(ad) if "TerminalEmulator" in a.get("categories", "")]
            plans = [{"do": "launch", "id": a["id"], "say": "New terminal", "verb": v, "class": cls} for a in terms_[:1]]
        else:
            plans = _launch_or_bind(name, cls, v, ad, new=True)
        if not plans:
            return do.emit("not", take, cls, rt=rt, verb=v, heard=heard,
                           say=("No app called " + name)[:48] if not private else "No app by that name")
        if len(plans) > 1 or plans[0].get("ask"):
            return do.ask(rt, take, cls, "Which one?", plans, heard, [pl["say"] for pl in plans], verb=v)
        return run(plans[0])
    if v == "close_app":
        name = p["name"]
        choices, how = do.match_window(name, ad.windows())
        if not choices or how == "title":
            return do.emit("not", take, cls, rt=rt, verb=v, heard=heard,
                           say=(name.title() + " isn’t open")[:48] if not private else "Not open")
        w = choices[0]
        app = do.friendly(w["class"])
        if len(choices) > 1:
            plans = [{"do": "close", "address": c["address"], "class": c["class"], "verb": "close",
                      "say": f"Closed {do.friendly(c['class'])}"} for c in choices]
            return do.ask(rt, take, cls, "Close which one?", plans, heard, [do.label(c) for c in choices], verb="close",
                          voice=True)
        return do.ask(rt, take, cls, f"Close {do.label(w)}?",
                      [{"do": "close", "address": w["address"], "class": w["class"], "verb": "close",
                        "say": f"Closed {app}"}], heard, verb="close", voice=True)
    if v == "run":
        r = run_bind(p["name"], win, rt, ad, take, heard, private, loose=True)
        if r:
            return r
        return open_named(p["name"], win, rt, ad, take, heard, private, "run")
    return None


def open_named(name: str, win: dict, rt: Path, ad, take: str, heard: str, private: bool, verb: str) -> dict:
    """Go to the app's window when one is open, else start the app (kuwai's bind for it, or
    its desktop entry). Nothing fits: nothing happens."""
    do = _do()
    cls = str(win.get("class") or "")
    choices, how = do.match_window(name, ad.windows())
    if choices and how in ("app", "title"):
        w = choices[0]
        return do.act({"do": "focus", "address": w["address"], "class": w["class"], "verb": verb,
                       "say": "Go to " + (do.friendly(w["class"]) if how == "app" else do.label(w))}, rt, ad, take)
    if choices and how == "ask":
        plans = [{"do": "focus", "address": w["address"], "class": w["class"], "verb": verb,
                  "say": "Go to " + do.label(w)} for w in choices]
        return do.ask(rt, take, cls, "Which one?", plans, heard, [do.label(w) for w in choices], verb=verb)
    plans = _launch_or_bind(name, cls, verb, ad)
    if not plans:
        running = [do.friendly(w["class"]) for w in sorted(ad.windows(), key=lambda w: w.get("rank", 99))]
        candidates = running + app_names(by_use(_apps(ad), launch_counts(ad), time.time() * 1000))
        n = fold(name)
        sq = re.sub(r"[^a-z0-9]", "", n)

        def alike(candidate):
            c = fold(candidate)
            head = c.split()
            if not head:
                return 0.0
            if len(sq) <= 2:
                return 1.0 if head[0].startswith(sq) else 0.0
            spelled = difflib.SequenceMatcher(None, sq, re.sub(r"[^a-z0-9]", "", c)).ratio()
            # Sound keys of short words fold too much together ("kitty" and "go state" are both k-t).
            sounded = grammar._similar(n, head[0]) if min(len(sq), len(head[0])) >= 4 else 0.0
            return max(spelled, sounded)

        # Closest sound first; among equals (one letter fits many), the windows open now, most recent first.
        scored = {}
        for a in candidates:
            if a and a not in scored:
                scored[a] = alike(a)
        names = sorted((a for a, score in scored.items() if score >= 0.7), key=lambda a: -scored[a])
        names = names[:5]
        if not private:
            do.keep_miss(heard, cls, "open " + names[0] if names else "")
            if names:
                options = ["open " + a for a in names]
                plans = [{"do": "teach", "heard": grammar.normalise(heard), "means": o, "window": win,
                          "class": cls, "verb": "teach"} for o in options]
                return do.ask(rt, take, cls, f"Did you mean “{options[0]}”?" if len(names) == 1 else "Which app?",
                              plans, heard, options, verb="teach", voice=len(names) > 1)
        noun = "window" if verb == "focus" else "app"
        return do.emit("not", take, cls, rt=rt, verb=verb, heard=heard,
                       say=(f"No {noun} called " + name)[:48] if not private else f"No {noun} by that name")
    if len(plans) > 1 or plans[0].get("ask"):
        return do.ask(rt, take, cls, "Open which?", plans, heard, [pl["say"].removeprefix("Open ") for pl in plans],
                      verb=verb)
    return act(plans[0], rt, ad, take)


def run_bind(said: str, win: dict, rt: Path, ad, take: str, heard: str, private: bool, loose: bool) -> dict | None:
    """A key bind by its description: done when one fits (asking first for what can't be taken
    back); a card when several fit; None when none does."""
    do = _do()
    k = kuwai(ad)
    if not k.available():
        return None
    cls = str(win.get("class") or "")
    addr = str(win.get("address") or "")
    hits, _ = match_bind(said, k.palette(), loose)
    if not hits:
        return None
    plans = []
    for e in hits:
        group = str(e.get("group") or "")
        plans.append({"do": "bind", "group": group, "text": str(e.get("text") or ""), "say": str(e.get("text") or ""),
                      "verb": "bind", "class": cls,
                      "needs": addr if group.split("|")[0] in ("Windows", "Columns") and addr else ""})
    destroys = any(DESTRUCTIVE.search(fold(pl["text"])) for pl in plans)
    if len(plans) > 1:
        return do.ask(rt, take, cls, "Which one?", plans, heard, [pl["say"] for pl in plans], verb="bind", voice=destroys)
    if destroys:
        return do.ask(rt, take, cls, plans[0]["text"] + "?", plans, heard, verb="bind", voice=True)
    return act(plans[0], rt, ad, take)


def vocabulary_context(ad) -> dict:
    """The names a command take can contain right now, for the recogniser's bias."""
    wins, titles = [], []
    for w in sorted(ad.windows(), key=lambda row: row.get("rank", 99)):
        cls = w.get("class", "")
        wins.append({"app": _do().friendly(cls), "class": cls, "rank": w.get("rank", 99)})
        if not _do().is_terminal(cls):
            titles.extend(re.findall(r"(?<![\w/@.])[A-Za-z]{3,24}(?![\w/@.])", w.get("title", ""))[:2])
    k = kuwai(ad)
    try:
        entries = _apps(ad)
    except OSError:
        entries = []
    entries = by_use(entries, launch_counts(ad), time.time() * 1000)
    try:
        monitors = _screens(ad)
        screens = [screen_label(m) for m in monitors] if len(monitors) > 1 else []
    except (OSError, KeyError, TypeError):
        screens = []
    return {"windows": wins, "titles": titles, "apps": app_names(entries), "binds": bind_phrases(k.palette(), short=True),
            "screens": screens}


def vocab_path() -> Path:
    return _do().runtime() / "do-vocabulary.json"


def write_vocabulary(ad, path: Path | None = None) -> bool:
    """The command profile's terms file (the fork reads it again at a take's start when it
    changed): the grammar's words beyond the inline ones, then what is open now. Written only
    when it differs, so an unchanged desktop costs the daemon one stat."""
    path = path or vocab_path()
    inline = set(grammar.CORE_TERMS)
    said = [t for t in _do().command_terms(vocabulary_context(ad)) if t not in inline]
    body = json.dumps(said[: grammar.MAX_TERMS - len(inline)], ensure_ascii=False)
    try:
        if path.read_text(encoding="utf-8") == body:
            return False
    except OSError:
        pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError:
        return False
    return True
