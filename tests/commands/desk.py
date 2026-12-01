"""A desktop that records what would be done: windows, screens, apps and kuwai's binds
(palette.json, the descriptions as kuwai's shortcuts sheet prints them). The bench
and the tests route through it; nothing reaches a real compositor, shell or player."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent.parent / "libexec"))

WINDOWS = [
    {"address": "0xa1", "class": "com.t3tools.t3code", "title": "T3 Code", "pid": 11, "workspace": "1", "x": 0, "y": 0},
    {"address": "0xb2", "class": "zen", "title": "GitHub — Zen Browser", "pid": 12, "workspace": "1", "x": 900, "y": 0},
    {"address": "0xc3", "class": "kitty", "title": "~/Projects", "pid": 13, "workspace": "2", "x": 0, "y": 0},
    {"address": "0xd5", "class": "obsidian", "title": "Notes - Obsidian", "pid": 15, "workspace": "3", "x": 0, "y": 0},
]
MONITORS = [{"name": "eDP-1", "x": 0, "y": 360, "focused": False, "workspace": 6,
             "make": "California Institute of Technology", "model": "0x1509"},
            {"name": "DP-3", "x": 1920, "y": 0, "focused": True, "workspace": 1, "make": "Acer Technologies",
             "model": "XV272U X1"}]
APPS = [
    {"id": "firefox.desktop", "name": "Firefox", "generic": "Web Browser", "keywords": ["internet", "web"]},
    {"id": "spotify.desktop", "name": "Spotify", "generic": "Music Player", "keywords": ["music"]},
    {"id": "obsidian.desktop", "name": "Obsidian", "generic": "", "keywords": ["notes"]},
    {"id": "discord.desktop", "name": "Discord", "generic": "", "keywords": ["chat"]},
    {"id": "org.telegram.desktop.desktop", "name": "Telegram", "generic": "", "keywords": ["chat"]},
    {"id": "org.gnome.Nautilus.desktop", "name": "Files", "generic": "File Manager", "keywords": ["folder"]},
    {"id": "org.gnome.Calculator.desktop", "name": "Calculator", "generic": "", "keywords": ["math"]},
    {"id": "kitty.desktop", "name": "kitty", "generic": "Terminal emulator", "keywords": ["terminal"],
     "categories": "System;TerminalEmulator;"},
    {"id": "zen.desktop", "name": "Zen Browser", "generic": "Web Browser", "keywords": []},
    {"id": "org.pulseaudio.pavucontrol.desktop", "name": "Volume Control", "generic": "", "keywords": ["sound"]},
    {"id": "code.desktop", "name": "Visual Studio Code", "generic": "Text Editor", "keywords": ["vscode"]},
    {"id": "steam.desktop", "name": "Steam", "generic": "", "keywords": ["games"]},
    {"id": "cursor.desktop", "name": "Cursor", "generic": "Text Editor", "keywords": ["vscode", "editor"]},
    {"id": "com.mitchellh.ghostty.desktop", "name": "Ghostty", "generic": "Terminal Emulator", "keywords": ["shell"],
     "categories": "System;TerminalEmulator;"},
    {"id": "cider.desktop", "name": "Cider", "generic": "Apple Music client", "keywords": ["music"]},
]


class Kuwai:
    def __init__(self, palette):
        self._p = palette
        self.done: list[str] = []

    def palette(self):
        return self._p

    def available(self):
        return bool(self._p)

    def find(self, text, group=""):
        hits = [e for e in self._p if e["text"] == text]
        hits.sort(key=lambda e: 0 if e["group"] == group else 1)
        return hits[0] if hits else None

    def run(self, entry):
        self.done.append(f"bind:{entry['text']}")
        return True

    def ipc(self, target, fn, *args):
        self.done.append("ipc:" + " ".join([target, fn, *args]).strip())
        return True


class Desk:
    """The adapter shuush_do routes through, recording instead of doing."""
    name = "desk"
    needs_focus = False

    def __init__(self, kuwai=True, focus="0xa1"):
        self.wins = [dict(w) for w in WINDOWS]
        self.focus_on = focus
        self.done: list[str] = []
        self.kuwai = Kuwai(json.loads((HERE / "palette.json").read_text()) if kuwai else [])

    def valid(self, a):
        return str(a).startswith("0x")

    def exists(self, a):
        return any(w["address"] == a for w in self.wins)

    def focused(self):
        return self.focus_on

    def active(self):
        return next((dict(w) for w in self.wins if w["address"] == self.focus_on), {})

    def windows(self):
        return [dict(w, rank=0 if w["address"] == self.focus_on else 1 + i) for i, w in enumerate(self.wins)]

    def monitors(self):
        return [dict(m) for m in MONITORS]

    def apps(self):
        return [dict({"exec": "", "terminal": False, "hidden": False, "categories": ""}, **a) for a in APPS]

    def probe(self, argv):
        return 1, ""

    def run_cmd(self, argv):
        self.done.append("cmd:" + " ".join(argv))
        return True

    def launch(self, entry):
        self.done.append("launch:" + entry["id"])
        return True

    def send_keys(self, a, mods, key, times=1):
        self.done.append(f"keys:{'+'.join(mods + [key])}" + (f"x{times}" if times > 1 else ""))
        return True, "desk"

    def send_enter(self, a):
        return self.send_keys(a, [], "Return")

    def focus(self, a):
        self.focus_on = a
        self.done.append(f"focus:{a}")
        return True

    def workspace(self, n):
        self.done.append(f"workspace:{n}")
        return True

    def close(self, a):
        self.done.append(f"close:{a}")
        return True

    def op(self, op, plan):
        extra = plan.get("name") or plan.get("n") or plan.get("dir") or plan.get("step") or ""
        if plan.get("name") and plan.get("n"):
            extra = f"{plan['name']}:{plan['n']}"
        self.done.append(f"op:{op}" + (f":{extra}" if extra != "" else ""))
        return True


def outcome(heard: str, kuwai: bool = True) -> str:
    """What saying `heard` over T3 Code would do: "bind:…", "ipc:…", "launch:…", "focus:…",
    "keys:…", "ask:<verb>" for a card, or the result word when nothing is done."""
    import shuush_do as do
    with tempfile.TemporaryDirectory() as td:
        rt = Path(td) / "voxtype"
        rt.mkdir()
        import os
        old = {k: os.environ.get(k) for k in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")}
        os.environ.update({"XDG_STATE_HOME": td + "/state", "XDG_CONFIG_HOME": td + "/config", "XDG_RUNTIME_DIR": td})
        try:
            desk = Desk(kuwai=kuwai)
            win = desk.active()
            do.before_caret = lambda w: None
            do.next_agent = lambda *a, **k: desk.kuwai.ipc("agents", "go")
            r = do.route(heard, win, rt, desk)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        acts = desk.done + desk.kuwai.done
        if r.get("result") == "ask":
            return f"ask:{r.get('verb') or ''}"
        if r.get("result") == "did" and acts:
            return " ".join(acts)
        return r.get("result") or ""
