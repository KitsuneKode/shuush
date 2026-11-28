#!/usr/bin/env python3
"""shuush do — the Do key (docs/VOICE-FIRST.md, phase 1: send).

    shuush do press      key down: notes when
    shuush do release    key up: under SHUUSH_TAP_MS (300) it is a tap; longer is a hold
    shuush do tap        a tap, without the key

A tap sends: Enter in the window the last take went into, the window captured
at that take's key-down. Enter goes to that window only:

  idle            the last take's window still exists and is still focused:
                  Enter, sent by window (Hyprland's send_shortcut), else nothing
  a take running  (hands-free, or a held key) the take is finished now, and Enter
                  follows once its receipt says it was typed; any other end
                  (cancelled, kept, failed, private) sends nothing
  writing         the same wait, without the stop

A hold is for spoken commands (phase 2); until then it does nothing and says so.

Every press leaves a receipt: $XDG_RUNTIME_DIR/voxtype/do.json (one slot, the
island reads it: {at_ms, result, take_id, class, why}) and a row in
$XDG_STATE_HOME/shuush/do.jsonl (time, result, app class: never text, never a
title). Results: sent, waiting, gone (the window closed), moved (another window
has focus), unsent (the take ended without typing), none (no take yet), failed
(the key could not be sent), commands (a hold).

Adapters: Hyprland (`hyprctl`: clients, activewindow, dispatch send_shortcut);
sway and niri (their IPC for focus, `wtype` for the key, only while the target
has focus); `SHUUSH_DO_ADAPTER=hyprland|sway|niri|key` picks one.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_reliability as rel  # noqa: E402

TAP_MS = 300
WAIT_S = rel.SETTLE_TIMEOUT_S
SETTLE_MS = 150
HYPR_ADDR = re.compile(r"^0x[0-9a-fA-F]{1,16}$")
CON_ID = re.compile(r"^[0-9]{1,12}$")
LIVE = ("recording", "streaming")


def runtime() -> Path:
    return rel.runtime_dir()


def ledger() -> Path:
    return rel.state_dir() / "shuush" / "do.jsonl"


def now_ms() -> int:
    return int(time.time() * 1000)


def _read(p: Path) -> str:
    return rel._read(p)


def emit(result: str, take: str = "", cls: str = "", why: str = "", via: str = "", rt: Path | None = None) -> dict:
    rt = rt or runtime()
    doc = {"at_ms": now_ms(), "result": result, "take_id": take, "class": cls}
    if why:
        doc["why"] = why
    try:
        rt.mkdir(parents=True, exist_ok=True)
        tmp = rt / f"do.json.{os.getpid()}"
        tmp.write_text(json.dumps(doc))
        os.replace(tmp, rt / "do.json")
    except OSError:
        pass
    if result != "waiting":
        row = {"ts": rel._iso(time.time()), "result": result, "app_class": cls}
        if via:
            row["via"] = via
        if why:
            row["why"] = why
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


class Hyprland:
    name = "hyprland"

    def valid(self, addr: str) -> bool:
        return bool(HYPR_ADDR.match(addr or ""))

    def exists(self, addr: str) -> bool | None:
        clients = _json(["hyprctl", "-j", "clients"])
        if not isinstance(clients, list):
            return None
        return any(isinstance(c, dict) and c.get("address") == addr for c in clients)

    def focused(self) -> str | None:
        w = _json(["hyprctl", "-j", "activewindow"])
        return str(w.get("address") or "") if isinstance(w, dict) else None

    def send_enter(self, addr: str) -> tuple[bool, str]:
        lua = 'hl.dsp.send_shortcut({ mods = "", key = "Return", window = "address:%s" })' % addr
        code, out = _run(["hyprctl", "dispatch", lua])
        if code == 0 and out.startswith("ok"):
            return True, "send_shortcut"
        code, out = _run(["hyprctl", "dispatch", "sendshortcut", f",Return,address:{addr}"])
        if code == 0 and out.startswith("ok"):
            return True, "sendshortcut"
        return Key().send_enter(addr)


class Sway:
    name = "sway"

    def valid(self, addr: str) -> bool:
        return bool(CON_ID.match(addr or ""))

    def _tree(self):
        return _json(["swaymsg", "-t", "get_tree"])

    def _walk(self, n):
        if not isinstance(n, dict):
            return
        yield n
        for k in ("nodes", "floating_nodes"):
            for c in n.get(k) or []:
                yield from self._walk(c)

    def exists(self, addr: str) -> bool | None:
        t = self._tree()
        if t is None:
            return None
        return any(str(n.get("id")) == addr and n.get("pid") for n in self._walk(t))

    def focused(self) -> str | None:
        t = self._tree()
        if t is None:
            return None
        for n in self._walk(t):
            if n.get("focused"):
                return str(n.get("id"))
        return ""

    def send_enter(self, addr: str) -> tuple[bool, str]:
        return Key().send_enter(addr)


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


class Key:
    """The typed key: only ever called once the target is known to have focus."""
    name = "key"

    def valid(self, addr: str) -> bool:
        return True

    def exists(self, addr: str) -> bool | None:
        return None

    def focused(self) -> str | None:
        return None

    def send_enter(self, addr: str) -> tuple[bool, str]:
        for cmd in (["wtype", "-k", "Return"], ["ydotool", "key", "28:1", "28:0"]):
            if shutil.which(cmd[0]):
                code, _ = _run(cmd)
                if code == 0:
                    return True, cmd[0]
        return False, ""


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


def send(take: str, rt: Path, ad=None) -> dict:
    """Enter into the take's own window: only if it still exists and still has focus."""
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
    ok, via = ad.send_enter(addr)
    if not ok:
        return emit("failed", take, cls, "the key could not be sent", rt=rt)
    return emit("sent", take, cls, via=via, rt=rt)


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
        kind = rel.CANON.get(str(doc.get("outcome") or ""), "failed") if isinstance(doc, dict) else "failed"
        if kind == "cancelled" and doc.get("delivery_mode") is None and worker(take):
            return ""
        return kind
    return ""


def worker(take: str) -> bool:
    return rel.worker_has(take)


def send_after(take: str, rt: Path, clock=time.monotonic, sleep=time.sleep, wait_s: float = WAIT_S, ad=None) -> dict:
    d = rt / "takes" / take
    try:
        fd = os.open(d / "send_after", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        return {"result": "waiting", "take_id": take}
    except OSError:
        pass
    cls = rel._take_class(d)
    emit("waiting", take, cls, rt=rt)
    end = clock() + wait_s
    kind = ""
    while clock() < end:
        kind = ended(take, rt)
        if kind:
            break
        sleep(0.05)
    if not kind:
        return emit("unsent", take, cls, "the take did not finish", rt=rt)
    if kind != "delivered":
        return emit("unsent", take, cls, kind, rt=rt)
    sleep(int(os.environ.get("SHUUSH_DO_SETTLE_MS", SETTLE_MS) or 0) / 1000)
    return send(take, rt, ad)


def finish_take(rt: Path) -> None:
    """Stop a running take the way the dictation key's second press does."""
    toggle = Path(__file__).with_name("voxtype-toggle.sh")
    _run([str(toggle), "hold"], timeout=5)


def tap(rt: Path | None = None, ad=None, **kw) -> dict:
    rt = rt or runtime()
    take = _read(rt / "current_capture")
    d = rt / "takes" / take
    if not take.isdigit() or not d.is_dir():
        return emit("none", "", "", "no take yet", rt=rt)
    state = _read(rt / "state")
    if state in LIVE:
        if (d / "send_after").exists():
            return {"result": "waiting", "take_id": take}
        finish_take(rt)
        return send_after(take, rt, ad=ad, **kw)
    young = time.time() - int(take) / 1e9 < WAIT_S
    if state == "transcribing" or (young and (d / "shuush_delivery").exists() and not ended(take, rt)):
        return send_after(take, rt, ad=ad, **kw)
    return send(take, rt, ad)


def press(rt: Path | None = None) -> int:
    rt = rt or runtime()
    try:
        rt.mkdir(parents=True, exist_ok=True)
        (rt / "do_down").write_text(str(now_ms()))
    except OSError:
        pass
    return 0


def release(rt: Path | None = None, ad=None) -> dict:
    rt = rt or runtime()
    down = _read(rt / "do_down")
    try:
        (rt / "do_down").unlink()
    except OSError:
        pass
    held = now_ms() - int(down) if down.isdigit() else 0
    tap_ms = int(os.environ.get("SHUUSH_TAP_MS", TAP_MS) or TAP_MS)
    if held >= tap_ms:
        return emit("commands", "", "", rt=rt)
    return tap(rt, ad)


def main(argv: list[str]) -> int:
    verb = argv[0] if argv else ""
    if verb == "press":
        return press()
    if verb == "release":
        r = release()
    elif verb == "tap":
        r = tap()
    else:
        print("usage: shuush do press|release|tap", file=sys.stderr)
        return 2
    return 0 if r.get("result") in ("sent", "waiting", "commands") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
