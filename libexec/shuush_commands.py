#!/usr/bin/env python3
"""shuush commands — the owner's own F10 commands, recorded once, for measuring the Do key.

    shuush commands record [--only ID,ID] [--category C] [--again] [--recorder pw-record|parecord|arecord]
                           [--device DEV]
    shuush commands list [--json]      what is recorded, by category (counts, no words)
    shuush commands transcribe         fill in what the recogniser hears, for clips that have none yet
    shuush commands forget             delete every recording and transcript (asks first)
    shuush commands path               where they are kept
    shuush commands prompts [--json]   the prompts, and what each one means

Each prompt names a desktop command ("Go to workspace 3 on the laptop screen"); say it the
way you would say it to F10, not as written. A few prompts ask for something that is not a
command (chatter, a negation, a question): those must do nothing.

Kept only on this computer, never synced, contributed or sent anywhere, under
$XDG_DATA_HOME/shuush/commands/ (folders 0700, files 0600): set.jsonl (one row a
prompt: what it means, the clip's file, what the recogniser heard) and audio/<id>.wav.
Recording starts only after you type "yes" to the consent question; `forget` removes it
all. tests/eval/f10_owner.py replays the set through recognition and the router.

What the recogniser heard comes from the voxtype daemon's warm model
(`$XDG_RUNTIME_DIR/voxtype/transcribe.sock`), asked only while it is idle; a clip it
could not hear yet is filled in later by `transcribe`.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import wave
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

VERSION = 1
CONSENT = """These recordings are your voice saying desktop commands.

  · Kept only here: {root}
  · Never synced, contributed or sent anywhere by shuush
  · Used only by tests/eval/f10_owner.py, on this computer
  · `shuush commands forget` deletes all of it

Type yes to record: """


def root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "shuush" / "commands"


def _private_dir(p: Path) -> None:
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p, 0o700)


def _write_private(p: Path, text: str) -> None:
    tmp = p.with_name(f".{p.name}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)


def _step(action: str, **args) -> dict:
    return {"action": action, "args": args}


def prompts(apps: list[tuple[str, str]] | None = None) -> list[dict]:
    """The prompts: id, category (single, multi, none, undo), what to say, and what it means as plan.v1 steps.
    `apps`: (spoken name, desktop id) of apps installed here, five or more (a default set otherwise)."""
    apps = apps or [("Chrome", "google-chrome"), ("T3", "t3code"), ("the terminal", "kitty"),
                    ("WhatsApp", "com.rtosta.zapzap"), ("Obsidian", "obsidian"), ("Telegram", "org.telegram.desktop"),
                    ("Firefox", "firefox"), ("Files", "org.kde.dolphin")]
    out: list[dict] = []

    def add(cat, say, steps=None, expect=None):
        out.append({"id": f"{cat[0]}{len(out) + 1:03d}", "category": cat, "say": say,
                    "expect": expect if expect is not None else {"steps": steps}})

    for n in range(1, 11):
        add("single", f"Go to workspace {n}", [_step("workspace.go", workspace=n)])
    for m, word in ((1, "monitor 1"), (2, "monitor 2")):
        add("single", f"Focus {word}", [_step("monitor.focus", monitor=m)])
    add("single", "Focus the laptop screen", [_step("monitor.focus", monitor="laptop")])
    add("single", "Focus the big screen", [_step("monitor.focus", monitor="external")])
    for m in (1, 2):
        for n in (1, 2, 3, 4):
            add("single", f"Go to workspace {n} on monitor {m}", [_step("workspace.go", workspace=n, monitor=m)])
    for n in (1, 2, 3):
        add("single", f"Go to workspace {n} on the laptop screen", [_step("workspace.go", workspace=n, monitor="laptop")])
        add("single", f"Go to workspace {n} on the big screen", [_step("workspace.go", workspace=n, monitor="external")])
    for m, n in ((2, 6), (2, 8), (1, 5), (2, 10)):
        add("single", f"Go to workspace {n} on monitor {m}", [_step("workspace.go", workspace=n, monitor=m)])
    add("single", "Go back to the previous workspace", [_step("workspace.back")])
    for name, app in apps[:8]:
        add("single", f"Open {name}", [_step("app.open", app=app)])
    for name, app in apps[:6]:
        add("single", f"Bring up {name} (switch to it, or open it)", [_step("app.focus_or_open", app=app)])
    for name, app in apps[:4]:
        add("single", f"Focus the {name} window (only if it is open)", [_step("window.focus", window={"app": app})])
    for n, m in ((2, 1), (4, 2), (1, "laptop")):
        where = "the laptop screen" if m == "laptop" else f"monitor {m}"
        add("single", f"Move this window to workspace {n} on {where}",
            [_step("window.move_to_workspace", window="$origin.window", workspace=n, monitor=m)])
    for n in (2, 3, 5):
        add("single", f"Move this window to workspace {n}", [_step("window.move_to_workspace", window="$origin.window", workspace=n)])
    add("single", "Move this window to the laptop screen", [_step("window.move_to_monitor", window="$origin.window", monitor="laptop")])
    add("single", "Move this window to monitor 2", [_step("window.move_to_monitor", window="$origin.window", monitor=2)])
    add("single", "Make this window fullscreen", [_step("window.fullscreen", window="$origin.window", state="on")])
    add("single", "Leave fullscreen", [_step("window.fullscreen", window="focused", state="off")])
    add("single", "Float this window", [_step("window.float", window="$origin.window", state="on")])
    add("single", "Center this window", [_step("window.center", window="$origin.window")])
    for word, panel in (("the launcher", "launcher"), ("settings", "settings"), ("the calendar", "calendar"),
                        ("notifications", "notifications"), ("the controls", "controls"), ("the sound panel", "sound"),
                        ("the clipboard", "clipboard"), ("the agents panel", "agents"), ("the power menu", "power"),
                        ("themes", "theme"), ("updates", "updates"), ("the media panel", "media"),
                        ("the usage panel", "usage")):
        add("single", f"Open {word}", [_step("panel.open", panel=panel)])
    add("single", "Close the panel", [_step("panel.close")])
    add("single", "Show the keyboard shortcuts", [_step("panel.open", panel="settings", page="shortcuts")])
    add("single", "Lock the screen", [_step("session.lock")])
    for lvl in (10, 20, 30, 50, 70):
        add("single", f"Set the volume to {lvl} percent", [_step("volume.set", level=lvl)])
    add("single", "Volume up", [_step("volume.step", delta=10)])
    add("single", "Volume down", [_step("volume.step", delta=-10)])
    add("single", "Mute the sound", [_step("volume.mute", state="on")])
    add("single", "Unmute the sound", [_step("volume.mute", state="off")])
    add("single", "Pause the music", [_step("media.control", command="pause")])
    add("single", "Play the music", [_step("media.control", command="play")])
    add("single", "Next song", [_step("media.control", command="next")])
    add("single", "Previous song", [_step("media.control", command="previous")])
    add("single", "Come back to where you were", [_step("origin.return")])

    chrome, t3, term = apps[0], apps[1], apps[2]
    multi = [
        (f"Go to monitor 1 workspace 1, open {chrome[0]} and come back here",
         [_step("workspace.go", workspace=1, monitor=1), _step("app.open", app=chrome[1]), _step("origin.return")]),
        (f"Monitor 2 workspace 3, open {term[0]}, come back",
         [_step("workspace.go", workspace=3, monitor=2), _step("app.open", app=term[1]), _step("origin.return")]),
        (f"Open {chrome[0]} on workspace 3", [_step("workspace.go", workspace=3), _step("app.open", app=chrome[1])]),
        (f"Open {term[0]} on workspace 2 on the laptop",
         [_step("workspace.go", workspace=2, monitor="laptop"), _step("app.open", app=term[1])]),
        (f"Open {t3[0]} on the big screen", [_step("monitor.focus", monitor="external"), _step("app.open", app=t3[1])]),
        ("Go to workspace 4, then come back", [_step("workspace.go", workspace=4), _step("origin.return")]),
        ("Workspace 2 on the laptop, then workspace 1 on the big screen",
         [_step("workspace.go", workspace=2, monitor="laptop"), _step("workspace.go", workspace=1, monitor="external")]),
        (f"Open {term[0]} and move it to workspace 3",
         [_step("app.open", app=term[1]), _step("window.move_to_workspace", window="$last.window", workspace=3)]),
        ("Move this to workspace 4 and come back", [_step("window.move_to_workspace", window="$origin.window", workspace=4),
                                                    _step("origin.return")]),
        ("Set the volume to 30 and pause the music", [_step("volume.set", level=30), _step("media.control", command="pause")]),
        ("Mute the sound and lock the screen", [_step("volume.mute", state="on"), _step("session.lock")]),
        (f"Bring up {t3[0]}, then go back", [_step("app.focus_or_open", app=t3[1]), _step("origin.return")]),
        ("Go to workspace 5, open the calendar", [_step("workspace.go", workspace=5), _step("panel.open", panel="calendar")]),
        (f"Focus monitor 2 and open {chrome[0]}", [_step("monitor.focus", monitor=2), _step("app.open", app=chrome[1])]),
        (f"Workspace 1, open {apps[3][0]}, then come back here",
         [_step("workspace.go", workspace=1), _step("app.open", app=apps[3][1]), _step("origin.return")]),
        ("Make this fullscreen and mute the sound", [_step("window.fullscreen", window="$origin.window", state="on"),
                                                    _step("volume.mute", state="on")]),
        (f"Go to the laptop screen, open {apps[4][0]}", [_step("monitor.focus", monitor="laptop"), _step("app.open", app=apps[4][1])]),
        ("Workspace 3 on monitor 2, workspace 2 on monitor 1, come back",
         [_step("workspace.go", workspace=3, monitor=2), _step("workspace.go", workspace=2, monitor=1), _step("origin.return")]),
        ("Next song and volume up", [_step("media.control", command="next"), _step("volume.step", delta=10)]),
        ("Workspace 2, then workspace 3, then come back",
         [_step("workspace.go", workspace=2), _step("workspace.go", workspace=3), _step("origin.return")]),
        (f"Bring up {chrome[0]} on monitor 2", [_step("monitor.focus", monitor=2), _step("app.focus_or_open", app=chrome[1])]),
        (f"Open {apps[5][0]} and make it fullscreen",
         [_step("app.open", app=apps[5][1]), _step("window.fullscreen", window="$last.window", state="on")]),
        ("Move this to the laptop screen and come back",
         [_step("window.move_to_monitor", window="$origin.window", monitor="laptop"), _step("origin.return")]),
        ("Float this and center it", [_step("window.float", window="$origin.window", state="on"),
                                      _step("window.center", window="$origin.window")]),
        ("Go to workspace 1 on the laptop, open the launcher",
         [_step("workspace.go", workspace=1, monitor="laptop"), _step("panel.open", panel="launcher")]),
        ("Pause the music, set the volume to 20, lock the screen",
         [_step("media.control", command="pause"), _step("volume.set", level=20), _step("session.lock")]),
        (f"Monitor 1, open {t3[0]}, then back here",
         [_step("monitor.focus", monitor=1), _step("app.open", app=t3[1]), _step("origin.return")]),
        (f"Open {term[0]} on monitor 2 workspace 4 and come back",
         [_step("workspace.go", workspace=4, monitor=2), _step("app.open", app=term[1]), _step("origin.return")]),
        ("Go to the big screen, workspace 2", [_step("workspace.go", workspace=2, monitor="external")]),
        (f"Open {chrome[0]} on workspace 3 and {term[0]} on workspace 2",
         [_step("workspace.go", workspace=3), _step("app.open", app=chrome[1]), _step("workspace.go", workspace=2),
          _step("app.open", app=term[1])]),
    ]
    for say, steps in multi:
        add("multi", say, steps)
    for say, steps in multi[:3]:
        add("multi", say + " (again, in other words)", steps)
    for n in (2, 3):
        add("single", f"Go to workspace {n} (again, in other words)", [_step("workspace.go", workspace=n)])
    add("single", "Focus monitor 1 (again, in other words)", [_step("monitor.focus", monitor=1)])
    for name, app in apps[:3]:
        add("single", f"Open {name} (again, in other words)", [_step("app.open", app=app)])
    add("single", "Come back to where you were (again, in other words)", [_step("origin.return")])
    for say in ("Say something to yourself that isn't a command",
                "Don't open Chrome (say it as a negation)", "Ask which workspace you're on",
                "Say a sentence you'd dictate, like a reminder", "Say “never mind”",
                "Start a command and stop halfway", "Say “I'll open that later”",
                "Say “not now”", "Say “hmm, let me think”", "Read out a window's title",
                "Tell someone in the room you'll be a minute", "Say “wait, no”", "Ask whether Chrome is open",
                "Say “don't go to workspace two”", "Say the name of a monitor without a command"):
        add("none", say, expect="none")
    add("undo", "Undo that (after a command)", expect="undo")
    add("undo", "Put it back (after a command)", expect="undo")
    add("undo", "Undo the last command", expect="undo")
    return out


def installed_apps() -> list[tuple[str, str]] | None:
    """(spoken name, desktop id) for the prompts, from kuwai's catalog when it is here (a read, nothing changes)."""
    b = os.environ.get("SHUUSH_KUWAI_BIN") or shutil.which("kuwai")
    if not b:
        return None
    try:
        p = subprocess.run([b, "act", "catalog", "--principal", "owner-voice", "--max-tier", "1"], capture_output=True,
                           text=True, timeout=5, stdin=subprocess.DEVNULL)
        doc = json.loads(p.stdout or "null")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    have = set()
    for a in (doc or {}).get("actions") or []:
        if a.get("id") == "app.open":
            have = set(((a.get("args") or {}).get("properties") or {}).get("app", {}).get("enum") or [])
    pick = [("Chrome", "google-chrome"), ("T3", "t3code"), ("the terminal", "kitty"), ("WhatsApp", "com.rtosta.zapzap"),
            ("Obsidian", "obsidian"), ("Telegram", "org.telegram.desktop"), ("Firefox", "firefox"),
            ("Files", "org.kde.dolphin"), ("Zen", "zen"), ("Zed", "dev.zed.Zed"), ("Discord", "vesktop")]
    got = [x for x in pick if x[1] in have]
    return got if len(got) >= 5 else None


def load(path: Path | None = None) -> list[dict]:
    p = path or root() / "set.jsonl"
    rows = []
    with contextlib.suppress(OSError):
        for ln in p.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                r = json.loads(ln)
                if isinstance(r, dict) and r.get("id"):
                    rows.append(r)
    return rows


def save(rows: list[dict]) -> None:
    _private_dir(root())
    _write_private(root() / "set.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def recorder(preferred: str | None = None) -> tuple[str, list[str]]:
    for name in ([preferred] if preferred else ["pw-record", "parecord", "arecord"]):
        exe = shutil.which(name or "")
        if not exe:
            continue
        if name == "pw-record":
            return name, [exe, "--format=s16", "--rate=16000", "--channels=1"]
        if name == "parecord":
            return name, [exe, "--file-format=wav", "--format=s16le", "--rate=16000", "--channels=1"]
        if name == "arecord":
            return name, [exe, "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav"]
    raise RuntimeError("No audio recorder found (pw-record, parecord or arecord)")


def duration(wav_path: Path) -> float:
    try:
        with wave.open(str(wav_path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (OSError, wave.Error, EOFError):
        return 0.0


def hear(wav_path: Path) -> str | None:
    """What the daemon's warm model hears in the clip, or None (no daemon, or it is busy)."""
    rt = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voxtype"
    sock = Path(os.environ.get("SHUUSH_TRANSCRIBE_SOCK") or rt / "transcribe.sock")
    if not sock.exists():
        return None
    try:
        import shuush_sound_clips as clips
        doc = clips.ask_daemon(wav_path, sock, 8.0)
    except Exception:
        return None
    if isinstance(doc, dict):
        text = doc.get("text") or " ".join(str(w.get("word") or w.get("text") or "") for w in doc.get("words") or [])
        return str(text).strip() or None
    return str(doc).strip() or None if isinstance(doc, str) else None


def consented() -> bool:
    try:
        return json.loads((root() / "consent.json").read_text()).get("v") == VERSION
    except (OSError, ValueError):
        return False


def ask_consent(inp=input) -> bool:
    if consented():
        return True
    if inp(CONSENT.format(root=root())).strip().lower() != "yes":
        print("Nothing recorded.")
        return False
    _private_dir(root())
    _write_private(root() / "consent.json", json.dumps({"v": VERSION, "at": datetime.datetime.now().isoformat(timespec="seconds")}))
    _write_private(root() / "README", "Your own F10 commands for tests/eval/f10_owner.py. Local only; shuush never syncs or "
                   "sends them. `shuush commands forget` deletes them.\n")
    return True


def cmd_record(args, inp=input, rec=None) -> int:
    if not ask_consent(inp):
        return 1
    old_umask = os.umask(0o077)
    try:
        name, base = rec or recorder(args.recorder)
        if args.device:
            base = base + {"pw-record": ["--target", args.device], "parecord": ["--device", args.device],
                           "arecord": ["-D", args.device]}.get(name, [])
        audio = root() / "audio"
        _private_dir(audio)
        have = {r["id"]: r for r in load()}
        todo = prompts(installed_apps())
        if args.category:
            todo = [p for p in todo if p["category"] in args.category]
        if args.only:
            want = {x.strip() for x in args.only.split(",") if x.strip()}
            todo = [p for p in todo if p["id"] in want]
        if not args.again:
            todo = [p for p in todo if p["id"] not in have]
        if not todo:
            print("Every prompt is recorded (--again records them over).")
            return 0
        session = datetime.datetime.now().strftime("%Y%m%d-%H%M")
        print(f"{len(todo)} prompts. Say each the way you'd say it to F10, not as written.")
        print("Enter starts, Enter stops (right after your last word, as you'd let go of F10); s skips, q stops.\n")
        for i, p in enumerate(todo, 1):
            while True:
                print(f"[{i}/{len(todo)}] {p['category']}: {p['say']}")
                c = inp("  Enter to record (s skip, q stop): ").strip().lower()
                if c == "q":
                    return 0
                if c == "s":
                    break
                wav = audio / f"{p['id']}.wav"
                proc = subprocess.Popen([*base, str(wav)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
                try:
                    inp("  ● recording, Enter to stop: ")
                finally:
                    with contextlib.suppress(OSError):
                        proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                with contextlib.suppress(OSError):
                    os.chmod(wav, 0o600)
                dur = duration(wav)
                if dur < 0.2:
                    print("  Too short; again.")
                    wav.unlink(missing_ok=True)
                    continue
                heard = hear(wav)
                shown = f" · heard “{heard}”" if heard else " · not heard yet (shuush commands transcribe)"
                v = inp(f"  {dur:.1f} s{shown}. Enter keeps, r again, s skips: ").strip().lower()
                if v == "r":
                    wav.unlink(missing_ok=True)
                    continue
                if v == "s":
                    wav.unlink(missing_ok=True)
                    break
                have[p["id"]] = dict(p, audio=f"audio/{wav.name}", heard=heard, heard_via="daemon" if heard else None,
                                     dur_s=round(dur, 2), session=session,
                                     recorded_at=datetime.datetime.now().isoformat(timespec="seconds"))
                save(list(have.values()))
                break
        print(f"Kept {len(have)} in {root()}.")
        return 0
    finally:
        os.umask(old_umask)


def cmd_transcribe(args) -> int:
    rows = load()
    n = 0
    for r in rows:
        if r.get("heard") or not r.get("audio"):
            continue
        h = hear(root() / r["audio"])
        if h:
            r["heard"], r["heard_via"] = h, "daemon"
            n += 1
    if n:
        save(rows)
    left = sum(1 for r in rows if r.get("audio") and not r.get("heard"))
    print(f"Heard {n}; {left} still without words" + (" (the daemon is busy or not running)" if left else ""))
    return 0


def cmd_list(args) -> int:
    rows = load()
    by: dict[str, int] = {}
    for r in rows:
        by[r.get("category", "?")] = by.get(r.get("category", "?"), 0) + 1
    doc = {"path": str(root()), "recorded": len(rows), "by_category": by,
           "heard": sum(1 for r in rows if r.get("heard")), "prompts": len(prompts())}
    if args.json:
        print(json.dumps(doc))
    else:
        print(f"{doc['recorded']} of {doc['prompts']} recorded ({doc['heard']} heard) in {doc['path']}")
        for k, v in sorted(by.items()):
            print(f"  {k}: {v}")
    return 0


def cmd_forget(args, inp=input) -> int:
    if not root().exists():
        print("Nothing kept.")
        return 0
    if inp(f"Delete every recording in {root()}? Type yes: ").strip().lower() != "yes":
        print("Kept.")
        return 1
    shutil.rmtree(root())
    print("Deleted.")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush commands", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--only")
    r.add_argument("--category", action="append", choices=("single", "multi", "none", "undo"))
    r.add_argument("--again", action="store_true")
    r.add_argument("--recorder", choices=("pw-record", "parecord", "arecord"))
    r.add_argument("--device")
    sub.add_parser("transcribe")
    ls = sub.add_parser("list")
    ls.add_argument("--json", action="store_true")
    sub.add_parser("forget")
    sub.add_parser("path")
    pr = sub.add_parser("prompts")
    pr.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "record":
        return cmd_record(args)
    if args.cmd == "transcribe":
        return cmd_transcribe(args)
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "forget":
        return cmd_forget(args)
    if args.cmd == "path":
        print(root())
        return 0
    ps = prompts()
    if args.json:
        print(json.dumps(ps, ensure_ascii=False))
    else:
        for p in ps:
            print(f"{p['id']}  {p['category']:<6}  {p['say']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
