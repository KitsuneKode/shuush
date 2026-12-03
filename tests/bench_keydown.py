#!/usr/bin/env python3
"""Key-down -> `voxtype record start`: how long a press waits for the recorder.

Runs the toggle in a throwaway box. Real jq, wpctl (read only) and Python;
the compositor is asked a read-only question (`hyprctl version`) for a real
round trip, then answers with a synthetic window. voxtype, the field probe,
kitty and the clipboard are fakes: nothing records, nothing reads the desktop.

    python3 tests/bench_keydown.py [--libexec DIR] [-n 30] [--daemon]

--daemon runs the toggle's Python steps through shuushd (PP_DAEMON=1, a
daemon started from the box's copy of libexec, and shuush-call built here).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def box(tmp: Path, libexec: Path) -> tuple[dict, Path]:
    home, rt, conf, shims = tmp / "home", tmp / "rt/voxtype", tmp / "config/voxtype", tmp / "bin"
    for d in (home, rt, conf, shims):
        d.mkdir(parents=True)
    scripts = tmp / "scripts"
    shutil.copytree(libexec, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    # A field probe as slow as a typical AT-SPI answer.
    (scripts / "voxtype_screen_ctx.py").write_text(
        "import json, time\ntime.sleep(0.25)\n"
        "print(json.dumps({'password': False, 'private': False, 'known': 'atspi', 'draft': '', 'screen': ''}))\n")
    (home / "window").write_text(json.dumps({"address": "0xa", "class": "writing-app", "title": "Notes", "pid": 1}))
    (conf / "config.toml").write_text(
        f'[profiles.default.vocabulary]\nterms_file = "{rt / "terminal-vocabulary.json"}"\n')
    (conf / "postprocess.env").write_text("PP_SCREEN_CONTEXT=1\nPP_RELEASE_TAIL_MS=0\n")
    (conf / "vocabulary.txt").write_text("".join(f"SyntheticTerm{i}\n" for i in range(68)))
    real_hyprctl = shutil.which("hyprctl")
    probe = f'"{real_hyprctl}" version -j >/dev/null 2>&1\n' if real_hyprctl else ""
    _exec(shims / "hyprctl", '#!/bin/sh\n[ "$1" = activewindow ] || exit 0\n' + probe + 'cat "$HOME/window"\n')
    _exec(shims / "voxtype", '#!/bin/sh\necho "$(date +%s%N) $*" >> "$HOME/calls"\n')
    for name in ("qs", "notify-send", "wl-paste", "kitten", "niri", "swaymsg", "wl-copy"):
        _exec(shims / name, "#!/bin/sh\nexit 1\n")
    env = {
        "HOME": str(home), "XDG_RUNTIME_DIR": str(rt.parent), "XDG_CONFIG_HOME": str(conf.parent),
        "XDG_STATE_HOME": str(tmp / "state"), "XDG_CACHE_HOME": str(tmp / "cache"),
        "PATH": f"{shims}:/usr/local/bin:/usr/bin:/bin", "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "SHUUSH_VOXTYPE_BIN": str(ROOT / "tests/fixtures/fake-voxtype"),
        "FAKE_SCHEMA": str(ROOT / "tests/fixtures/schema-fork.json"),
    }
    if "WAYLAND_DISPLAY" in os.environ:  # wpctl needs the session's PipeWire
        env["PIPEWIRE_RUNTIME_DIR"] = os.environ.get("XDG_RUNTIME_DIR", "")
    return env, scripts


def press(env: dict, scripts: Path, tmp: Path) -> float:
    calls = tmp / "home/calls"
    calls.unlink(missing_ok=True)
    rt = tmp / "rt/voxtype"
    for name in ("hold_start", "released", "start_requested"):
        (rt / name).unlink(missing_ok=True)
    (rt / "state").write_text("idle")
    began = time.time_ns()
    subprocess.run([str(scripts / "voxtype-toggle.sh"), "hold"], env=env, timeout=10,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        rows = calls.read_text().splitlines() if calls.exists() else []
        start = next((int(r.split()[0]) for r in rows if " record start" in r), None)
        if start is not None:
            time.sleep(0.6)  # let the background context settle before the next press
            return (start - began) / 1e6
        time.sleep(0.005)
    raise RuntimeError("record start never ran")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--libexec", type=Path, default=ROOT / "libexec")
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--daemon", action="store_true", help="PP_DAEMON=1 with a daemon of its own")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="shuush-keydown-") as d:
        tmp = Path(d)
        env, scripts = box(tmp, a.libexec)
        daemon = None
        if a.daemon:
            # ${SCRIPT_DIR%/*}/bin/shuush-call is the box's bin: where the toggle looks for it.
            rustc = shutil.which("rustc") or str(Path.home() / ".cargo/bin/rustc")
            subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=2", "-o", str(tmp / "bin/shuush-call"),
                            str(ROOT / "ime/src/bin/shuush-call.rs")], check=True, timeout=120)
            env.update(SHUUSHD_SOCK=str(tmp / "d.sock"))
            daemon = subprocess.Popen([sys.executable, "-I", str(scripts / "shuushd.py"), "serve"], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 10
            while not (tmp / "d.sock").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            env["PP_DAEMON"] = "1"
        try:
            press(env, scripts, tmp)  # caches warm (capabilities, Python bytecode)
            ms = sorted(press(env, scripts, tmp) for _ in range(a.n))
        finally:
            if daemon:
                daemon.terminate()
                daemon.wait(10)
    p90 = ms[min(len(ms) - 1, int(len(ms) * 0.9))]
    print(json.dumps({"libexec": str(a.libexec), "daemon": a.daemon, "n": len(ms), "p50_ms": round(statistics.median(ms), 1),
                      "p90_ms": round(p90, 1), "max_ms": round(ms[-1], 1)}))


if __name__ == "__main__":
    main()
