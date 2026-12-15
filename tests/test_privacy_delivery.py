"""Exercise only disposable captures, fake desktop commands and a loopback provider."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from test_dictation_pass import ROOT, LIBEXEC, _load_module, _sandbox_env, _write_exec


@pytest.fixture
def box(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    env = _sandbox_env(tmp_path, commands)
    fake = commands / "voxtype-fork"
    _write_exec(fake, (ROOT / "tests/fixtures/fake-voxtype").read_text() +
                "\n# Runtime protocol strings: VOXTYPE_TAKE_ID recovered.txt sensitive_field\n")
    env.update(SHUUSH_VOXTYPE_BIN=str(fake), FAKE_SCHEMA=str(ROOT / "tests/fixtures/schema-fork.json"))
    for name in ("wpctl", "notify-send", "wl-paste", "niri", "swaymsg", "qs", "kitten"):
        _write_exec(commands / name, "#!/bin/sh\nexit 1\n")
    _write_exec(commands / "hyprctl", '#!/bin/sh\n[ "$1" = activewindow ] && cat "$HOME/window"\n')
    _write_exec(commands / "wl-copy", '#!/bin/sh\n[ "$*" = "--sensitive --type text/plain" ] || exit 2\ncat > "$HOME/copied"\n')
    _write_exec(commands / "voxtype", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/commands"\n')
    (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": "kitty"}))
    conf = tmp_path / "config/voxtype"
    (conf / "postprocess.env").write_text("PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\n")
    return env


def run(env, script, *args, text=""):
    return subprocess.run([str(script), *args], input=text, capture_output=True, text=True,
                          env=env, timeout=15, check=True)


@pytest.fixture
def cloud():
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"Test the cleanup provider."}}]}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def pp_copy(tmp_path):
    dest = tmp_path / "scripts"
    shutil.copytree(LIBEXEC, dest, ignore=shutil.ignore_patterns("__pycache__"))
    return dest


@pytest.mark.parametrize("failure", ["exit", "partial", "invalid", "no_verdict", "password", "marker", "unprobed_marker"])
def test_private_never_reaches_cloud_or_clipboard(tmp_path, box, cloud, failure):
    scripts = pp_copy(tmp_path)
    rt = tmp_path / "rt/voxtype"
    history = tmp_path / "state/voxtype/history.jsonl"
    url, calls = cloud
    config = tmp_path / "config/voxtype/postprocess.env"
    config.write_text(f"PP_SCREEN_CONTEXT=0\nPP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\nPP_KEEP_ON_CLIPBOARD=1\n")
    # Positive control: the same provider is reachable on this exact script and configuration.
    run(dict(box, PP_NO_HISTORY="1"), scripts / "voxtype-postprocess.sh", text="Test the cleanup provider.")
    assert len(calls) == 1
    calls.clear()
    if failure in ("marker", "unprobed_marker"):
        if failure == "unprobed_marker":
            box["SHUUSH_VOXTYPE_BIN"] = str(tmp_path / "unavailable")
        (rt / "sensitive_field").touch()
    elif failure == "password":
        (scripts / "voxtype_screen_ctx.py").write_text(
            f'import sys, pathlib\nassert "--sensitivity-only" in sys.argv\npathlib.Path({str(tmp_path / "probed")!r}).touch()\n'
            'print(\'{"password":true}\')')
    else:
        code = {"exit": "raise SystemExit(7)", "partial": 'print(\'{"private_why":""}\');raise SystemExit(7)',
                "invalid": 'print("{")', "no_verdict": 'print("{}")'}[failure]
        (scripts / "voxtype_pp_gate_run.py").write_text(
            f"import sys, pathlib\nassert sys.argv[1]=='prepare'\npathlib.Path({str(tmp_path / 'prepared')!r}).touch()\n" + code)
    if failure != "password":
        (scripts / "voxtype_screen_ctx.py").write_text("import json; print(json.dumps(dict(password=False, private=False, known='atspi')))")
    private = "  Raw private words stay here."
    result = run(box, scripts / "voxtype-postprocess.sh", text=private)
    if failure == "password":
        assert (tmp_path / "probed").exists()
    if failure not in ("password", "marker", "unprobed_marker"):
        assert (tmp_path / "prepared").exists()
    assert result.stdout == private
    assert calls == [] and (rt / "pp_private").exists()
    assert not history.exists() and not (tmp_path / "home/copied").exists()
    assert not (rt / "live_text").exists() and not (rt / "pp_final").exists()


@pytest.mark.parametrize("window,private", [("other", False), ("closed", False), ("other", True)])
def test_queued_cleanup_uses_original_target(tmp_path, box, window, private):
    rt = tmp_path / "rt/voxtype"
    win = tmp_path / "home/window"
    if private:
        (rt / "sensitive_field").touch()
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    first = (rt / "take_id").read_text()
    initial = rt / "takes" / first
    (initial / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (initial / "privacy").write_text("known:atspi")
    (initial / "claimed").touch()  # daemon observed the start
    (rt / "sensitive_field").unlink(missing_ok=True)
    (rt / "state").write_text("transcribing")
    for marker in ("pid", "queue_pid"):
        (rt / marker).write_text(str(os.getpid()))
    win.write_text(json.dumps({"address": "0xb", "pid": 2, "class": "slack"}))
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    second = (rt / "take_id").read_text()
    assert first != second
    assert (initial / "target_profile").read_text() == "terminal"
    assert (rt / "takes" / second / "target_profile").read_text() == "chat"
    if window == "closed":
        win.write_text("{}")
    pp_env = dict(box, VOXTYPE_TAKE_ID=first, VOXTYPE_STREAM_OUTPUT="1")
    result = run(pp_env, LIBEXEC / "voxtype-postprocess.sh", text="Example")
    assert result.stdout == "" and not (tmp_path / "home/copied").exists()
    assert (initial / "disposition").read_text().strip() == ("private_not_inserted" if private else "recovered")
    # The queued take is the next take's previous one, though the next is current (#15).
    final = rt / "pp_final"
    if private:
        assert not final.exists()
    else:
        assert final.read_text().split("\n", 1)[1] == "Example"
    assert not (rt / "pp_result").exists() or first not in (rt / "pp_result").read_text()
    recovered = initial / "recovered.txt"
    if private:
        assert not recovered.exists()
        assert not (tmp_path / "state/voxtype/history.jsonl").exists()
    else:
        assert recovered.read_text() == "Example"
        assert recovered.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("private", [False, True])
def test_a_take_the_fork_takes_to_its_window_is_passed_on_after_a_focus_change(tmp_path, box, private):
    """[output] take_window: the fork marked the take; focus moved during the
    cleanup. The text goes to the daemon (which visits the take's window),
    nothing is kept as recovered and nothing is copied. A private take is
    still never passed on."""
    rt = tmp_path / "rt/voxtype"
    win = tmp_path / "home/window"
    if private:
        (rt / "sensitive_field").touch()
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    take = (rt / "take_id").read_text()
    d = rt / "takes" / take
    (d / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (d / "privacy").write_text("known:atspi")
    (d / "claimed").touch()
    (d / "take_window").write_text("1")
    (rt / "sensitive_field").unlink(missing_ok=True)
    win.write_text(json.dumps({"address": "0xb", "pid": 2, "class": "slack"}))
    result = run(dict(box, VOXTYPE_TAKE_ID=take), LIBEXEC / "voxtype-postprocess.sh", text="Example")
    assert not (tmp_path / "home/copied").exists()
    assert not (d / "recovered.txt").exists()
    if private:
        assert result.stdout == ""
        assert (d / "disposition").read_text().strip() == "private_not_inserted"
    else:
        assert result.stdout.strip() == "Example"
        assert not (d / "disposition").exists()


@pytest.mark.parametrize("marker", ["panel", "target_field", "kitty_pane"])
def test_same_window_but_lost_destination_is_kept_even_with_take_window(tmp_path, box, marker):
    rt = tmp_path / "rt/voxtype"
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    take = (rt / "take_id").read_text()
    d = rt / "takes" / take
    (d / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (d / "privacy").write_text("known:atspi")
    (d / "take_window").touch()
    if marker == "panel":
        (rt.parent / "kuwai").mkdir()
        (rt.parent / "kuwai/keys").write_text("panel")
    else:
        (d / marker).write_text("9")
    result = run(dict(box, VOXTYPE_TAKE_ID=take, SHUUSH_NO_ATSPI="1"),
                 LIBEXEC / "voxtype-postprocess.sh", text="Example")
    assert result.stdout == "" and not (tmp_path / "home/copied").exists()
    assert (d / "disposition").read_text().strip() == "recovered"
    assert (d / "recovered.txt").read_text() == "Example"


def test_recovery_respects_late_privacy_and_preserves_newlines(tmp_path, box):
    rt = tmp_path / "rt/voxtype"
    take = "123456789"
    d = rt / "takes" / take
    d.mkdir(parents=True)
    (rt / "current_capture").write_text(take)
    (d / "shuush_delivery").touch()
    (d / "disposition").write_text("failed")
    (d / "recovered.txt").write_text("Two lines.\n\n")
    run(box, ROOT / "bin/shuush", "recover")
    clip = tmp_path / "home/copied"
    assert clip.read_text() == "Two lines.\n\n"
    clip.write_text("untouched")
    state = tmp_path / "state/shuush"
    state.mkdir(exist_ok=True)
    (state / "outcomes.jsonl").write_text(json.dumps({"take_id": take, "private": True}) + "\n")
    for args in ([], ["1"], ["0"], [take]):
        with pytest.raises(subprocess.CalledProcessError):
            run(box, ROOT / "bin/shuush", "recover", *args)
        assert clip.read_text() == "untouched"


def test_bring_back_and_studio_see_late_recovery(tmp_path, box, monkeypatch):
    studio = _load_module("studio_recovery", LIBEXEC / "voxtype-studio.py")
    rt = tmp_path / "rt/voxtype"
    folder = rt / "takes/123"
    folder.mkdir(parents=True)
    (rt / "take_id").write_text("123")
    (folder / "recovered.txt").write_text("words from the daemon")
    (folder / "disposition").write_text("recovered")
    for key, val in box.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setattr(studio, "HISTORY", tmp_path / "state/voxtype/history.jsonl")
    monkeypatch.setattr(studio, "RT", rt)
    row, = studio.load_history()
    assert (row["take_id"], row["outcome"], row["clean"]) == ("123", "recovered", "words from the daemon")
    result = run(box, ROOT / "bin/shuush", "recover")
    assert result.stdout == "" and result.stderr == ""
    assert (tmp_path / "home/copied").read_text() == row["clean"]
    (folder / "pp_private").touch()
    assert studio.load_history() == []


def test_delivery_metrics_require_matching_receipts(tmp_path):
    from voxtype_delivery import OUTCOMES, receipt

    studio = _load_module("studio_outcomes", LIBEXEC / "voxtype-studio.py")
    rows = [{"via": "groq"}]
    for outcome in OUTCOMES:
        (tmp_path / "outcome.json").write_text(json.dumps({"take_id": "123", "outcome": outcome}))
        assert receipt(tmp_path, "456") == ""
        assert receipt(tmp_path, "123") == outcome
        rows.append({"outcome": outcome, "via": "passthrough"})
    assert studio.compute_insights(rows)["success_pct"] == pytest.approx(100 / 6)
    assert studio.compute_insights([{"via": "groq"}])["delivery_rate"] == "—"


def test_review_append_waits_for_studio_rewrite(tmp_path, box, monkeypatch):
    import voxtype_storage as storage

    studio = _load_module("studio_race", LIBEXEC / "voxtype-studio.py")
    hist = tmp_path / "state/voxtype/history.jsonl"
    original = {"ts": "one", "raw": "one"}
    hist.write_text(json.dumps(original) + "\n")
    writer = None
    write = storage.atomic_write

    def append_during_replace(path, content):
        nonlocal writer
        writer = subprocess.Popen([sys.executable, str(LIBEXEC / "voxtype-review.py")],
                                  env=dict(box, RV_RAW="two", RV_CLEAN="Two", RV_TS="two"))
        time.sleep(.15)
        assert writer.poll() is None
        write(path, content)

    monkeypatch.setattr(storage, "atomic_write", append_during_replace)
    assert studio.update_history_entry(hist, original, "One")
    assert writer.wait(timeout=5) == 0
    assert [row["clean"] for row in map(json.loads, hist.read_text().splitlines())] == ["One", "Two"]


def test_correction_writers_and_studio_undo(tmp_path, box, monkeypatch):
    import voxtype_learn as learn

    tsv = tmp_path / "config/voxtype/corrections.tsv"
    monkeypatch.setattr(learn, "TSV", tsv)
    undo = {}
    assert learn.remember("webar", "Waybar", "user", undo) is None
    code = 'import voxtype_learn as l; assert l.remember("hyperlane","Hyprland","user") is None'
    workers = [subprocess.Popen([sys.executable, "-c", code], cwd=LIBEXEC, env=box) for _ in range(14)]
    assert all(p.wait(timeout=8) == 0 for p in workers)
    learn.undo_corrections(undo)
    assert learn.load() == {"hyperlane": ["Hyprland", "user", 14]}


@pytest.mark.skipif(shutil.which("qs") is None, reason="Quickshell not installed")
@pytest.mark.parametrize("private,kind,take,check,label", [
    (True, "private_not_inserted", "11", False, "Private · not typed"),
    (False, "delivered", "11", True, ""),
    (False, "delivered", "12", False, ""),
    (False, "clipboard_only", "11", False, "Copied · paste it"),
    (False, "recovered", "11", False, "Kept · the window changed"),
    ("late", "failed", "11", False, "Couldn’t write that out"),
    (False, "cancelled", "11", False, "Cancelled · nothing typed"),
])
def test_hud_private_words_and_terminal_check(tmp_path, box, private, kind, take, check, label):
    rt = tmp_path / "rt/voxtype"
    (rt / "take_id").write_text("11")
    if private is True:
        (rt / "sensitive_field").touch()
    _write_exec(tmp_path / "bin/shuush", '#!/bin/sh\necho \'{"caps":{"sensitive_field":true,"take_identity":true}}\'')
    (tmp_path / "KitsuneHud.qml").symlink_to(ROOT / "osd/kitsune-hud/KitsuneHud.qml")
    (tmp_path / "pill.mjs").symlink_to(ROOT / "osd/kitsune-hud/pill.mjs")
    # Exercise the actual component (including zero-length marker reads and exit animation)
    # in an offscreen Qt process with a private runtime and no surface, input, or audio.
    (tmp_path / "shell.qml").write_text("""
import QtQuick
import Quickshell
import Quickshell.Io
ShellRoot {
    KitsuneHud { id: hud; width: 800; height: 600 }
    FileView { id: outcome; path: Quickshell.env("XDG_RUNTIME_DIR") + "/voxtype/outcome.json"; printErrors: false }
    FileView { id: marker; path: Quickshell.env("XDG_RUNTIME_DIR") + "/voxtype/sensitive_field"; printErrors: false }
    Timer {
        interval: 250; running: true; repeat: true; property int phase: 0
        onTriggered: {
            if (phase === 0) {
                hud.daemonState = "recording";
                hud.shownText = "synthetic preview"; hud.wordsOk = true;
            } else if (phase === 1) {
                if (Quickshell.env("LATE") === "1") marker.setText("1");
            } else if (phase === 2) {
                console.log("WORDS=" + hud.hasText);
                outcome.setText(JSON.stringify({take_id: Quickshell.env("RESULT_ID"), at_ms: Date.now(),
                    outcome: Quickshell.env("RESULT_KIND")}));
                hud.daemonState = "idle";
            } else {
                console.log("RECEIPT=" + JSON.stringify([hud.confirmed, hud.terminalLabel || hud.noteLine]));
                Qt.quit();
            }
            phase++;
        }
    }
}
""")
    (rt / "pp_result").write_text(f"{int(time.time() * 1000)} groq 11")
    env = dict(box, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", RESULT_ID=take, RESULT_KIND=kind, LATE="1" if private == "late" else "0")
    res = subprocess.run([shutil.which("qs"), "-p", str(tmp_path / "shell.qml")], env=env,
                         capture_output=True, text=True, timeout=8)
    log = res.stdout + res.stderr
    assert "WORDS=" + str(not private).lower() in log, log
    assert "RECEIPT=" + json.dumps([check, label], ensure_ascii=False, separators=(",", ":")) in log, log


def test_same_target_returns_text_and_studio_records_daemon_result(tmp_path, box):
    rt = tmp_path / "rt/voxtype"
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    take = (rt / "take_id").read_text()
    (rt / "takes" / take / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (rt / "takes" / take / "privacy").write_text("known:atspi")
    result = run(dict(box, VOXTYPE_TAKE_ID=take), LIBEXEC / "voxtype-postprocess.sh", text="Hello")
    assert result.stdout == "Hello"
    (rt / "outcome.json").write_text(json.dumps({"take_id": take, "outcome": "clipboard_only"}))
    hist = tmp_path / "state/voxtype/history.jsonl"
    end = time.monotonic() + 4
    while not hist.exists() and time.monotonic() < end:
        time.sleep(.02)
    row = json.loads(hist.read_text())
    assert (row["take_id"], row["mode"], row["outcome"]) == (take, "terminal", "clipboard_only")


def test_the_dictation_is_copied_only_after_the_daemon_delivered_it(tmp_path, box):
    """The daemon's paste owns the clipboard (copy, paste, restore) until its
    output is done; Shuush's own copy waits for that, never racing it."""
    rt = tmp_path / "rt/voxtype"
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        "PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=1\nPP_ORDER=offline\n")
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    take = (rt / "take_id").read_text()
    d = rt / "takes" / take
    (d / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (d / "privacy").write_text("known:atspi")
    (d / "claimed").touch()
    (rt / "state").write_text("transcribing")
    result = run(dict(box, VOXTYPE_TAKE_ID=take), LIBEXEC / "voxtype-postprocess.sh", text="Use the example.")
    assert result.stdout == "Use the example."
    copied = tmp_path / "home/copied"
    time.sleep(0.4)
    assert not copied.exists()          # still delivering
    (rt / "state").write_text("idle")
    deadline = time.monotonic() + 3
    while not copied.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert copied.read_text() == "Use the example."


@pytest.mark.parametrize("on_clipboard,copies", [
    ("Use the example.", False),
    ("It's the example.", False),
    ("something the owner copied", True),
])
def test_a_paste_that_left_the_take_on_the_clipboard_is_not_copied_over(tmp_path, box, on_clipboard, copies):
    """Silent paste loss (2026-12-15): the daemon went idle once the paste key
    was sent, Shuush then copied the take again, and an app still reading the
    paste got an empty one. A paste leaves the take on the clipboard (quotes
    made straight), so nothing is copied over it; typed text is still kept."""
    rt = tmp_path / "rt/voxtype"
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        "PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=1\nPP_ORDER=offline\n")
    (tmp_path / "home/clipboard").write_text(on_clipboard)
    _write_exec(Path(box["PATH"].split(":")[0]) / "wl-paste",
                '#!/bin/sh\n[ "$*" = "--no-newline --type text/plain" ] || exit 2\ncat "$HOME/clipboard"\n')
    run(box, LIBEXEC / "voxtype-toggle.sh", "hold")
    take = (rt / "take_id").read_text()
    d = rt / "takes" / take
    (d / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (d / "privacy").write_text("known:atspi")
    (d / "claimed").touch()
    (rt / "state").write_text("transcribing")
    text = "It\u2019s the example." if on_clipboard.startswith("It") else "Use the example."
    result = run(dict(box, VOXTYPE_TAKE_ID=take), LIBEXEC / "voxtype-postprocess.sh", text=text)
    assert result.stdout == text
    (rt / "state").write_text("idle")
    copied = tmp_path / "home/copied"
    deadline = time.monotonic() + (3 if copies else 1.5)
    while not copied.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert copied.exists() == copies
    if copies:
        assert copied.read_text() == text


@pytest.mark.parametrize("provider", ["groq", "local", "offline"])
@pytest.mark.parametrize("profile", ["default", "terminal"])
def test_spoken_punctuation_reaches_cleanup_and_delivery(tmp_path, box, cloud, provider, profile):
    """The daemon's spoken_punctuation is off on purpose; Shuush turns the words
    into marks before any provider sees the take, and the offline path too."""
    url, calls = cloud
    # This tests formatting, not the live field probe or its 350 ms deadline.
    (tmp_path / "rt/voxtype/take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f"PP_ORDER={provider}\nPP_GROQ_PROXY={url}\nPP_LOCAL_URL={url}\nPP_STREAM=0\n"
        "PP_SCREEN_CONTEXT=0\nPP_TERMINAL_COMMANDS=0\n")
    raw = "Check the trial period comma open a new tab comma and try again period"
    result = run(box, LIBEXEC / "voxtype-postprocess.sh", profile, text=raw)
    want = "Check the trial period, open a new tab, and try again."
    assert result.stdout == want
    if provider != "offline":
        assert len(calls) == 1
        req = json.loads(calls[0])
        if "messages" in req:
            assert f"<dictation>{want}</dictation>" in req["messages"][-1]["content"]
        else:
            assert f"\n{want}<|im_end|>" in req["prompt"]
    else:
        assert not calls
