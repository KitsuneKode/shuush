#!/usr/bin/env python3
"""shuush do — the Do key (docs/VOICE-FIRST.md, phases 1 and 2).

    shuush do press      key down: the target window is captured now; held past
                         SHUUSH_DO_ARM_MS (180) a command take starts
    shuush do release    key up: under SHUUSH_TAP_MS (300) it is a tap; longer, the
                         command take ends and what was said is done
    shuush do tap        a tap, without the key
    shuush do say WORDS  route WORDS as if they were heard (tests, a stand-in for speech)
    shuush do answer ASK OPTION   yes to the card ASK with its option OPTION (a click on the
                         island: both ids come from the card it shows)
    shuush do leave ASK  no to the card ASK (Escape, or a click)

A tap sends: Enter in the window the last take went into, the window captured
at that take's key-down, only while it exists and has focus; in a running take
it finishes the take and sends once its receipt says it was typed. Once per
take, within SEND_FOR_S (60) of its receipt; in a kitty that listens for remote
control, only into the pane the take went into (by its window id). A tap while a card is up confirms the card
instead; a card for closing, quitting or interrupting is answered only by voice.

A command take that is never released (a lost key-up) stops after HEAR_S.

A hold is a command take. It runs under voxtype's file output (`record start
--file`), so it has no way to type and no live words in the field: the words
go to the take's own heard.txt, and the island shows them. Recognition is
biased toward the grammar by the `[profiles.do]` vocabulary (`shuush wire`).
At release the whole utterance is matched against the closed grammar in
shuush_command.py; a miss does nothing and says what was heard. The target is
the window that had focus at key-down: keys go to it by window (Hyprland's
send_shortcut), or, on sway and niri, only while it still has focus. Closing a
window, and Ctrl+C or Ctrl+D into a terminal that may run an agent, raise a
card first: say "yes" or "confirm" within six seconds of pressing Do (a card's
time is measured from the key-down of the take that answers it). Keys go only
into the window that had focus at key-down while it still has it; when focus
has moved, a card names the window and asks first. While a kuwai panel that
takes the keyboard is open (the launcher, …: $XDG_RUNTIME_DIR/kuwai/keys), no
key is pressed and a tap sends nothing.

A card has its own id, and each of its options one. Whatever answers a card names
the one it saw: a click the card the island shows, a tap or a spoken "yes" / "no"
/ a number the card that was up when Do went down. When the card up now is
another, nothing is done ("That question changed"); comparing and taking the
card happen under one lock.

Receipts: $XDG_RUNTIME_DIR/voxtype/do.json (one slot, the island reads it:
{at_ms, result, take_id, class, say, verb, heard?, near?, options?, until_ms?, ask_id?, choices?,
steps? (a kuwai act plan's: [{say, ok}], ok null until its check ran)})
and a row in $XDG_STATE_HOME/shuush/do.jsonl (time, result, verb, app class:
never words, never a title). Words that matched nothing go to do-misses.jsonl
(never from a private field), for aliases in command-aliases.tsv.

A dictation that ends with a spoken "send" (shuush_spoken_send.py) asks for the same Enter
when it is typed: `shuush do send-after TAKE --spoken`, by the take's cleanup; in a terminal
only into an agent's prompt ("prompt" otherwise).

Results: sent, waiting, gone, moved, prompt, unsent, none, failed (a tap); listening,
hearing, did, ask, miss, nothing, not, failed, cancelled, help (a command).

Adapters: Hyprland (`hyprctl`, arguments as an array, Lua dispatchers built from
checked values only); sway and niri (their IPC; `wtype` for keys, only while the
target has focus); kuwai's shell for "next agent"; `SHUUSH_DO_ADAPTER` picks one.
The desktop's commands (screens, workspaces, windows, apps, panels, media, any
key bind by its description) are shuush_do_desktop's; with SHUUSH_DO_ACT=1 the ones
shuush_act_words parses whole, chains and "come back here" included, run through
kuwai act instead (shuush_do_act).

    shuush do teach HEARD MEANS   HEARD now means MEANS (command-aliases.tsv)
    shuush do list [--json]       what can be said, by area
    shuush do vocab               write the command profile's terms file now
"""
from __future__ import annotations

import contextlib
import contextvars
import difflib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_agents  # noqa: E402
import shuush_command as grammar  # noqa: E402
import shuush_do_act as act_mod  # noqa: E402
import shuush_do_desktop as desktop  # noqa: E402
import shuush_do_edit as edit  # noqa: E402
import shuush_reliability as rel  # noqa: E402

# Grammar modules: asked before the core grammar, each claims only its own heads
# (route(text, ctx) -> a receipt or None; act(plan, rt, ad, take) -> a receipt or None).
MODULES = [shuush_agents, edit, act_mod, desktop]

TAP_MS = 300
ARM_MS = 180
WAIT_S = rel.SETTLE_TIMEOUT_S
SETTLE_MS = 150
HEAR_S = 20
SEND_FOR_S = 60
ASK_MS = 6000
SCRATCH_MAX_S = 15 * 60
SCRATCH_MAX_CHARS = 4000
MISSES_KEPT = 500
CHANGED = "That question changed"
HYPR_ADDR = re.compile(r"^0x[0-9a-fA-F]{1,16}$")
CON_ID = re.compile(r"^[0-9]{1,12}$")
KEYSYM = re.compile(r"^(?:[a-z0-9]|F[0-9]{1,2}|Return|Escape|Tab|space|BackSpace|Delete|Home|End|Prior|Next|Up|Down|Left|Right|slash|period|comma|minus)$")
MOD_OK = ("CTRL", "SHIFT", "ALT")
LIVE = ("recording", "streaming")
TERMINALS = ("kitty", "foot", "alacritty", "ghostty", "com.mitchellh.ghostty", "wezterm", "org.wezfurlong.wezterm",
             "konsole", "org.kde.konsole", "xterm", "st", "urxvt", "terminator", "tilix", "org.gnome.terminal",
             "org.gnome.ptyxis", "blackbox")
AGENTS = ("claude", "codex", "kiro", "opencode", "gemini", "aider", "amp", "cursor-agent", "goose", "crush", "qwen")
APPS = {
    "com.t3tools.t3code": ("T3 Code", ("t3 code", "t3", "t three", "t three code", "tea three", "t3code")),
    "t3code": ("T3 Code", ("t3 code", "t3", "t three", "t3code")),
    "zen": ("Zen", ("zen", "zen browser", "browser")),
    "zen-browser": ("Zen", ("zen", "zen browser", "browser")),
    "firefox": ("Firefox", ("firefox", "browser")),
    "chromium": ("Chromium", ("chromium", "chrome", "browser")),
    "google-chrome": ("Chrome", ("chrome", "google chrome", "browser")),
    "kitty": ("kitty", ("kitty", "terminal")),
    "foot": ("foot", ("foot", "terminal")),
    "com.mitchellh.ghostty": ("Ghostty", ("ghostty", "terminal")),
    "code": ("VS Code", ("vs code", "code", "vscode", "editor")),
    "code-oss": ("VS Code", ("vs code", "code", "vscode", "editor")),
    "cursor": ("Cursor", ("cursor",)),
    "obsidian": ("Obsidian", ("obsidian", "notes")),
    "slack": ("Slack", ("slack",)),
    "discord": ("Discord", ("discord",)),
    "vesktop": ("Discord", ("discord", "vesktop")),
    "zapzap": ("WhatsApp", ("whatsapp", "zapzap", "zap zap")),
    "spotify": ("Spotify", ("spotify", "music")),
    "org.gnome.nautilus": ("Files", ("files", "file manager", "nautilus")),
    "thunar": ("Files", ("files", "file manager", "thunar")),
}


def runtime() -> Path:
    return rel.runtime_dir()


def ledger() -> Path:
    return rel.state_dir() / "shuush" / "do.jsonl"


def misses_log() -> Path:
    return rel.state_dir() / "shuush" / "do-misses.jsonl"


def now_ms() -> int:
    return int(time.time() * 1000)


def _read(p: Path) -> str:
    return rel._read(p)


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, p)


def _jread(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_command_stages = contextvars.ContextVar("command_stages", default=None)


def stage(name):
    stages = _command_stages.get()
    if stages is not None:
        stages.setdefault(name, time.monotonic_ns())


def emit(result: str, take: str = "", cls: str = "", why: str = "", via: str = "", rt: Path | None = None,
         **extra) -> dict:
    rt = rt or runtime()
    act_row = extra.pop("act_row", None)
    doc = {"at_ms": now_ms(), "result": result, "take_id": take, "class": cls}
    if why:
        doc["why"] = why
    doc.update({k: v for k, v in extra.items() if v not in (None, "", [])})
    try:
        _write(rt / "do.json", json.dumps(doc))
    except OSError:
        pass
    if result not in ("waiting", "listening", "hearing"):
        row = {"ts": rel._iso(time.time()), "result": result, "app_class": cls}
        if extra.get("verb"):
            row["verb"] = extra["verb"]
        stages = _command_stages.get()
        if stages is not None:
            marks = dict(stages, receipt=time.monotonic_ns())
            row["timing_ms"] = {k: round((v - marks["release"]) / 1e6, 2) for k, v in marks.items()}
        if via:
            row["via"] = via
        if why:
            row["why"] = why
        if extra.get("ref"):
            row["ref"] = str(extra["ref"])[:200]
        if isinstance(act_row, dict):
            row["act"] = {k: v for k, v in act_row.items() if isinstance(v, (bool, int, str)) and k != "heard"}
        try:
            rel._append(ledger(), [row])
        except OSError:
            pass
    return doc


def _run(cmd: list[str], timeout: float = 2.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def _json(cmd: list[str]):
    code, out = _run(cmd)
    if code != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _keys_ok(mods: list[str], key: str) -> bool:
    return all(m in MOD_OK for m in mods) and bool(KEYSYM.match(key or ""))


# ── adapters ─────────────────────────────────────────────────────────────────────


class Hyprland:
    name = "hyprland"
    needs_focus = False

    def valid(self, addr: str) -> bool:
        return bool(HYPR_ADDR.match(addr or ""))

    def _clients(self):
        clients = _json(["hyprctl", "-j", "clients"])
        return clients if isinstance(clients, list) else None

    def exists(self, addr: str) -> bool | None:
        clients = self._clients()
        if clients is None:
            return None
        return any(isinstance(c, dict) and c.get("address") == addr for c in clients)

    def focused(self) -> str | None:
        w = _json(["hyprctl", "-j", "activewindow"])
        return str(w.get("address") or "") if isinstance(w, dict) else None

    def active(self) -> dict:
        w = _json(["hyprctl", "-j", "activewindow"])
        if not isinstance(w, dict) or not w.get("address"):
            return {}
        ws = w.get("workspace") or {}
        return {"address": w.get("address"), "class": w.get("class") or "", "title": w.get("title") or "",
                "pid": w.get("pid") or 0, "workspace": str(ws.get("id", "")) if isinstance(ws, dict) else "",
                "monitor_id": w.get("monitor")}

    def windows(self) -> list[dict]:
        out = []
        for c in self._clients() or []:
            if not isinstance(c, dict) or not c.get("mapped", True) or c.get("hidden"):
                continue
            ws = c.get("workspace") or {}
            at = c.get("at") or [0, 0]
            out.append({"address": str(c.get("address") or ""), "class": str(c.get("class") or ""),
                        "title": str(c.get("title") or ""), "pid": c.get("pid") or 0,
                        "workspace": str(ws.get("id", "")) if isinstance(ws, dict) else "",
                        "rank": int(c.get("focusHistoryID", 99) if c.get("focusHistoryID") is not None else 99),
                        "x": at[0] if len(at) > 0 else 0, "y": at[1] if len(at) > 1 else 0,
                        "floating": bool(c.get("floating")), "pinned": bool(c.get("pinned")),
                        "fullscreen": int(c.get("fullscreen") or 0)})
        return out

    def monitors(self) -> list[dict]:
        mons = _json(["hyprctl", "-j", "monitors"])
        out = []
        for m in mons if isinstance(mons, list) else []:
            if isinstance(m, dict) and desktop.SCREEN_NAME.match(str(m.get("name") or "")):
                ws = m.get("activeWorkspace") or {}
                out.append({"name": str(m["name"]), "id": m.get("id"), "x": int(m.get("x") or 0), "y": int(m.get("y") or 0),
                            "focused": bool(m.get("focused")),
                            "area": int(m.get("physicalWidth") or 0) * int(m.get("physicalHeight") or 0),
                            "workspace": int(ws.get("id") or 0) if isinstance(ws, dict) else 0,
                            "make": str(m.get("make") or "")[:80], "model": str(m.get("model") or "")[:80],
                            "description": str(m.get("description") or "")[:160]})
        out.sort(key=lambda m: (m["x"], m["y"], m["name"]))
        return out

    def op(self, op: str, plan: dict) -> bool:
        """The desktop's window and workspace operations, by window where Hyprland can."""
        addr = str(plan.get("address") or "")
        win = 'window = "address:%s"' % addr if self.valid(addr) else ""
        size = {"bigger": (60, 40), "smaller": (-60, -40), "wider": (60, 0), "narrower": (-60, 0),
                "taller": (0, 40), "shorter": (0, -40)}
        if op in ("fullscreen", "maximise") and win:
            return self._dispatch('hl.dsp.window.fullscreen({ mode = "%s", %s })' % (
                "fullscreen" if op == "fullscreen" else "maximized", win))
        if op in ("float", "tile") and win:
            return self._dispatch('hl.dsp.window.float({ %s, action = "%s" })' % (win, "enable" if op == "float" else "disable"))
        if op in ("pin", "unpin") and win:
            return self._dispatch('hl.dsp.window.pin({ %s, action = "%s" })' % (win, "enable" if op == "pin" else "disable"))
        if op == "centre" and win:
            return self._dispatch("hl.dsp.window.center({ %s })" % win)
        if op in size and win:
            x, y = size[op]
            return self._dispatch("hl.dsp.window.resize({ %s, x = %d, y = %d, relative = true })" % (win, x, y))
        if op in ("minimise", "scratchpad") and win:
            return self._dispatch('hl.dsp.window.move({ %s, workspace = "special:special", follow = false })' % win)
        if op == "move_workspace" and win:
            n = int(plan.get("n") or 0)
            return 1 <= n <= 10 and self._dispatch("hl.dsp.window.move({ %s, workspace = %d, follow = %s })" % (
                win, n, "true" if plan.get("follow") else "false"))
        name = str(plan.get("name") or "")
        if op == "move_monitor" and win and desktop.SCREEN_NAME.match(name):
            return self._dispatch('hl.dsp.window.move({ %s, monitor = "%s" })' % (win, name))
        if op == "workspace_monitor" and desktop.SCREEN_NAME.fullmatch(name):
            n = int(plan.get("n") or 0)
            if not 1 <= n <= 10:
                return False
            lua = ('if kuwai and kuwai.go_ws and kuwai.feature("per_monitor_ws") then '
                   'for _, m in ipairs(hl.get_monitors()) do if m.name == "%s" then '
                   'kuwai.go_ws(m.name, kuwai.workspaces.base(m) + %d); return true end end end; return false')
            code, out = _run(["hyprctl", "repl", lua % (name, n)])
            return code == 0 and out.strip() == "true"
        if op == "move_workspace_monitor" and win and desktop.SCREEN_NAME.fullmatch(name):
            n = int(plan.get("n") or 0)
            if not 1 <= n <= 10:
                return False
            lua = ('if not (kuwai and kuwai.go_ws and kuwai.feature("per_monitor_ws")) then return false end; '
                   'for _, m in ipairs(hl.get_monitors()) do if m.name == "%s" then '
                   'local id = kuwai.workspaces.base(m) + %d; '
                   'hl.dispatch(hl.dsp.window.move({ %s, workspace = id, follow = false })); '
                   'if %s then kuwai.go_ws(m.name, id) end; return true end end; return false')
            code, out = _run(["hyprctl", "repl", lua % (name, n, win, "true" if plan.get("follow") else "false")])
            return code == 0 and out.strip() == "true"
        if op == "focus_monitor" and desktop.SCREEN_NAME.match(name):
            return self._dispatch('hl.dsp.focus({ monitor = "%s" })' % name)
        d = str(plan.get("dir") or "")
        if op == "focus_dir" and d in ("left", "right", "up", "down"):
            return self._dispatch('hl.dsp.focus({ direction = "%s" })' % d)
        if op == "swap" and win and d in ("left", "right", "up", "down"):
            return self._dispatch('hl.dsp.window.swap({ %s, direction = "%s" })' % (win, d))
        if op == "scratchpad_show":
            return self._dispatch('hl.dsp.workspace.toggle_special("special")')
        if op in ("workspace_step", "workspace_empty"):
            here = next((m for m in self.monitors() if m["focused"]), None)
            cur = here["workspace"] if here else 0
            if op == "workspace_step":
                n = cur + int(plan.get("step") or 0)
            else:
                busy = {int((c.get("workspace") or {}).get("id") or 0) for c in self._clients() or []}
                n = next((i for i in range(1, 11) if i not in busy), 0)
            return self.workspace(n)
        if op == "workspace_back":
            return self._dispatch('hl.dsp.focus({ workspace = "previous" })')
        return False

    def _dispatch(self, lua: str, legacy: list[str] | None = None) -> bool:
        code, out = _run(["hyprctl", "dispatch", lua])
        if code == 0 and out.startswith("ok"):
            return True
        if legacy:
            code, out = _run(["hyprctl", "dispatch", *legacy])
            return code == 0 and out.startswith("ok")
        return False

    def send_keys(self, addr: str, mods: list[str], key: str, times: int = 1) -> tuple[bool, str]:
        if not self.valid(addr) or not _keys_ok(mods, key):
            return False, ""
        lua = 'hl.dsp.send_shortcut({ mods = "%s", key = "%s", window = "address:%s" })' % (" ".join(mods), key, addr)
        if times == 1:
            if self._dispatch(lua, ["sendshortcut", f"{' '.join(mods)},{key},address:{addr}"]):
                return True, "send_shortcut"
            return False, ""
        for i in range(0, times, 50):
            n = min(50, times - i)
            code, out = _run(["hyprctl", "--batch", " ; ".join(["dispatch " + lua] * n)], timeout=10)
            if code != 0 or "ok" not in out:
                return False, ""
        return True, "send_shortcut"

    def send_enter(self, addr: str) -> tuple[bool, str]:
        ok, via = self.send_keys(addr, [], "Return")
        if ok:
            return ok, via
        return Key().send_enter(addr) if self.focused() == addr and not panel_has_keys() else (False, "")

    def focus(self, addr: str) -> bool:
        return self.valid(addr) and self._dispatch("hl.dsp.focus({ window = \"address:%s\" })" % addr,
                                                   ["focuswindow", f"address:{addr}"])

    def workspace(self, n: int) -> bool:
        """Workspace n the way Super+n goes there: kuwai's (this screen's own n), else Hyprland's."""
        if not 1 <= n <= 10:
            return False
        if desktop.kuwai(self).available() and self._dispatch("kuwai.desktop(%d)" % n):
            return True
        return self._dispatch("hl.dsp.focus({ workspace = %d })" % n, ["workspace", str(n)])

    def close(self, addr: str) -> bool:
        return self.valid(addr) and self._dispatch("hl.dsp.window.close({ window = \"address:%s\" })" % addr,
                                                   ["closewindow", f"address:{addr}"])


class Sway:
    name = "sway"
    needs_focus = True
    msg = "swaymsg"

    def valid(self, addr: str) -> bool:
        return bool(CON_ID.match(addr or ""))

    def _tree(self):
        return _json([self.msg, "-t", "get_tree"])

    def _walk(self, n, ws: str = ""):
        if not isinstance(n, dict):
            return
        if n.get("type") == "workspace":
            ws = str(n.get("num", n.get("name", "")))
        yield n, ws
        for k in ("nodes", "floating_nodes"):
            for c in n.get(k) or []:
                yield from self._walk(c, ws)

    def exists(self, addr: str) -> bool | None:
        t = self._tree()
        if t is None:
            return None
        return any(str(n.get("id")) == addr and n.get("pid") for n, _ in self._walk(t))

    def focused(self) -> str | None:
        t = self._tree()
        if t is None:
            return None
        for n, _ in self._walk(t):
            if n.get("focused"):
                return str(n.get("id"))
        return ""

    def windows(self) -> list[dict]:
        t = self._tree()
        out = []
        for n, ws in self._walk(t) if t else []:
            if not n.get("pid") or n.get("type") not in ("con", "floating_con"):
                continue
            r = n.get("rect") or {}
            props = n.get("window_properties") or {}
            out.append({"address": str(n.get("id")), "class": str(n.get("app_id") or props.get("class") or ""),
                        "title": str(n.get("name") or ""), "pid": n.get("pid") or 0, "workspace": ws,
                        "rank": 0 if n.get("focused") else 1, "x": r.get("x", 0), "y": r.get("y", 0)})
        return out

    def active(self) -> dict:
        for w in self.windows():
            if w["rank"] == 0:
                return {k: w[k] for k in ("address", "class", "title", "pid", "workspace")}
        return {}

    def send_keys(self, addr: str, mods: list[str], key: str, times: int = 1) -> tuple[bool, str]:
        if not _keys_ok(mods, key) or self.focused() != addr:
            return False, ""
        return Key().keys(mods, key, times)

    def send_enter(self, addr: str) -> tuple[bool, str]:
        return Key().send_enter(addr)

    def focus(self, addr: str) -> bool:
        return self.valid(addr) and _run([self.msg, f"[con_id={addr}]", "focus"])[0] == 0

    def workspace(self, n: int) -> bool:
        return 1 <= n <= 10 and _run([self.msg, "workspace", "number", str(n)])[0] == 0

    def close(self, addr: str) -> bool:
        return self.valid(addr) and _run([self.msg, f"[con_id={addr}]", "kill"])[0] == 0


class Niri(Sway):
    name = "niri"

    def exists(self, addr: str) -> bool | None:
        ws = _json(["niri", "msg", "-j", "windows"])
        if not isinstance(ws, list):
            return None
        return any(str(w.get("id")) == addr for w in ws if isinstance(w, dict))

    def focused(self) -> str | None:
        w = _json(["niri", "msg", "-j", "focused-window"])
        return str(w.get("id") or "") if isinstance(w, dict) else None

    def windows(self) -> list[dict]:
        ws = _json(["niri", "msg", "-j", "windows"])
        out = []
        for w in ws if isinstance(ws, list) else []:
            if isinstance(w, dict):
                out.append({"address": str(w.get("id")), "class": str(w.get("app_id") or ""), "title": str(w.get("title") or ""),
                            "pid": w.get("pid") or 0, "workspace": str(w.get("workspace_id") or ""),
                            "rank": 0 if w.get("is_focused") else 1, "x": 0, "y": 0})
        return out

    def focus(self, addr: str) -> bool:
        return self.valid(addr) and _run(["niri", "msg", "action", "focus-window", "--id", addr])[0] == 0

    def workspace(self, n: int) -> bool:
        return 1 <= n <= 10 and _run(["niri", "msg", "action", "focus-workspace", str(n)])[0] == 0

    def close(self, addr: str) -> bool:
        return self.valid(addr) and _run(["niri", "msg", "action", "close-window", "--id", addr])[0] == 0


class Key:
    """The typed key: only ever called once the target is known to have focus."""
    name = "key"
    needs_focus = True

    def valid(self, addr: str) -> bool:
        return True

    def exists(self, addr: str) -> bool | None:
        return None

    def focused(self) -> str | None:
        return None

    def active(self) -> dict:
        return {}

    def windows(self) -> list[dict]:
        return []

    def keys(self, mods: list[str], key: str, times: int = 1) -> tuple[bool, str]:
        if not _keys_ok(mods, key) or not shutil.which("wtype"):
            return False, ""
        names = {"CTRL": "ctrl", "SHIFT": "shift", "ALT": "alt"}
        one: list[str] = []
        for m in mods:
            one += ["-M", names[m]]
        one += ["-k", key]
        for m in reversed(mods):
            one += ["-m", names[m]]
        code, _ = _run(["wtype", *(one * times)], timeout=10)
        return (code == 0), "wtype"

    def send_keys(self, addr: str, mods: list[str], key: str, times: int = 1) -> tuple[bool, str]:
        return False, ""

    def send_enter(self, addr: str) -> tuple[bool, str]:
        for cmd in (["wtype", "-k", "Return"], ["ydotool", "key", "28:1", "28:0"]):
            if shutil.which(cmd[0]):
                code, _ = _run(cmd)
                if code == 0:
                    return True, cmd[0]
        return False, ""

    def focus(self, addr: str) -> bool:
        return False

    def workspace(self, n: int) -> bool:
        return False

    def close(self, addr: str) -> bool:
        return False


def adapter():
    pick = os.environ.get("SHUUSH_DO_ADAPTER", "")
    table = {"hyprland": Hyprland, "sway": Sway, "niri": Niri, "key": Key}
    if pick in table:
        return table[pick]()
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        return Hyprland()
    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        return Sway()
    if os.environ.get("NIRI_SOCKET") and shutil.which("niri"):
        return Niri()
    return Key()


def kuwai_shell() -> str:
    return os.environ.get("KUWAI_SHELL") or str(Path.home() / ".local/share/kuwai/shell")


def next_agent(ad=None) -> bool:
    return desktop.kuwai(ad if ad is not None else adapter()).ipc("agents", "go")


def publish_target(rt: Path, take_dir: Path) -> None:
    """The command take's window as the take's target, the way a dictation's is
    ($XDG_RUNTIME_DIR/voxtype/target_window, a link swapped into place): the
    host seats the pill and draws the ring by it, for commands as for words."""
    link = rt / f".window.link.{os.getpid()}"
    with contextlib.suppress(OSError):
        link.unlink()
    try:
        with _lock(rt, "shuush-start.lock", fcntl.LOCK_EX | fcntl.LOCK_NB):
            (rt / "field_box.json").unlink(missing_ok=True)
            os.symlink(take_dir / "target_window", link)
            os.replace(link, rt / "target_window")
    except OSError:
        with contextlib.suppress(OSError):
            link.unlink()


def panel_has_keys() -> bool:
    """A kuwai panel that takes the keyboard (the launcher, …) is open: keys would go to it."""
    return _read(Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "kuwai" / "keys") == "panel"


def _kitty_sock(win: dict) -> str:
    pid = str(win.get("pid") or "")
    sock = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / f"mykitty-{pid}"
    return str(sock) if is_kitty(str(win.get("class") or "")) and pid.isdigit() and sock.is_socket() else ""


def kitty_focus(win: dict) -> str | None:
    """The kitty window (pane) id that has focus in this kitty, None when it can't be read."""
    sock = _kitty_sock(win)
    if not sock or not shutil.which("kitten"):
        return None
    doc = _json(["kitten", "@", "--to", f"unix:{sock}", "ls", "--match", "state:focused"])
    ids = [w.get("id") for o in doc or [] for t in o.get("tabs") or [] for w in t.get("windows") or []] \
        if isinstance(doc, list) else []
    return str(ids[0]) if len(ids) == 1 and isinstance(ids[0], int) else None


def kitty_enter(win: dict, pane: str) -> bool:
    sock = _kitty_sock(win)
    if not sock or not pane.isdigit() or not shutil.which("kitten"):
        return False
    return _run(["kitten", "@", "--to", f"unix:{sock}", "send-key", "--match", f"id:{pane}", "enter"])[0] == 0


def receipt_of(take: str, rt: Path) -> tuple[str, float | None]:
    """(how the take ended, when its receipt was written): from the take itself while outcome.json is
    still its own, else from the journal; ("", None) while it has none."""
    kind = ended(take, rt)
    if kind:
        d = rt / "takes" / take
        with contextlib.suppress(OSError):
            return kind, (d / "disposition").stat().st_mtime
        with contextlib.suppress(OSError):
            return kind, (rt / "outcome.json").stat().st_mtime
        return kind, None
    for r in reversed(rel._rows(rel.default_outcomes())):
        if str(r.get("take_id") or "") == take and str(r.get("outcome") or "") not in ("", "started"):
            return rel.CANON.get(str(r["outcome"]), "failed"), rel._epoch(r.get("ts"))
    return "", None


# ── phase 1: a tap sends ─────────────────────────────────────────────────────────


def send(take: str, rt: Path, ad=None, spoken: bool = False) -> dict:
    with _lock(rt, "take-edit.lock"):
        return _send(take, rt, ad, spoken)


def _send(take: str, rt: Path, ad, spoken: bool) -> dict:
    """Enter into the take's own window: only if it still exists and still has focus. `spoken`: the
    take ended with a spoken "send" (shuush_spoken_send.py); in a terminal it goes only to an agent
    still in front of the take's pane."""
    ad = ad or adapter()
    w = rel._take_window(rt / "takes" / take)
    cls = str(w.get("class") or "")
    addr = str(w.get("address") or "")
    if not addr or not ad.valid(addr):
        return emit("none", take, cls, "no window was captured for the last take", rt=rt)
    here = ad.exists(addr)
    if here is False:
        return emit("gone", take, cls, rt=rt)
    focus = ad.focused()
    if focus is not None and focus != addr:
        return emit("moved", take, cls, rt=rt)
    if focus is None:
        return emit("failed", take, cls, "which window has focus could not be read", rt=rt)
    if panel_has_keys():
        return emit("moved", take, cls, "a panel has the keyboard", rt=rt)
    d = rt / "takes" / take
    kind, at = receipt_of(take, rt)
    if kind != "delivered" or (d / "scratched").exists() or (d / "pp_private").exists():
        return emit("unsent", take, cls, "the take has no receipt that it was typed", rt=rt)
    if at is None or time.time() - at > SEND_FOR_S:
        return emit("none", take, cls, "the take is too old to send", rt=rt)
    pane = ""
    if _kitty_sock(w) or (d / "kitty_pane").exists():
        pane = _read(d / "kitty_pane")
        if not pane or kitty_focus(w) != pane:
            return emit("moved", take, cls, "not the pane the take went into", rt=rt)
    if spoken and is_terminal(cls) and not agent_in(w, pane or None):
        return emit("prompt", take, cls, "no agent in front of the take's pane", rt=rt)
    if (d / "target_field").exists() and not rel.check_field(d):
        return emit("moved", take, cls, "the field changed", rt=rt)
    active = ad.active()
    if (active.get("address") != addr or (w.get("pid") and active.get("pid") != w["pid"])
            or panel_has_keys() or (rt / "sensitive_field").exists()):
        return emit("moved", take, cls, "the destination changed", rt=rt)
    try:
        os.close(os.open(d / "sent", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return emit("none", take, cls, "already sent", rt=rt)
    except OSError:
        return emit("failed", take, cls, "the take could not be marked", rt=rt)
    ok, via = (kitty_enter(w, pane), "kitty") if pane else ad.send_enter(addr)
    if not ok:
        with contextlib.suppress(OSError):
            (d / "sent").unlink()
        return emit("failed", take, cls, "the key could not be sent", rt=rt)
    return emit("sent", take, cls, via=via, rt=rt, verb="spoken" if spoken else None)


def ended(take: str, rt: Path) -> str:
    """The take's receipt as a bucket, or "" while it has none."""
    d = rt / "takes" / take
    disp = _read(d / "disposition")
    if disp:
        return rel.CANON.get(disp, "failed")
    if rel._has_receipt(take, rt):
        try:
            doc = json.loads((rt / "outcome.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "failed"
        if not isinstance(doc, dict) or str(doc.get("take_id") or "") != take:
            return ""
        if doc.get("private"):
            return "private_not_inserted"
        kind = rel.CANON.get(str(doc.get("outcome") or ""), "failed")
        if kind == "cancelled" and doc.get("delivery_mode") is None and worker(take):
            return ""
        return kind
    return ""


def worker(take: str) -> bool:
    return rel.worker_has(take)


def wait_receipt(take: str, rt: Path, clock=time.monotonic, sleep=time.sleep, wait_s: float = WAIT_S) -> str:
    end = clock() + wait_s
    while clock() < end:
        kind = ended(take, rt)
        if kind:
            return kind
        sleep(0.05)
    return ""


def send_after(take: str, rt: Path, clock=time.monotonic, sleep=time.sleep, wait_s: float = WAIT_S, ad=None,
               spoken: bool = False) -> dict:
    """Enter once the take's receipt says it was typed. `spoken`: asked by the take's own last word;
    a take that was not typed (cancelled, kept, private) already says so, so this says nothing."""
    d = rt / "takes" / take
    try:
        fd = os.open(d / "send_after", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        return {"result": "waiting", "take_id": take}
    except OSError:
        pass
    cls = rel._take_class(d)
    if not spoken:
        emit("waiting", take, cls, rt=rt)
    kind = wait_receipt(take, rt, clock, sleep, wait_s)
    if spoken and kind != "delivered":
        return {"result": "unsent", "take_id": take, "why": kind or "the take did not finish"}
    if not kind:
        return emit("unsent", take, cls, "the take did not finish", rt=rt)
    if kind != "delivered":
        return emit("unsent", take, cls, kind, rt=rt)
    sleep(int(os.environ.get("SHUUSH_DO_SETTLE_MS", SETTLE_MS) or 0) / 1000)
    return send(take, rt, ad, spoken=spoken)


def finish_take(take: str) -> None:
    """Stop a running take the way the dictation key's second press does."""
    toggle = Path(__file__).with_name("voxtype-toggle.sh")
    _run([str(toggle), "finish", take], timeout=5)


def tap(rt: Path | None = None, ad=None, card: str | None = None, at: int | None = None, **kw) -> dict:
    """`card`: the card up when Do went down ("" none), `at` when that was; None, a tap with no key
    (the card up now)."""
    rt = rt or runtime()
    up = pending_ask(rt, at)
    if up and up.get("voice"):
        return emit("not", str(up.get("take_id") or ""), str(up.get("class") or ""), rt=rt, verb="confirm",
                    say="Say yes to go ahead")
    if up:
        return confirm(rt, ad, ask_id=card_id(rt) if card is None else card, at=at)
    take = _read(rt / "current_capture")
    d = rt / "takes" / take
    if not take.isdigit() or not d.is_dir():
        return emit("none", "", "", "no take yet", rt=rt)
    state = _read(rt / "state")
    if state in LIVE:
        if (d / "send_after").exists():
            return {"result": "waiting", "take_id": take}
        finish_take(take)
        return send_after(take, rt, ad=ad, **kw)
    young = time.time() - int(take) / 1e9 < WAIT_S
    if state == "transcribing" or (young and (d / "shuush_delivery").exists() and not ended(take, rt)):
        return send_after(take, rt, ad=ad, **kw)
    return send(take, rt, ad)


# ── phase 2: the command take ────────────────────────────────────────────────────


@contextlib.contextmanager
def _lock(rt: Path, name: str = "do.lock", flags: int = fcntl.LOCK_EX):
    rt.mkdir(parents=True, exist_ok=True)
    fd = os.open(rt / name, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, flags)
        yield
    finally:
        os.close(fd)


def commands_on() -> bool:
    return os.environ.get("SHUUSH_DO_COMMANDS", "1") != "0"


def voxtype_bin() -> str:
    return os.environ.get("SHUUSH_VOXTYPE_BIN") or "voxtype"


def cap(*names: str) -> bool:
    try:
        import shuush_caps
        with open(os.devnull, "w") as quiet, contextlib.redirect_stderr(quiet):
            return shuush_caps.has(list(names)) == 0
    except Exception:
        return False


def has_do_profile() -> bool:
    import tomllib
    p = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype" / "config.toml"
    try:
        return isinstance(tomllib.loads(p.read_text(encoding="utf-8")).get("profiles", {}).get("do"), dict)
    except (OSError, ValueError):
        return False


def muted() -> bool:
    code, out = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"], timeout=1)
    return code == 0 and "MUTED" in out


def spawn_arm(stamp: str) -> None:
    subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "arm", stamp], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)


def press(rt: Path | None = None, ad=None, arm=None) -> int:
    rt = rt or runtime()
    stamp = str(now_ms())
    try:
        rt.mkdir(parents=True, exist_ok=True)
        _write(rt / "do_down", stamp)
        _write(rt / "do_down_ask", json.dumps({"stamp": stamp, "ask": card_id(rt)}))
    except OSError:
        return 0
    state = _read(rt / "state") or "idle"
    if state != "idle" or not commands_on():
        return 0
    ad = ad or adapter()
    try:
        _write(rt / "do_target.json", json.dumps({"stamp": stamp, "window": ad.active()}))
    except OSError:
        return 0
    (arm or spawn_arm)(stamp)
    return 0


def field_known(d: Path, win: dict) -> None:
    """The heard words of a command take are kept (do.json, do-misses.jsonl) only
    over a field known not to be private: the take starts private, and this
    lifts it when the probe knows the field, and publishes its geometry for
    the pill while this take still owns the target."""
    rt = d.parent.parent
    address = str(win.get("address") or "")
    box = d / "field_box.json"
    args = ["--sensitivity-only"]
    if address:
        args += ["--field-box", str(box), "--address", address]
    try:
        p = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("voxtype_screen_ctx.py")),
                            str(win.get("pid") or 0), str(win.get("class") or ""), str(win.get("title") or ""),
                            *args], capture_output=True, text=True, timeout=1.0)
        doc = json.loads(p.stdout or "null")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return
    if isinstance(doc, dict) and doc.get("private") is False and doc.get("password") is False \
            and not (rt / "sensitive_field").exists():
        with contextlib.suppress(OSError):
            (d / "command_private").unlink()
        if box.is_file():
            with contextlib.suppress(OSError):
                with _lock(rt), _lock(rt, "shuush-start.lock", fcntl.LOCK_EX | fcntl.LOCK_NB):
                    if (rt / "target_window").readlink() == d / "target_window":
                        os.replace(box, rt / "field_box.json")


def arm(stamp: str, rt: Path | None = None, sleep=time.sleep, start=None, snap=None, ask_field=None,
        vocab=None, origin=None) -> int:
    rt = rt or runtime()
    where = act_mod.start_origin(origin)
    if vocab or start is None:
        with contextlib.suppress(Exception):
            (vocab or (lambda: desktop.write_vocabulary(adapter())))()
    wait = int(os.environ.get("SHUUSH_DO_ARM_MS", ARM_MS) or 0) - (now_ms() - int(stamp) if stamp.isdigit() else 0)
    if wait > 0:
        sleep(wait / 1000)
    with _lock(rt):
        if _read(rt / "do_down") != stamp or (_read(rt / "state") or "idle") != "idle":
            return 0
        tgt = _jread(rt / "do_target.json") or {}
        if str(tgt.get("stamp")) != stamp:
            return 0
        win = tgt.get("window") if isinstance(tgt.get("window"), dict) else {}
        cls = str(win.get("class") or "")
        if not cap("command_take"):
            emit("not", "", cls, rt=rt, verb="listen", say="Commands need the newer voxtype")
            return 0
        if muted():
            emit("not", "", cls, rt=rt, verb="listen", say="Microphone is muted")
            return 0
        take = str(time.time_ns())
        d = rt / "takes" / take
        try:
            d.mkdir(parents=True)
            (d / "command").write_text("1")
            (d / "target_window").write_text(json.dumps(win))
            publish_target(rt, d)
            (d / "ask_seen").write_text(seen_at(rt, stamp))
            (d / "command_private").write_text("1")
            _write(rt / "do_take", json.dumps({"stamp": stamp, "take": take, "at_ms": now_ms()}))
            if cap("take_identity"):
                _write(rt / "take_id", take)
            else:
                with contextlib.suppress(OSError):
                    (rt / "take_id").unlink()
        except OSError:
            return 0
        emit("listening", take, cls, rt=rt, verb="listen")
        ok = (start or start_take)(d)
        if ok and start is None:
            with contextlib.suppress(Exception):
                rel.record(rt)
        if not ok:
            with contextlib.suppress(OSError):
                (rt / "do_take").unlink()
            emit("failed", take, cls, "the command take did not start", rt=rt, verb="listen", say="Couldn’t listen for a command")
            return 0
    act_mod.keep_origin(where, d, win)
    if ask_field is not None or start is None:
        (ask_field or field_known)(d, win)
    if snap is not None or start is None:
        listen_for_agents(rt, d, take, win, snap or shuush_agents.snapshot)
    if start is None:
        watch(rt, stamp, take)
    return 0


def watch(rt: Path, stamp: str, take: str, sleep=time.sleep, stop=None) -> bool:
    """A command take whose key-up never came (a lost release, a reload mid-hold) stops HEAR_S
    after key-down, doing nothing. True when it stopped it."""
    end = int(stamp) + HEAR_S * 1000
    while now_ms() < end:
        sleep(min(1.0, max(0.05, (end - now_ms()) / 1000)))
        doc = _jread(rt / "do_take")
        if not isinstance(doc, dict) or str(doc.get("take")) != take or _read(rt / "do_down") != stamp:
            return False
    with _lock(rt):
        doc = _jread(rt / "do_take")
        if not isinstance(doc, dict) or str(doc.get("take")) != take or _read(rt / "do_down") != stamp:
            return False
        doc["cancelled"] = True
        with contextlib.suppress(OSError):
            _write(rt / "do_take", json.dumps(doc))
            (rt / "takes" / take / "dropped").write_text("1")
    (stop or (lambda: _run([voxtype_bin(), "record", "cancel"], timeout=3)))()
    emit("cancelled", take, str(rel._take_window(rt / "takes" / take).get("class") or ""), rt=rt, verb="cancel",
         say="Stopped · Do was held too long")
    return True


def listen_for_agents(rt: Path, d: Path, take: str, win: dict, snap) -> None:
    """The agents as they are at key-down, kept with the take; while it still listens, the
    island shows the approval "allow" would answer."""
    pane = kitty_focus(win)
    if pane:
        with contextlib.suppress(OSError):
            (d / "kitty_pane").write_text(pane)
    try:
        agents = snap(d)
    except Exception:
        return
    pv = shuush_agents.preview(agents, win, focus_of(win, pane or ""))
    if not pv:
        return
    with _lock(rt):
        now = _jread(rt / "do.json") or {}
        if now.get("result") == "listening" and str(now.get("take_id") or "") == take:
            emit("listening", take, str(win.get("class") or ""), rt=rt, verb="listen", **pv)


def pill_shows_commands(rt: Path) -> bool:
    """The OSD on screen is the KitsuneHud pill, which draws a command take as one (the command
    colour, the words heard, then the result): the take runs with the OSD on. Any other OSD
    would draw it as dictation, so there it stays hidden (--no-osd). SHUUSH_DO_OSD=0/1 decides."""
    env = os.environ.get("SHUUSH_DO_OSD", "")
    if env in ("0", "1"):
        return env == "1"
    doc = _jread(rt / "quickshell-style.json")
    return isinstance(doc, dict) and "/kitsune-hud/KitsuneHud.qml" in str(doc.get("custom_qml") or "")


def start_take(d: Path) -> bool:
    osd = [] if pill_shows_commands(d.parent.parent) else ["--no-osd"]
    cmd = [voxtype_bin(), "record", "start", f"--file={d / 'heard.txt'}", *osd, "--no-post-process"]
    if has_do_profile():
        cmd += ["--profile", "do"]
    return _run(cmd, timeout=5)[0] == 0


def command_take(rt: Path, stamp: str) -> dict | None:
    doc = _jread(rt / "do_take")
    if isinstance(doc, dict) and str(doc.get("stamp")) == stamp and str(doc.get("take", "")).isdigit():
        return doc
    return None


def release(rt: Path | None = None, ad=None, **kw) -> dict:
    rt = rt or runtime()
    release_ns = time.monotonic_ns()
    wall = os.environ.get("SHUUSH_DO_RELEASE_AT", "").replace(",", ".")
    if re.fullmatch(r"[0-9]+\.[0-9]+", wall):
        lag = time.time() - float(wall)
        if 0 <= lag < 60:
            release_ns -= round(lag * 1e9)
    down = _read(rt / "do_down")
    with _lock(rt):
        card = seen_at(rt, down) if down else ""
        for f in ("do_down", "do_down_ask"):
            with contextlib.suppress(OSError):
                (rt / f).unlink()
        cmd = command_take(rt, down) if down else None
    at = int(down) if down.isdigit() else None
    held = now_ms() - int(down) if down.isdigit() else 0
    tap_ms = int(os.environ.get("SHUUSH_TAP_MS", TAP_MS) or TAP_MS)
    if held < tap_ms:
        if cmd:
            drop_take(rt, cmd)
        return tap(rt, ad, card=card, at=at, **kw)
    if cmd and cmd.get("cancelled"):
        with contextlib.suppress(OSError):
            (rt / "do_take").unlink()
        return {"result": "cancelled", "take_id": str(cmd["take"])}
    if cmd:
        token = _command_stages.set({"release": release_ns})
        try:
            return hear(rt, cmd, ad, **kw)
        finally:
            _command_stages.reset(token)
    state = _read(rt / "state")
    if state in LIVE or state == "transcribing" or pending_ask(rt, at):
        return tap(rt, ad, card=card, at=at, **kw)
    if not commands_on():
        return emit("commands", "", "", rt=rt)
    return emit("failed", "", "", "no command take", rt=rt, verb="listen", say="Couldn’t listen for a command")


def drop_take(rt: Path, cmd: dict) -> None:
    """A tap that outlived the arm: the command take it started is thrown away."""
    with contextlib.suppress(OSError):
        (rt / "do_take").unlink()
    d = rt / "takes" / str(cmd["take"])
    with contextlib.suppress(OSError):
        (d / "dropped").write_text("1")
    _run([voxtype_bin(), "record", "cancel"], timeout=3)


def cancel_take(rt: Path | None = None) -> dict:
    """Escape during a command take: nothing is done, and the take's receipt says so."""
    rt = rt or runtime()
    with _lock(rt):
        doc = _jread(rt / "do_take")
        if not isinstance(doc, dict) or not str(doc.get("take", "")).isdigit() \
                or now_ms() - int(doc.get("at_ms") or 0) > HEAR_S * 1000 * 3:
            return {"result": "none"}
        doc["cancelled"] = True
        with contextlib.suppress(OSError):
            _write(rt / "do_take", json.dumps(doc))
    take = str(doc["take"])
    with contextlib.suppress(OSError):
        (rt / "takes" / take / "dropped").write_text("1")
    return emit("cancelled", take, str(rel._take_window(rt / "takes" / take).get("class") or ""), rt=rt,
                verb="cancel", say="Cancelled")


def stop_take() -> None:
    _run([voxtype_bin(), "record", "stop"], timeout=5)


EMPTY = ("no_speech", "too_short", "empty", "no_input", "cancelled")


def heard_text(d: Path, clock=time.monotonic, sleep=time.sleep, wait_s: float = HEAR_S) -> str | None:
    """The command take's words once the daemon has written them; "" when it heard none
    (it writes no file then, only its outcome); None when it never answered."""
    end = clock() + wait_s
    rt = d.parent.parent
    while clock() < end:
        if (d / "heard.txt.done").exists():
            try:
                return (d / "heard.txt").read_text(encoding="utf-8")
            except OSError:
                return ""
        doc = _jread(rt / "outcome.json")
        if isinstance(doc, dict) and str(doc.get("take_id") or "") == d.name:
            if str(doc.get("outcome") or "") in EMPTY:
                return ""
            if rel.CANON.get(str(doc.get("outcome") or "")) not in (None, "delivered"):
                return None
        sleep(0.03)
    return None


def hear(rt: Path, cmd: dict, ad=None, stop=None, clock=time.monotonic, sleep=time.sleep, **kw) -> dict:
    take = str(cmd["take"])
    d = rt / "takes" / take
    win = rel._take_window(d)
    cls = str(win.get("class") or "")
    emit("hearing", take, cls, rt=rt, verb="listen")
    act_mod.prepare(take)
    stage("stop_request")
    (stop or stop_take)()
    stage("stop_return")
    text = heard_text(d, clock, sleep)
    stage("words_ready")
    with contextlib.suppress(OSError):
        (rt / "do_take").unlink()
    if text is None:
        return emit("failed", take, cls, "no words came back", rt=rt, verb="listen", say="Couldn’t hear that")
    private = ((d / "command_private").exists() or (d / "pp_private").exists()
               or (rt / "sensitive_field").exists())
    stamp = str(cmd.get("stamp") or "")
    return route(text, win, rt, ad, take=take, private=private, sleep=sleep, clock=clock, card=_read(d / "ask_seen"),
                 at=int(stamp) if stamp.isdigit() else None)


# ── the router ───────────────────────────────────────────────────────────────────


def _tokens(cls: str) -> list[str]:
    return [t for t in re.split(r"[-._ ]+", (cls or "").lower()) if t]


def app_of(cls: str):
    """(name, aliases) for a window class: by the whole class, else by a part of it
    ("probe-kitty", "org.wezfurlong.wezterm")."""
    c = (cls or "").strip().lower()
    return APPS.get(c) or next((APPS[t] for t in _tokens(c) if t in APPS), None)


def friendly(cls: str) -> str:
    c = (cls or "").strip()
    hit = app_of(c)
    if hit:
        return hit[0]
    if not c:
        return ""
    last = c.split(".")[-1]
    last = re.sub(r"[-_]+", " ", last)
    last = re.sub(r"([a-z])([A-Z])", r"\1 \2", last).strip()
    return (last[:1].upper() + last[1:])[:24]


def is_terminal(cls: str) -> bool:
    c = (cls or "").lower()
    return c in TERMINALS or any(t in TERMINALS or t == "terminal" for t in _tokens(c))


def is_kitty(cls: str) -> bool:
    return "kitty" in _tokens(cls)


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", grammar.normalise(s))


def _names(w: dict) -> list[str]:
    hit = app_of(w["class"])
    names = list(hit[1]) if hit else []
    names += [friendly(w["class"]), w["class"]]
    return [n for n in names if n]


def _title_words(title: str) -> list[str]:
    return [t for t in grammar.normalise(title).split() if len(t) > 1]


def score(name: str, w: dict) -> tuple[float, str]:
    """How well a spoken name fits a window, and how: by its app, or by its title."""
    n = _squash(name)
    if not n:
        return 0.0, ""
    best, how = 0.0, ""
    for a in _names(w):
        s = _squash(a)
        if not s:
            continue
        r = 1.0 if s == n else difflib.SequenceMatcher(None, n, s).ratio() * 0.95
        if r > best:
            best, how = r, "app"
    words = grammar.normalise(name).split()
    tw = _title_words(w.get("title", ""))
    if words and tw:
        hits = sum(1 for x in words if any(x == t or difflib.SequenceMatcher(None, x, t).ratio() >= 0.85 for t in tw))
        r = 0.9 * hits / len(words) if hits == len(words) else 0.6 * hits / len(words)
        if r > best:
            best, how = r, "title"
    return best, how


def match_window(name: str, windows: list[dict]) -> tuple[list[dict], str]:
    """(choices, how): one window when the name fits one; up to five when it fits several apps
    or titles about as well; none when it fits nothing."""
    scored = []
    for w in windows:
        s, how = score(name, w)
        if s >= 0.75:
            scored.append((s, how, w))
    if not scored:
        return [], ""
    scored.sort(key=lambda x: (-x[0], x[2].get("rank", 99)))
    top_s, top_how, top_w = scored[0]
    close = [x for x in scored if x[0] >= top_s - 0.1]
    if top_how == "app":
        by_app: dict[str, tuple] = {}
        for x in close:
            k = x[2]["class"].lower()
            if x[1] == "app" and (k not in by_app or x[2].get("rank", 99) < by_app[k][2].get("rank", 99)):
                by_app[k] = x
        others = [x for x in close if x[1] == "title" and x[2]["class"].lower() not in by_app]
        picks = list(by_app.values()) + others
        if len(picks) == 1:
            return [picks[0][2]], "app"
        return [x[2] for x in picks[:5]], "ask"
    if len(close) == 1:
        return [top_w], "title"
    return [x[2] for x in close[:5]], "ask"


def label(w: dict) -> str:
    app = friendly(w.get("class", ""))
    title = re.sub(r"\s+[—–-]\s+[^—–-]*$", "", str(w.get("title") or "")).strip()
    if title and title.lower() != app.lower():
        t = title if len(title) <= 28 else title[:27] + "…"
        return f"{app} · {t}" if app else t
    return app or "a window"


def pending_ask(rt: Path, at: int | None = None) -> dict | None:
    """The card up, if it was still up at `at` (the key-down of what answers it; default now)."""
    doc = _jread(rt / "do_ask.json")
    if isinstance(doc, dict) and int(doc.get("until_ms") or 0) > (at if at is not None else now_ms()):
        return doc
    return None


def card_id(rt: Path) -> str:
    return str((pending_ask(rt) or {}).get("id") or "")


def seen_at(rt: Path, stamp: str) -> str:
    """The card that was up when Do went down at `stamp`, "" for none."""
    doc = _jread(rt / "do_down_ask")
    return str(doc.get("ask") or "") if isinstance(doc, dict) and str(doc.get("stamp")) == stamp else ""


def _same(doc: dict, ask_id: str | None) -> bool:
    return ask_id is None or (bool(ask_id) and str(doc.get("id") or "") == ask_id)


def ask(rt: Path, take: str, cls: str, say: str, plans: list[dict], heard: str = "", options: list[str] | None = None,
        verb: str = "", voice: bool = False, what: str = "", wake_turn=None) -> dict:
    """A card. `voice`: answered only by saying it (yes, confirm, a number) or a click, never a tap."""
    until = now_ms() + int(os.environ.get("SHUUSH_DO_ASK_MS", ASK_MS) or ASK_MS)
    kid = "k" + secrets.token_hex(8)
    choices = [hashlib.sha256(f"{kid}:{i}:{json.dumps(p, sort_keys=True)}".encode()).hexdigest()[:16]
               for i, p in enumerate(plans)]
    try:
        with _lock(rt):
            if verb == "wake":
                import shuush_wake
                if not shuush_wake.current(rt, wake_turn):
                    return {"result": "not"}
            _write(rt / "do_ask.json", json.dumps({"until_ms": until, "take_id": take, "class": cls, "say": say,
                                                   "plans": plans, "verb": verb, "voice": voice, "id": kid,
                                                   "choices": choices}))
    except OSError:
        return emit("failed", take, cls, "the card could not be kept", rt=rt, verb=verb, say="Couldn’t do that")
    opts = [{"n": i + 1, "say": o} for i, o in enumerate(options or [])]
    return emit("ask", take, cls, rt=rt, verb=verb, say=say, heard=heard, options=opts, until_ms=until,
                voice=True if voice else None, what=what, ask_id=kid, choices=choices)


def dismiss(rt: Path | None = None, quiet: bool = False, ask_id: str | None = None, at: int | None = None) -> dict:
    """No to the card `ask_id` (None: whichever is up)."""
    rt = rt or runtime()
    with _lock(rt):
        had = pending_ask(rt, at)
        if had and not _same(had, ask_id):
            if quiet:
                return {"result": "not"}
            return emit("not", str(had.get("take_id") or ""), str(had.get("class") or ""), rt=rt, verb="cancel",
                        say=CHANGED)
        with contextlib.suppress(OSError):
            (rt / "do_ask.json").unlink()
    if quiet:
        return {"result": "cancelled"}
    return emit("cancelled", str((had or {}).get("take_id") or ""), str((had or {}).get("class") or ""), rt=rt,
                verb="cancel", say="Cancelled")


def confirm(rt: Path | None = None, ad=None, pick: int = 1, chosen: bool = False, ask_id: str | None = None,
            option: str | None = None, at: int | None = None) -> dict:
    """Yes to the card `ask_id` (None: whichever is up), its option `option` or number `pick`. The card is
    compared and taken under the lock; a card that is not the one named is left as it is."""
    rt = rt or runtime()
    with _lock(rt):
        doc = pending_ask(rt, at)
        if not doc:
            with contextlib.suppress(OSError):
                (rt / "do_ask.json").unlink()
            return emit("not", "", "", rt=rt, verb="confirm", say="Nothing to confirm")
        take, cls = str(doc.get("take_id") or ""), str(doc.get("class") or "")
        plans, choices = doc.get("plans") or [], doc.get("choices") or []
        if not _same(doc, ask_id) or (option is not None and option not in choices):
            return emit("not", take, cls, rt=rt, verb="confirm", say=CHANGED)
        if option is not None:
            pick, chosen = choices.index(option) + 1, True
        if doc.get("voice") and len(plans) > 1 and not chosen:
            return emit("not", take, cls, rt=rt, verb="confirm", say="Say its number")
        with contextlib.suppress(OSError):
            (rt / "do_ask.json").unlink()
        if not (1 <= pick <= len(plans)):
            return emit("not", take, cls, rt=rt, verb="pick", say=f"There is no {pick}")
        plan = plans[pick - 1]
    return act(plan, rt, ad or adapter(), take)


def act(plan: dict, rt: Path, ad, take: str = "") -> dict:
    """Run one checked plan: keys to a window, focus, a workspace, a close; a module's own plans by that module."""
    stage("action_start")
    for mod in MODULES:
        r = mod.act(plan, rt, ad, take, do=sys.modules[__name__])
        if r is not None:
            return r
    kind = plan.get("do")
    if kind == "wake":
        import shuush_wake
        return shuush_wake.confirmed(plan, rt, ad)
    cls = str(plan.get("class") or "")
    say = str(plan.get("say") or "")
    verb = str(plan.get("verb") or kind or "")
    addr = str(plan.get("address") or "")
    if kind in ("keys", "close", "focus"):
        if not ad.valid(addr):
            return emit("not", take, cls, rt=rt, verb=verb, say="Not done · no window")
        if ad.exists(addr) is False:
            return emit("not", take, cls, rt=rt, verb=verb, say="Not done · window closed")
    if kind == "keys":
        if verb == "scratch":
            return emit("not", take, cls, rt=rt, verb=verb, say="Can't verify the last take")
        front = ad.focused()
        if front is None:
            return emit("not", take, cls, rt=rt, verb=verb, say="Not done · can’t tell what’s in front")
        if panel_has_keys():
            return emit("not", take, cls, rt=rt, verb=verb, say="Not done · a panel has the keyboard")
        if front != addr and (ad.needs_focus or not plan.get("anyway")):
            if ad.needs_focus:
                return emit("not", take, cls, rt=rt, verb=verb, say="Not done · focus moved")
            app = friendly(cls) or "that window"
            return ask(rt, take, cls, f"Do it in {app}?", [dict(plan, anyway=True)], verb=verb, voice=True,
                       what=f"{app} isn’t in front any more · {say}")
        via = ""
        for step in plan.get("steps") or []:
            ok, via = ad.send_keys(addr, list(step.get("mods") or []), str(step.get("key") or ""), int(step.get("times") or 1))
            if not ok:
                return emit("failed", take, cls, "the key could not be sent", rt=rt, verb=verb, say="Couldn’t press that")
        return emit("did", take, cls, via=via, rt=rt, verb=verb, say=say)
    if kind == "focus":
        ok = ad.focus(addr)
    elif kind == "close":
        ok = ad.close(addr)
    elif kind == "workspace":
        ok = ad.workspace(int(plan.get("n") or 0))
    elif kind == "agent":
        ok = next_agent(ad)
    else:
        ok = False
    if not ok:
        return emit("failed", take, cls, f"{kind} failed", rt=rt, verb=verb, say="Couldn’t do that")
    return emit("did", take, cls, rt=rt, verb=verb, say=say)


def command_terms(ctx: dict | None = None, cap: int = grammar.MAX_TERMS) -> list[str]:
    """The command profile's vocabulary in one place: the core grammar's words, then each
    module's (with ctx, the names that can be said now), most likely first, once each, at
    most `cap` (the fork's limit)."""
    out: list[str] = []
    seen: set[str] = set()
    parts = [grammar.terms()]
    for mod in MODULES:
        fn = getattr(mod, "terms", None)
        if fn:
            parts.append(fn(ctx) if fn.__code__.co_argcount else fn())
    for part in parts:
        for t in part:
            t = re.sub(r"\s+", " ", str(t or "")).strip()
            k = re.sub(r"[^a-z0-9]", "", t.lower())
            if t and k and k not in seen and len(t) <= 40:
                seen.add(k)
                out.append(t)
    return out[:cap]


def command_groups() -> list[dict]:
    """What can be said, by area: the core's, then each module's."""
    out = grammar.groups()
    for mod in MODULES:
        fn = getattr(mod, "groups", None)
        for a, items in (fn() if fn else []):
            out.append({"area": a, "items": [{"say": s, "does": d} for s, d in items]})
    return out


def teachable(t: str, win: dict, ad) -> tuple[str, float]:
    """The command a miss most likely meant, when it is close enough to offer: a whole
    command (never a bare "go to"), or a key bind's description."""
    if len(t.split()) > 6:
        return "", 0.0
    extra = [x for mod in MODULES if hasattr(mod, "phrases") for x in mod.phrases(ad)]
    near, score = grammar.nearest(t, extra)
    if score < 0.8 or not near:
        return "", score
    said, meant = t.split(), near.split()
    if len(said) != len(meant):
        if score < 0.9:
            return "", score
    elif any(grammar._close(a, b) < 0.7 for a, b in zip(said, meant) if a != b):
        return "", score
    if grammar.parse(near, alias={})["verb"] in ("miss", "nothing") and near not in extra:
        return "", score
    return near, score


def keep_miss(heard: str, cls: str, near: str) -> None:
    p = misses_log()
    try:
        rows = rel._rows(p)[-(MISSES_KEPT - 1):]
        rows.append({"ts": rel._iso(time.time()), "heard": heard[:200], "app_class": cls, "near": near})
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, p)
    except OSError:
        pass


def scratch(rt: Path, win: dict, ad) -> str:
    """Called under take-edit.lock: a send and a scratch can't both claim a take."""
    take = _read(rt / "current_capture")
    d = rt / "takes" / take
    if (not take.isdigit() or not 0 <= time.time() - int(take) / 1e9 <= SCRATCH_MAX_S
            or any((d / f).exists() for f in ("scratched", "sent", "pp_private", "command"))):
        return "Nothing to remove here"
    original = rel._take_window(d)
    if (not original.get("pid") or not (d / "target_field").is_file()
            or any(win.get(k) != original.get(k) for k in ("address", "pid", "class"))):
        return "Can't verify the original field"
    row = next((r for r in reversed(rel._rows(rel.default_history())) if str(r.get("take_id")) == take), {})
    text = row.get("clean")
    # The command itself can already have replaced the daemon's one-slot outcome.
    kind, _ = receipt_of(take, rt)
    recorded = rel.CANON.get(str(row.get("outcome") or ""))
    if (row.get("private") or not isinstance(text, str) or not text.strip() or len(text) > SCRATCH_MAX_CHARS
            or row.get("chars", len(text)) != len(text)
            or (kind or recorded) != "delivered" or (row.get("outcome") and recorded != "delivered")):
        return "Can't verify the last take"
    active = ad.active()
    if (any(active.get(k) != original.get(k) for k in ("address", "pid", "class"))
            or panel_has_keys() or (rt / "sensitive_field").exists() or _read(rt / "current_capture") != take):
        return "The destination changed"
    if not rel.check_field(d, scratch=text):
        return "Couldn't verify the edit"
    with contextlib.suppress(OSError):
        (d / "scratched").touch(mode=0o600)
    return ""


def before_caret(win: dict) -> str | None:
    """The text before the caret in the target's focused field (AT-SPI), None when unreadable."""
    if is_terminal(win.get("class", "")):
        return None
    try:
        p = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("voxtype_screen_ctx.py")),
                            str(win.get("pid") or 0), str(win.get("class") or ""), str(win.get("title") or "")],
                           capture_output=True, text=True, timeout=1.0, env={**os.environ, "PP_SCREEN_BUDGET_S": "0.4"})
        doc = json.loads(p.stdout or "null")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if not isinstance(doc, dict) or doc.get("password") or not doc.get("source"):
        return None
    t = doc.get("before_caret")
    return t if isinstance(t, str) and t else None


def last_sentence_len(text: str) -> int:
    t = text.rstrip()
    trail = len(text) - len(t)
    if not t:
        return 0
    cut = 0
    for m in re.finditer(r"[.!?…](?=[\s\"')\]]*\s)|\n", t[:-1]):
        cut = m.end()
    return len(t) - cut + trail


def agent_in(win: dict, pane: str | None = None) -> str | None:
    """The agent a terminal window runs in front (in kitty, of `pane`, else of its focused pane),
    "" for none, None when it cannot be told. With a pane, kitty's answer for that pane counts
    before the window's title (a title can name a folder called "claude")."""
    pid = str(win.get("pid") or "")
    sock = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / f"mykitty-{pid}"
    title = grammar.normalise(str(win.get("title") or ""))
    for a in AGENTS if not pane else ():
        if re.search(rf"\b{re.escape(a)}\b", title):
            return a
    if is_kitty(win.get("class", "")) and pid.isdigit() and sock.is_socket() and shutil.which("kitten"):
        doc = _json(["kitten", "@", "--to", f"unix:{sock}", "ls"])
        if isinstance(doc, list):
            for osw in doc:
                for tab in osw.get("tabs") or []:
                    for w in tab.get("windows") or []:
                        if not (str(w.get("id")) == pane if pane else w.get("is_focused")):
                            continue
                        for proc in w.get("foreground_processes") or []:
                            line = " ".join(os.path.basename(str(x)) for x in proc.get("cmdline") or [])
                            for a in AGENTS:
                                if re.search(rf"\b{re.escape(a)}\b", line.lower()):
                                    return a
                        return ""
    if pane:
        return agent_in(win)
    return None


def keys_plan(win: dict, say: str, verb: str, steps: list[dict]) -> dict:
    return {"do": "keys", "address": str(win.get("address") or ""), "class": str(win.get("class") or ""),
            "say": say, "verb": verb, "steps": steps}


def step(mods: list[str], key: str, times: int = 1) -> dict:
    return {"mods": mods, "key": key, "times": times}


def focus_of(win: dict, pane: str) -> str:
    """The agent key (kitty's w<pid>.<window id>) of the pane that had focus at key-down."""
    pid = str(win.get("pid") or "")
    return f"w{pid}.{pane}" if pane.isdigit() and pid.isdigit() else ""


def route(text: str, win: dict, rt: Path | None = None, ad=None, take: str = "", private: bool = False,
          sleep=time.sleep, clock=time.monotonic, card: str | None = None, at: int | None = None) -> dict:
    """What was heard -> exactly one of: did, ask, miss, not, failed (with what the island says).
    `card`: the card up when Do went down ("" none); yes, no and a number answer only that one.
    None (a stand-in for speech, `shuush do say`): the card up now."""
    rt = rt or runtime()
    card = card_id(rt) if card is None else card
    ad = ad or adapter()
    win = win if isinstance(win, dict) else {}
    cls = str(win.get("class") or "")
    addr = str(win.get("address") or "")
    app = friendly(cls)
    heard = "" if private else re.sub(r"\s+", " ", text).strip()[:200]
    pane = _read(rt / "takes" / take / "kitty_pane") if take.isdigit() else ""
    ctx = {"do": sys.modules[__name__], "rt": rt, "ad": ad, "win": win, "take": take, "private": private, "heard": heard,
           "card": card, "at": at, "focus": focus_of(win, pane)}
    stage("route_start")
    for mod in MODULES:
        r = mod.route(text, ctx)
        if r is not None:
            if r.get("result") != "ask":
                dismiss(rt, quiet=True, ask_id=card, at=at)
            return r
    p = grammar.parse(text)
    v = p["verb"]

    if v == "nothing":
        return emit("nothing", take, cls, rt=rt, verb="listen", say="Say a command", hint=list(grammar.HELP[:8]))
    if v == "miss":
        near, how_near = teachable(grammar.normalise(text), win, ad)
        if not private:
            keep_miss(heard, cls, near or p.get("near", ""))
        if near and not private:
            return ask(rt, take, cls, f"Did you mean “{near}”?",
                       [{"do": "teach", "heard": grammar.normalise(text), "means": near, "window": win,
                         "class": cls, "verb": "teach"}], heard, verb="teach")
        return emit("miss", take, cls, rt=rt, verb="miss", heard=heard, near=p.get("near", ""))
    if v == "help":
        k = desktop.kuwai(ad)
        if k.available():
            k.ipc("island", "open", "commands")
        return emit("help", take, cls, rt=rt, verb="help", say="You can say", hint=list(grammar.HELP))
    if v == "cancel":
        return dismiss(rt, ask_id=card, at=at)
    if v == "deny":
        if pending_ask(rt, at):
            return dismiss(rt, ask_id=card, at=at)
        return emit("not", take, cls, rt=rt, verb="deny", say="Nothing to refuse")
    if v == "confirm":
        return confirm(rt, ad, ask_id=card, at=at)
    if v == "pick":
        if pending_ask(rt, at):
            return confirm(rt, ad, int(p["n"]), chosen=True, ask_id=card, at=at)
        return emit("not", take, cls, rt=rt, verb="pick", say="Nothing to choose from")
    dismiss(rt, quiet=True, ask_id=card, at=at)
    if v == "workspace":
        return act({"do": "workspace", "n": p["n"], "say": f"Workspace {p['n']}", "verb": "workspace", "class": cls}, rt, ad, take)
    if v == "agent":
        return act({"do": "agent", "say": "Next agent", "verb": "agent", "class": cls}, rt, ad, take)
    if v == "focus":
        choices, how = match_window(p["name"], ad.windows())
        if not choices:
            return desktop.open_named(p["name"], win, rt, ad, take, heard, private, "focus")
        plans = [{"do": "focus", "address": w["address"], "class": w["class"], "verb": "focus",
                  "say": "Go to " + (friendly(w["class"]) if how == "app" else label(w))} for w in choices]
        if how == "ask":
            return ask(rt, take, cls, "Which one?", plans, heard, [label(w) for w in choices], verb="focus")
        return act(plans[0], rt, ad, take)
    if v == "cycle":
        here = [w for w in ad.windows() if w.get("workspace") == str(win.get("workspace", "")) or not win.get("workspace")]
        here.sort(key=lambda w: (w.get("x", 0), w.get("y", 0), w["address"]))
        if len(here) < 2:
            return emit("not", take, cls, rt=rt, verb="cycle", say="Only one window here")
        idx = next((i for i, w in enumerate(here) if w["address"] == addr), -1)
        w = here[(idx + p["step"]) % len(here)] if idx >= 0 else here[0]
        word = "Next window" if p["step"] > 0 else "Previous window"
        return act({"do": "focus", "address": w["address"], "class": w["class"], "verb": "cycle",
                    "say": f"{word} · {friendly(w['class'])}"}, rt, ad, take)

    if not addr or not ad.valid(addr):
        return emit("not", take, cls, rt=rt, verb=v, say="Not done · no window had focus")
    here = ad.exists(addr)
    if here is False:
        return emit("not", take, cls, rt=rt, verb=v, say="Not done · window closed")
    term = is_terminal(cls)
    if v == "close":
        return ask(rt, take, cls, f"Close {app or 'this window'}?",
                   [{"do": "close", "address": addr, "class": cls, "verb": "close", "say": f"Closed {app or 'the window'}"}],
                   heard, verb="close", voice=True)
    if v == "send":
        last = _read(rt / "current_capture")
        d = rt / "takes" / last
        if last.isdigit() and d.is_dir() and str(rel._take_window(d).get("address") or "") == addr \
                and time.time() - int(last) / 1e9 < WAIT_S and not ended(last, rt) and (_read(rt / "state") == "transcribing" or (d / "shuush_delivery").exists()):
            kind = wait_receipt(last, rt, clock, sleep)
            if kind != "delivered":
                return emit("not", take, cls, rt=rt, verb="send", say="Not sent · nothing typed")
        return act(keys_plan(win, f"Sent · {app}" if app else "Sent", "send", [step([], "Return")]), rt, ad, take)
    if v == "newline":
        n = int(p.get("times") or 1)
        if term and not agent_in(win):
            return emit("not", take, cls, rt=rt, verb="newline", say="Not in this terminal")
        return act(keys_plan(win, "New line" if n == 1 else "New paragraph", "newline", [step(["SHIFT"], "Return", n)]), rt, ad, take)
    if v == "keys":
        c, n = p["chord"], int(p.get("times") or 1)
        name = grammar.chord_name(c)
        say = f"Pressed {name}" + (f" ×{n}" if n > 1 else "")
        plan = keys_plan(win, say, "keys", [step(c["mods"], c["key"], n)])
        combo = ("+".join(c["mods"]) + "+" + c["key"].lower()).lstrip("+")
        if combo in ("ALT+f4", "CTRL+q", "CTRL+SHIFT+q", "CTRL+SHIFT+w"):
            return ask(rt, take, cls, f"Press {name} in {app or 'this window'}?", [plan], heard, verb="keys", voice=True)
        if term and combo in ("CTRL+c", "CTRL+d"):
            agent = agent_in(win)
            if agent != "":
                who = agent.capitalize() if agent else ""
                q = f"Interrupt {who} in {app}?" if who and combo == "CTRL+c" else f"Press {name} in {app or 'the terminal'}?"
                return ask(rt, take, cls, q, [plan], heard, verb="keys", voice=True)
        return act(plan, rt, ad, take)
    if v in ("copy", "paste", "cut", "undo", "redo", "select_all"):
        if term and v in ("cut", "undo", "redo", "select_all"):
            return emit("not", take, cls, rt=rt, verb=v, say="Not in a terminal")
        table = {"copy": ("c", "Copied"), "paste": ("v", "Pasted"), "cut": ("x", "Cut"), "undo": ("z", "Undone"),
                 "redo": ("z", "Redone"), "select_all": ("a", "Selected all")}
        key, say = table[v]
        mods = ["CTRL", "SHIFT"] if (term and v in ("copy", "paste")) or v == "redo" else ["CTRL"]
        return act(keys_plan(win, say, v, [step(mods, key)]), rt, ad, take)
    if v == "scroll":
        to = p["to"]
        if term:
            mods = ["CTRL", "SHIFT"] if is_kitty(cls) else ["SHIFT"]
            steps = {"down": step(mods, "Next"), "up": step(mods, "Prior"),
                     "top": step(mods, "Home"), "bottom": step(mods, "End")}[to]
        else:
            steps = {"down": step([], "Next"), "up": step([], "Prior"),
                     "top": step(["CTRL"], "Home"), "bottom": step(["CTRL"], "End")}[to]
        say = {"down": "Scrolled down", "up": "Scrolled up", "top": "To the top", "bottom": "To the bottom"}[to]
        return act(keys_plan(win, say, "scroll", [steps]), rt, ad, take)
    if v == "delete_word":
        n = int(p.get("times") or 1)
        s = step(["CTRL"], "w", n) if term else step(["CTRL"], "BackSpace", n)
        return act(keys_plan(win, "Deleted a word" if n == 1 else f"Deleted {n} words", "delete_word", [s]), rt, ad, take)
    if v == "delete_line":
        steps = [step(["CTRL"], "u")] if term else [step(["SHIFT"], "Home"), step([], "BackSpace")]
        return act(keys_plan(win, "Deleted the line", "delete_line", steps), rt, ad, take)
    if v == "delete_sentence":
        text_before = before_caret(win) if not private and ad.focused() == addr else None
        n = last_sentence_len(text_before) if text_before else 0
        if not n:
            return emit("not", take, cls, rt=rt, verb="delete_sentence", say="Can’t see the text here")
        return act(keys_plan(win, "Deleted the last sentence", "delete_sentence", [step([], "BackSpace", n)]), rt, ad, take)
    if v == "scratch":
        if private or term or here is not True:
            return emit("not", take, cls, rt=rt, verb="scratch", say="Can’t undo here")
        with _lock(rt, "take-edit.lock"):
            reason = scratch(rt, win, ad)
        return emit("not" if reason else "did", take, cls, rt=rt, verb=v, say=reason or "Removed the last take")
    return emit("miss", take, cls, rt=rt, verb="miss", heard=heard)


def main(argv: list[str]) -> int:
    verb = argv[0] if argv else ""
    if verb == "press":
        return press()
    if verb == "arm" and len(argv) > 1:
        return arm(argv[1])
    if verb == "release":
        r = release()
    elif verb == "tap":
        r = tap()
    elif verb == "send-after" and len(argv) > 1 and argv[1].isdigit():
        r = send_after(argv[1], runtime(), spoken="--spoken" in argv[2:])
    elif verb in ("answer", "confirm"):
        r = confirm(ask_id=argv[1] if len(argv) > 1 else "", option=argv[2] if len(argv) > 2 else None)
    elif verb in ("leave", "dismiss"):
        r = dismiss(ask_id=argv[1] if len(argv) > 1 else "")
    elif verb == "cancel-take":
        r = cancel_take()
    elif verb == "say" and len(argv) > 1:
        ad = adapter()
        r = route(" ".join(argv[1:]), ad.active(), ad=ad)
    elif verb == "teach" and len(argv) == 3:
        ok = desktop.teach(argv[1], argv[2])
        print(f"{grammar.normalise(argv[1])} → {grammar.normalise(argv[2])}" if ok else "not taught", file=sys.stderr)
        return 0 if ok else 1
    elif verb == "list":
        out = command_groups()
        if "--json" in argv[1:]:
            print(json.dumps(out, ensure_ascii=False))
        else:
            for grp in out:
                print(grp["area"])
                for it in grp["items"]:
                    print(f"  {it['say']}  —  {it['does']}")
        return 0
    elif verb == "vocab":
        desktop.write_vocabulary(adapter())
        print(desktop.vocab_path())
        return 0
    else:
        print("usage: shuush do press|release|tap|answer ASK OPTION|leave ASK|say WORDS|teach HEARD MEANS|list [--json]|vocab",
              file=sys.stderr)
        return 2
    return 0 if r.get("result") in ("sent", "waiting", "commands", "did", "ask", "cancelled", "help", "status") else 1


if __name__ == "__main__":
    sys.modules["shuush_do"] = sys.modules[__name__]
    sys.exit(main(sys.argv[1:]))
