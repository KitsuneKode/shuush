"""A press and its release: the release always acts on its own start, and the
recorder starts before any context is read. Fake desktop commands only."""
import json
import subprocess
import time

import pytest

from test_dictation_pass import LIBEXEC, _write_exec
from test_privacy_delivery import box, run  # noqa: F401  (fixtures)

TOGGLE = LIBEXEC / "voxtype-toggle.sh"


def _slow_start(tmp_path, seconds):
    """A recorder whose `record start` takes a while to be submitted (a queued
    daemon waiting for the last take to hand off, a loaded machine)."""
    _write_exec(tmp_path / "bin/voxtype",
                f'#!/bin/sh\n[ "$2" = start ] && sleep {seconds}\nprintf "%s\\n" "$*" >> "$HOME/commands"\n')


def _commands(tmp_path):
    path = tmp_path / "home/commands"
    return path.read_text().splitlines() if path.exists() else []


def _press_then_release(box, tmp_path, after_s):
    down = subprocess.Popen([str(TOGGLE), "hold"], env=box)
    try:
        time.sleep(after_s)
        run(box, TOGGLE, "release")
        assert down.wait(timeout=5) == 0
    finally:
        if down.poll() is None:
            down.kill()
            down.wait()


def test_a_50_ms_tap_during_a_slow_start_arms_a_second_tap(tmp_path, box):
    """The release runs while the press is still starting: it waits for the
    start and measures the 50 ms tap from the key events."""
    _slow_start(tmp_path, 0.3)
    _press_then_release(box, tmp_path, 0.05)
    rt = tmp_path / "rt/voxtype"
    assert _commands(tmp_path) == ["record start --profile terminal"]
    assert (rt / "tap_pending").exists() and not (rt / "handsfree").exists()
    assert not (rt / "hold_start").exists()


def test_a_short_hold_during_a_slow_start_stops_its_own_take(tmp_path, box):
    """A 350 ms hold whose release comes before `record start`: the stop is
    sent after the start, for the same take, and nothing is left recording."""
    (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SCREEN_CONTEXT=0\nPP_RELEASE_TAIL_MS=0\n")
    _slow_start(tmp_path, 0.6)
    _press_then_release(box, tmp_path, 0.35)
    rt = tmp_path / "rt/voxtype"
    assert _commands(tmp_path) == ["record start --profile terminal", "record stop"]
    assert not (rt / "handsfree").exists()


@pytest.mark.parametrize("released_after_ms,starts", [(80, True), (900, False)])
def test_a_release_that_ran_before_its_press(tmp_path, box, released_after_ms, starts):
    """The compositor spawned the release before the press got to run: the
    press reads `released` and either arms a second tap or starts nothing."""
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True, exist_ok=True)
    pressed = time.time_ns() // 1_000_000
    (rt / "released").write_text(f"{pressed + released_after_ms}\n")
    run(box, TOGGLE, "hold")
    assert _commands(tmp_path) == (["record start --profile terminal"] if starts else [])
    assert (rt / "tap_pending").exists() == starts and not (rt / "handsfree").exists()
    assert not (rt / "released").exists() and not (rt / "hold_start").exists()


def test_a_stale_release_does_not_touch_a_new_press(tmp_path, box):
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "released").write_text(f"{time.time_ns() // 1_000_000 - 5000}\n")
    run(box, TOGGLE, "hold")
    assert _commands(tmp_path) == ["record start --profile terminal"]
    assert not (rt / "handsfree").exists() and (rt / "hold_start").exists()


def first_tap(tmp_path, box):
    rt = tmp_path / "rt/voxtype"
    _write_exec(tmp_path / "bin/voxtype",
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/commands"\n'
                'case "$2" in start) echo recording;; *) echo idle;; esac > "$XDG_RUNTIME_DIR/voxtype/state"\n')
    _press_then_release(box, tmp_path, 0.05)
    assert (rt / "tap_pending").exists() and not (rt / "handsfree").exists()
    return rt, (rt / "current_capture").read_text()


def test_double_tap_keeps_the_original_recording_and_a_tap_finishes_once(tmp_path, box):
    rt, take = first_tap(tmp_path, box)
    run(box, TOGGLE, "hold")
    run(box, TOGGLE, "release")
    time.sleep(0.45)
    assert (rt / "handsfree").exists() and not (rt / "tap_pending").exists()
    assert (rt / "current_capture").read_text() == take
    assert _commands(tmp_path) == ["record start --profile terminal"]
    run(box, TOGGLE, "hold")
    run(box, TOGGLE, "release")
    assert _commands(tmp_path) == ["record start --profile terminal", "record stop"]
    assert not any((rt / f).exists() for f in ("handsfree", "hold_start", "hold_ignore_release", "tap_pending"))


@pytest.mark.parametrize("change", ["none", "superseded", "command", "ended", "finish"])
def test_lone_tap_expires_only_its_own_recording(tmp_path, box, change):
    rt, take = first_tap(tmp_path, box)
    if change == "superseded":
        (rt / "current_capture").write_text("456")
    elif change == "command":
        (rt / "do_take").touch()
    elif change == "ended":
        (rt / "takes" / take / "disposition").write_text("cancelled")
    elif change == "finish":
        run(box, TOGGLE, "finish", take)
    time.sleep(0.6)
    assert not (rt / "handsfree").exists() and not (rt / "tap_pending").exists()
    end = {"none": ["record cancel"], "finish": ["record stop"]}.get(change, [])
    assert _commands(tmp_path) == ["record start --profile terminal", *end]


def test_holding_the_second_press_is_still_push_to_talk(tmp_path, box):
    rt, take = first_tap(tmp_path, box)
    run(box, TOGGLE, "hold")
    run(box, TOGGLE, "hold")  # repeated down without a release
    time.sleep(0.36)
    run(box, TOGGLE, "release")
    assert (rt / "current_capture").read_text() == take
    assert not (rt / "handsfree").exists()
    assert _commands(tmp_path) == ["record start --profile terminal", "record stop"]


def test_the_recorder_starts_before_context_is_read(tmp_path, box):
    """Slow field, screen, shell and vocabulary helpers never hold up the start."""
    scripts = tmp_path / "scripts"
    import shutil
    shutil.copytree(LIBEXEC, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    log = tmp_path / "home/events.log"
    (scripts / "voxtype_screen_ctx.py").write_text(
        f"import time, json\ntime.sleep(0.4)\nopen({str(log)!r}, 'a').write('%d probe\\n' % time.time_ns())\n"
        "print(json.dumps({'password': False, 'private': False, 'known': 'atspi'}))\n")
    (scripts / "shuush_take_vocab.py").write_text(
        f"import time\ntime.sleep(0.4)\nopen({str(log)!r}, 'a').write('%d vocab\\n' % time.time_ns())\n")
    _write_exec(tmp_path / "bin/voxtype", f'#!/bin/sh\necho "$(date +%s%N) $*" >> "{log}"\n')
    (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": "zen", "title": "Docs"}))
    (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SCREEN_CONTEXT=1\n")
    began = time.time_ns()
    run(box, scripts / "voxtype-toggle.sh", "hold")
    returned = time.time_ns()
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / (rt / "current_capture").read_text()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (take / "context_done").exists():
        time.sleep(0.02)
    time.sleep(0.5)
    events = [line.split(" ", 1) for line in log.read_text().splitlines()]
    started = next(int(t) for t, what in events if what.startswith("record start"))
    probed = next(int(t) for t, what in events if what == "probe")
    vocab = next(int(t) for t, what in events if what == "vocab")
    assert started < probed and started < vocab
    # The press returns as soon as the start is submitted, not after the probe.
    assert (returned - began) / 1e6 < 400
    assert 0 <= int((take / "start_ms").read_text()) < 400
    assert (take / "privacy").read_text() == "known:atspi"


def test_focus_that_moved_before_the_probe_reads_nothing(tmp_path, box):
    """The context belongs to the window focused at the press."""
    scripts = tmp_path / "scripts"
    import shutil
    shutil.copytree(LIBEXEC, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "voxtype_screen_ctx.py").write_text(
        "import json\nprint(json.dumps({'password': False, 'private': False, 'known': 'atspi'}))\n")
    _write_exec(tmp_path / "bin/hyprctl",
                '#!/bin/sh\n[ "$1" = activewindow ] || exit 1\n'
                'if [ -e "$HOME/asked" ]; then echo \'{"address":"0xb","pid":2,"class":"other"}\'; exit; fi\n'
                'touch "$HOME/asked"; cat "$HOME/window"\n')
    (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SCREEN_CONTEXT=1\n")
    run(box, scripts / "voxtype-toggle.sh", "hold")
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / (rt / "current_capture").read_text()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (take / "privacy").read_text() == "pending":
        time.sleep(0.02)
    assert (take / "privacy").read_text() == "unknown:focus moved"
    assert json.loads((take / "target_window").read_text())["address"] == "0xa"
    assert not (take / "take_screen_ctx.json").exists()
