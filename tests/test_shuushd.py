"""shuushd and shuush-call (docs/shuushd.md): a step run through the daemon is
byte-identical to the command, and the command runs whenever the daemon cannot
answer. Synthetic text, sandboxes and a private daemon per test; never the
owner's daemon, config or runtime directory."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIBEXEC = ROOT / "libexec"
GATE = LIBEXEC / "voxtype_pp_gate_run.py"
SOURCE = ROOT / "ime/src/bin/shuush-call.rs"
sys.path.insert(0, str(LIBEXEC))
import shuushd  # noqa: E402

MARK = "zebrafinch quokka"   # a word pair that must never reach a log


def _short_dir(prefix: str) -> Path:
    # A socket path has a length limit (108 bytes).
    return Path(tempfile.mkdtemp(prefix=prefix))


@pytest.fixture(scope="session")
def client():
    from conftest import find_rustc, rustc_env  # noqa: PLC0415
    rustc = find_rustc()
    if not rustc:
        pytest.skip("rustc isn't installed: shuush-call can't be built")
    out = _short_dir("sc") / "shuush-call"
    subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=2", "-o", str(out), str(SOURCE)],
                   check=True, capture_output=True, timeout=120, env=rustc_env())
    yield out
    shutil.rmtree(out.parent, ignore_errors=True)


def sandbox(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_RUNTIME_DIR": str(tmp_path / "rt"),
        "LC_ALL": "C.UTF-8",
        "SHUUSH_VOXTYPE_BIN": str(ROOT / "tests/fixtures/fake-voxtype"),
        "SHUUSH_LOCAL_URL": "http://127.0.0.1:9",
    }
    for sub in ("home", "config/voxtype", "state/voxtype", "rt/voxtype"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    env.update(extra)
    return env


class Daemon:
    def __init__(self, env: dict[str, str], libexec: Path = LIBEXEC):
        self.dir = _short_dir("sd")
        self.sock = self.dir / "shuushd.sock"
        self.env = dict(env, SHUUSHD_SOCK=str(self.sock))
        self.libexec = libexec
        self.err = open(self.dir / "stderr", "w+")
        self.proc = subprocess.Popen([sys.executable, "-I", str(libexec / "shuushd.py"), "serve"],
                                     env=self.env, stdout=subprocess.DEVNULL, stderr=self.err)
        self.wait_ready()

    def wait_ready(self, timeout: float = 10.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.sock.exists() and self.status().get("running"):
                return
            if self.proc.poll() is not None:
                raise AssertionError("daemon exited: " + self.stderr())
            time.sleep(0.02)
        raise AssertionError("daemon never answered: " + self.stderr())

    def status(self) -> dict:
        p = subprocess.run([sys.executable, "-I", str(self.libexec / "shuushd.py"), "status"],
                           env=self.env, capture_output=True, text=True, timeout=10)
        return json.loads(p.stdout or "{}")

    def stderr(self) -> str:
        self.err.flush()
        return (self.dir / "stderr").read_text()

    def log(self) -> str:
        p = self.dir / "shuushd.log"
        return p.read_text() if p.exists() else ""

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.err.close()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def daemon(tmp_path):
    started = []

    def start(env=None, libexec=LIBEXEC):
        d = Daemon(env or sandbox(tmp_path), libexec)
        started.append(d)
        return d
    yield start
    for d in started:
        d.stop()


def via_command(env, program, *args, stdin=b""):
    return subprocess.run([sys.executable, "-I", str(program), *args], input=stdin, env=env,
                          capture_output=True, timeout=30)


def via_client(client, env, daemon, program, *args, stdin=b"", **extra):
    e = dict(env, SHUUSHD_SOCK=str(daemon.sock) if daemon else "/nonexistent/shuushd.sock", **extra)
    return subprocess.run([str(client), str(program), *args], input=stdin, env=e, capture_output=True, timeout=30)


def same(a, b):
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)


# ── the table of programs ──────────────────────────────────────────────────

def test_every_entry_is_called_as_its_file_calls_main():
    calls = {"argv": "main(sys.argv)", "args": "main(sys.argv[1:])", "none": "main()"}
    for base, (module, style) in shuushd.ENTRIES.items():
        text = (LIBEXEC / base).read_text()
        if base == "voxtype_pp_gate_run.py":  # no __main__ block: it runs the gate's main at once
            assert "sys.exit(voxtype_pp_gate.main(sys.argv))" in text and style == "argv"
            continue
        block = text.split('if __name__ == "__main__":', 1)[1]
        assert calls[style] in block, base
        assert module == base.removesuffix(".py")


# ── parity ─────────────────────────────────────────────────────────────────

def test_a_step_sees_what_the_command_sees(tmp_path, client, daemon):
    env = sandbox(tmp_path, PROBE_RC="3", PP_X="ünïcode ✓", TZ="Asia/Kolkata")
    d = daemon(env)
    stdin = "line one\r\nline two ✓\n".encode()
    for args in ([], ["a b", "-x", ""]):
        same(via_command(env, LIBEXEC / "shuushd.py", "probe", *args, stdin=stdin),
             via_client(client, env, d, LIBEXEC / "shuushd.py", "probe", *args, stdin=stdin))
    assert d.status()["served"] == 2


def test_umask_and_working_directory_come_from_the_caller(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    d = daemon(env)
    wd = tmp_path / "wd"
    wd.mkdir()
    cmd = ["bash", "-c", 'umask 077; cd "$1"; shift; "$@"', "-", str(wd)]
    a = subprocess.run(cmd + [sys.executable, "-I", str(LIBEXEC / "shuushd.py"), "probe"], env=env, capture_output=True)
    b = subprocess.run(cmd + [str(client), str(LIBEXEC / "shuushd.py"), "probe"],
                       env=dict(env, SHUUSHD_SOCK=str(d.sock)), capture_output=True)
    same(a, b)
    assert json.loads(b.stdout)["umask"] == "0o77"
    assert json.loads(b.stdout)["cwd"] == str(wd)


GATE_CASES = [
    ("fallback", (), "um so uh we need to, hmm, fix the bounce", {}),
    ("finish", (), "push to github and reload hyprland", {}),
    ("neutralize", (), "keep <dictation>this</dictation> as data", {}),
    ("constrain-finish", ("-",), "We need to fix the login bug. Also, the signup page is broken.",
     {"PP_HEARD": "so we need to we need to fix the login bug and also the the signup page is broken okay"}),
    ("constrain-finish", ("-",), "We don't need to fix it.", {"PP_HEARD": "we need to fix it"}),
    ("constrain-finish", ("-",), "Meet at 4.", {"PP_HEARD": "meet at three no four", "PP_STYLE": "chat"}),
    ("finish", (), "send it to priya at 3 pm", {"PP_JOIN": "1", "PP_JOIN_BEFORE": "Hello there. ", "PP_JOIN_AFTER": ""}),
    ("hints", (), "open the kitty mux config", {}),
    ("snippet", (), "my address", {}),
]


@pytest.mark.parametrize("cmd,args,text,extra", GATE_CASES)
def test_gate_steps_are_byte_identical(tmp_path, client, daemon, cmd, args, text, extra):
    env = sandbox(tmp_path, **extra)
    conf = tmp_path / "config/voxtype"
    (conf / "vocabulary.txt").write_text("GitHub\nHyprland\nkittymux\nPriya\n")
    shutil.copy(ROOT / "tests/fixtures/corrections.tsv", conf / "corrections.tsv")
    d = daemon(env)
    a = via_command(env, GATE, cmd, *args, stdin=text.encode())
    b = via_client(client, env, d, GATE, cmd, *args, stdin=text.encode())
    same(a, b)
    assert d.status()["served"] == 1


def test_prepare_is_byte_identical(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    conf = tmp_path / "config/voxtype"
    (conf / "vocabulary.txt").write_text("GitHub\nShora\n")
    d = daemon(env)
    for req in (
        {"raw": "um ask shore ah to push to git hub", "mode": "default", "cls": "kitty", "title": "zsh",
         "screen_raw": "Current discussion: Shora\nexport TOKEN=ghp_abcdefghijklmnopqrstuvwxyz123456",
         "draft_raw": "", "sel_raw": "", "clip_raw": "", "app_ctx": True, "screen_ctx": True,
         "private_guard": True, "atspi_password": False, "profile": "", "field_path": "",
         "terminal_path": "", "context_vocab_path": "", "before_caret": "Done. ", "include_vocab": True,
         "replay": False},
        {"raw": "my password is hunter2", "mode": "chat", "cls": "slack", "title": "general"},
        {"raw": "", "mode": "default"},
    ):
        stdin = json.dumps(req).encode()
        same(via_command(env, GATE, "prepare", stdin=stdin), via_client(client, env, d, GATE, "prepare", stdin=stdin))


def test_cmdfix_is_byte_identical(tmp_path, client, daemon):
    bins = tmp_path / "bin"
    bins.mkdir()
    for name in ("neofetch", "lazygit"):
        (bins / name).write_text("#!/bin/sh\n")
        (bins / name).chmod(0o755)
    env = sandbox(tmp_path, PATH=f"{bins}:/usr/bin:/bin")
    d = daemon(env)
    for text, cls in (("New fetch", "kitty"), ("lazy git", "kitty"), ("lazy git", "firefox"), ("hello there friend", "kitty")):
        same(via_command(env, LIBEXEC / "shuush_cmdfix.py", cls, "zsh", stdin=text.encode()),
             via_client(client, env, d, LIBEXEC / "shuush_cmdfix.py", cls, "zsh", stdin=text.encode()))


def test_a_caller_with_another_home_gets_fresh_imports(tmp_path, client, daemon):
    d = daemon(sandbox(tmp_path / "one"))
    env = sandbox(tmp_path / "two")
    (tmp_path / "two/config/voxtype/vocabulary.txt").write_text("Hyprland\n")
    text = b"reload hyprland now"
    a = via_command(env, GATE, "finish", stdin=text)
    b = via_client(client, env, d, GATE, "finish", stdin=text)
    same(a, b)
    assert b.stdout == b"reload Hyprland now"
    assert d.status()["cold"] == 1


def test_the_vocabulary_is_read_fresh_on_every_step(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    vocab = tmp_path / "config/voxtype/vocabulary.txt"
    vocab.write_text("Hyprland\n")
    d = daemon(env)
    assert via_client(client, env, d, GATE, "finish", stdin=b"open kitty mux").stdout == b"open kitty mux"
    vocab.write_text("Hyprland\nkittymux\n")
    assert via_client(client, env, d, GATE, "finish", stdin=b"open kitty mux").stdout == b"open kittymux"
    (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SMART_JOIN=0\n")
    assert d.status()["restarts"] == 0


# ── the command runs whenever the daemon can't answer ─────────────────────

def test_no_daemon_runs_the_command_with_its_stdin(tmp_path, client):
    env = sandbox(tmp_path)
    big = ("word " * 300000).encode()  # past any pipe buffer
    a = via_command(env, LIBEXEC / "shuushd.py", "probe", stdin=big)
    b = via_client(client, env, None, LIBEXEC / "shuushd.py", "probe", stdin=big)
    same(a, b)


def test_a_stale_socket_file_runs_the_command(tmp_path, client):
    env = sandbox(tmp_path)
    d = _short_dir("st")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(d / "s.sock"))
    s.close()  # the file stays, nobody listens
    b = subprocess.run([str(client), str(GATE), "fallback"], input=b"um hello there", capture_output=True,
                       env=dict(env, SHUUSHD_SOCK=str(d / "s.sock")), timeout=10)
    assert (b.returncode, b.stdout) == (0, b"Hello there")
    assert "connect" in (tmp_path / "rt/shuush/shuushd-miss.log").read_text() if (tmp_path / "rt/shuush").is_dir() else True
    shutil.rmtree(d)


@pytest.mark.parametrize("behaviour", ["no_ack", "ack_then_silence", "miss", "garbage"])
def test_a_daemon_that_misbehaves_costs_at_most_its_deadline(tmp_path, client, behaviour):
    env = sandbox(tmp_path)
    (tmp_path / "rt/shuush").mkdir(parents=True)
    d = _short_dir("bad")
    path = d / "s.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(4)
    held = []

    def serve():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        held.append(conn)
        if behaviour == "no_ack":
            return
        conn.sendall(b"A")
        if behaviour == "miss":
            conn.sendall(shuushd.pack([b"miss", b"0", b"", b"", b"busy"]))
        elif behaviour == "garbage":
            conn.sendall(b"SHD1\xff\xff\xff\xffnope")
    threading.Thread(target=serve, daemon=True).start()
    t0 = time.monotonic()
    b = subprocess.run([str(client), str(GATE), "fallback"], input=b"um hello there", capture_output=True,
                       env=dict(env, SHUUSHD_SOCK=str(path), SHUUSHD_ACK_MS="100", SHUUSHD_TIMEOUT_MS="400"),
                       timeout=20)
    took = time.monotonic() - t0
    assert (b.returncode, b.stdout) == (0, b"Hello there")
    assert took < 3.0
    reasons = (tmp_path / "rt/shuush/shuushd-miss.log").read_text()
    assert {"no_ack": "ack", "ack_then_silence": "timeout", "miss": "busy", "garbage": "timeout"}[behaviour] in reasons
    srv.close()
    for c in held:
        c.close()
    shutil.rmtree(d)


def test_a_program_outside_the_daemons_libexec_runs_as_a_command(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    d = daemon(env)
    copy = tmp_path / "copy"
    shutil.copytree(LIBEXEC, copy, ignore=shutil.ignore_patterns("__pycache__"))
    b = via_client(client, env, d, copy / "voxtype_pp_gate_run.py", "fallback", stdin=b"um hi there")
    assert (b.returncode, b.stdout) == (0, b"Hi there")
    assert d.status()["misses"] == {"program": 1}


def _utf8_locale() -> str | None:
    """A generated UTF-8 locale other than C.UTF-8 (its stdio is strict)."""
    try:
        names = subprocess.run(["locale", "-a"], capture_output=True, text=True, timeout=10).stdout.split()
    except OSError:
        return None
    return next((n for n in names if n.lower().endswith((".utf8", ".utf-8")) and not n.startswith("C.")), None)


def test_another_name_for_a_utf8_locale_is_served_as_the_command_runs(tmp_path, client, daemon):
    # The daemon runs with LC_ALL=C.UTF-8 (as voxtype does); the toggle comes
    # from the compositor with only LANG set: stdio is strict there, not surrogateescape.
    loc = _utf8_locale()
    if not loc:
        pytest.skip("no UTF-8 locale besides C.UTF-8 is generated here")
    env = sandbox(tmp_path)
    d = daemon(env)
    other = {k: v for k, v in env.items() if k != "LC_ALL"}
    other["LANG"] = loc
    stdin = "naïve ✓\n".encode()
    a = via_command(other, LIBEXEC / "shuushd.py", "probe", stdin=stdin)
    same(a, via_client(client, other, d, LIBEXEC / "shuushd.py", "probe", stdin=stdin))
    assert json.loads(a.stdout)["stdin_enc"] == ["utf-8", "strict"]
    also = dict(env, LANG=loc)  # LC_ALL still wins: C.UTF-8 under another LANG
    same(via_command(also, LIBEXEC / "shuushd.py", "probe"), via_client(client, also, d, LIBEXEC / "shuushd.py", "probe"))
    assert d.status()["misses"] == {}
    assert d.status()["served"] == 2


@pytest.mark.parametrize("lc", ["C", "POSIX", "xx_YY.UTF-8"])
def test_a_c_or_unknown_locale_runs_as_a_command(tmp_path, client, daemon, lc):
    # Python coerces those at start (UTF-8 mode): only the command is that.
    env = sandbox(tmp_path)
    d = daemon(env)
    other = dict(env, LC_ALL=lc)
    same(via_command(other, LIBEXEC / "shuushd.py", "probe"), via_client(client, other, d, LIBEXEC / "shuushd.py", "probe"))
    assert d.status()["misses"] == {"locale": 1}


def test_a_failing_step_fails_the_same_way(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    d = daemon(env)
    for args, stdin in ((["constrain-finish", "-"], b"Sure! Here is the cleaned text: we ship it."),
                        (["nonsense"], b""), (["prepare"], b"{not json")):
        a = via_command(dict(env, PP_HEARD="we ship it"), GATE, *args, stdin=stdin)
        b = via_client(client, dict(env, PP_HEARD="we ship it"), d, GATE, *args, stdin=stdin)
        assert (a.returncode, a.stdout) == (b.returncode, b.stdout)
        # A traceback names files; the daemon's names the same ones.
        assert a.stderr.splitlines()[-1:] == b.stderr.splitlines()[-1:]


# ── the service ────────────────────────────────────────────────────────────

def test_socket_and_directory_are_owner_only(daemon):
    tmp_path = _short_dir("own")  # the default socket path, inside a short runtime dir
    env = sandbox(tmp_path)
    env.pop("SHUUSHD_SOCK", None)
    d = Daemon.__new__(Daemon)
    d.dir = tmp_path / "rt/shuush"
    d.sock = d.dir / "shuushd.sock"
    d.env = env
    d.libexec = LIBEXEC
    d.err = open(tmp_path / "stderr", "w+")
    d.proc = subprocess.Popen([sys.executable, "-I", str(LIBEXEC / "shuushd.py"), "serve"], env=env,
                              stdout=subprocess.DEVNULL, stderr=d.err)
    try:
        d.wait_ready()
        assert (d.dir.stat().st_mode & 0o777) == 0o700
        assert (d.sock.stat().st_mode & 0o777) == 0o600
        second = subprocess.run([sys.executable, "-I", str(LIBEXEC / "shuushd.py"), "serve"], env=env,
                                capture_output=True, text=True, timeout=10)
        assert second.returncode != 0 and "already running" in second.stderr
    finally:
        d.proc.terminate()
        d.proc.wait(5)
        d.err.close()
    assert not d.sock.exists()


def test_logs_and_status_hold_counts_only(tmp_path, client, daemon):
    env = sandbox(tmp_path, PP_HEARD=f"we need {MARK} today")
    d = daemon(env)
    via_client(client, env, d, GATE, "constrain-finish", "-", stdin=f"We need {MARK} today.".encode())
    via_client(client, env, d, LIBEXEC / "shuush_cmdfix.py", "kitty", f"{MARK} window", stdin=MARK.encode())
    via_client(client, env, d, GATE, "fallback", stdin=MARK.encode(), PP_X=MARK)
    status = json.dumps(d.status())
    log = d.log()
    assert "constrain-finish" in log and "ms=" in log
    for text in (status, log, d.stderr()):
        assert "zebrafinch" not in text and "quokka" not in text
        assert "kitty" not in text  # a window class is an argument, never logged


def test_an_install_restarts_the_daemon_and_the_take_still_runs(tmp_path, client, daemon):
    libexec = tmp_path / "libexec"
    shutil.copytree(LIBEXEC, libexec, ignore=shutil.ignore_patterns("__pycache__"))
    env = sandbox(tmp_path)
    d = daemon(env, libexec)
    pid = d.status()["pid"]
    assert via_client(client, env, d, libexec / "voxtype_pp_gate_run.py", "fallback", stdin=b"um hi there").stdout == b"Hi there"
    gate = libexec / "voxtype_pp_gate.py"
    gate.write_text(gate.read_text().replace('def fallback_clean(', 'def fallback_clean_was(', 1)
                    + "\n\ndef fallback_clean(text):\n    return 'NEW ' + fallback_clean_was(text)\n")
    b = via_client(client, env, d, libexec / "voxtype_pp_gate_run.py", "fallback", stdin=b"um hi there")
    assert (b.returncode, b.stdout) == (0, b"NEW Hi there")  # served by the command, or by the new code
    d.wait_ready()
    end = time.monotonic() + 10
    while d.status().get("restarts", 0) < 1 and time.monotonic() < end:
        time.sleep(0.05)
    st = d.status()
    assert st["restarts"] == 1 and st["last_restart"] == "install"
    assert st["pid"] == pid == d.proc.pid  # re-exec keeps the pid; systemd sees no exit
    b = via_client(client, env, d, libexec / "voxtype_pp_gate_run.py", "fallback", stdin=b"um hi there")
    assert b.stdout == b"NEW Hi there"
    assert d.status()["served"] >= 1


def test_a_suspend_and_a_hangup_restart_it_cleanly(tmp_path, client, daemon):
    fake = tmp_path / "boottime-offset"
    fake.write_text("0")
    env = sandbox(tmp_path, SHUUSHD_FAKE_SLEEP=str(fake))
    d = daemon(env)
    fake.write_text("30")
    end = time.monotonic() + 10
    while time.monotonic() < end:
        st = d.status()
        if st.get("restarts") == 1:
            break
        time.sleep(0.05)
    assert st["last_restart"] == "suspend"
    assert via_client(client, env, d, GATE, "fallback", stdin=b"um hi").stdout == b"Hi"
    d.proc.send_signal(signal.SIGHUP)
    end = time.monotonic() + 10
    while time.monotonic() < end:
        st = d.status()
        if st.get("restarts") == 2:
            break
        time.sleep(0.05)
    assert st["last_restart"] == "hup"
    assert d.proc.poll() is None


def test_a_hung_step_is_killed_and_the_daemon_keeps_serving(tmp_path, client, daemon, monkeypatch):
    env = sandbox(tmp_path)
    d = daemon(dict(env, SHUUSHD_CHILD_LIMIT_S="1"))
    (tmp_path / "rt/shuush").mkdir()
    # A step that hangs is the daemon's problem, not the take's: the client
    # gives up at its deadline and runs the command; the daemon kills the step.
    t0 = time.monotonic()
    hung = via_client(client, dict(env, PROBE_SLEEP="3"), d, LIBEXEC / "shuushd.py", "probe",
                      SHUUSHD_TIMEOUT_MS="300")
    assert hung.returncode == 0 and b'"argv": ["probe"]' in hung.stdout
    assert via_client(client, env, d, GATE, "fallback", stdin=b"um hi").stdout == b"Hi"
    end = time.monotonic() + 10
    while d.status()["killed"] < 1 and time.monotonic() < end:
        time.sleep(0.1)
    assert d.status()["killed"] == 1
    assert "timeout" in (tmp_path / "rt/shuush/shuushd-miss.log").read_text()
    assert d.proc.poll() is None


@pytest.mark.parametrize("how", ["deadline", "killed"])
def test_a_caller_that_gives_up_ends_its_step_so_the_work_is_done_once(tmp_path, client, daemon, how):
    env = sandbox(tmp_path)
    d = daemon(env)
    (tmp_path / "rt/shuush").mkdir()
    marks = tmp_path / "marks"
    e = dict(env, PROBE_SLEEP="1.5", PROBE_TOUCH=str(marks), SHUUSHD_SOCK=str(d.sock))
    if how == "deadline":
        # The client runs the command at its deadline; the daemon's step ends then, not 60 s later.
        p = subprocess.run([str(client), str(LIBEXEC / "shuushd.py"), "probe"], env=dict(e, SHUUSHD_TIMEOUT_MS="300"),
                           capture_output=True, timeout=30)
        assert p.returncode == 0
        expect = 1
    else:
        # `timeout 0.3 shuush-call ...`, or a cancelled take: nothing runs on.
        p = subprocess.Popen([str(client), str(LIBEXEC / "shuushd.py"), "probe"], env=e,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.4)
        p.terminate()
        p.wait(5)
        expect = 0
    end = time.monotonic() + 5
    while d.status()["killed"] < 1 and time.monotonic() < end:
        time.sleep(0.05)
    assert d.status()["killed"] == 1
    time.sleep(2.0)
    assert (marks.read_text().count("done") if marks.exists() else 0) == expect
    assert d.proc.poll() is None


def test_a_stdin_pipe_left_open_hands_over_to_the_command(tmp_path, client, daemon):
    env = sandbox(tmp_path)
    d = daemon(env)
    (tmp_path / "rt/shuush").mkdir()
    e = dict(env, SHUUSHD_SOCK=str(d.sock))
    # A step that reads stdin gets all of it, even what comes after the deadline.
    p = subprocess.Popen([str(client), str(GATE), "fallback"], env=e, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdin.write(b"um hello ")
    p.stdin.flush()
    time.sleep(0.6)
    p.stdin.write(b"there")
    p.stdin.close()
    out = p.stdout.read()
    assert p.wait(10) == 0
    assert out == via_command(env, GATE, "fallback", stdin=b"um hello there").stdout
    assert "stdin" in (tmp_path / "rt/shuush/shuushd-miss.log").read_text()
    # One that doesn't read it is not held up by a writer that never closes.
    r, w = os.pipe()
    t0 = time.monotonic()
    q = subprocess.run([str(client), str(LIBEXEC / "shuush_caps.py"), "has", "take_identity"], env=e, stdin=r,
                       capture_output=True, timeout=10)
    took = time.monotonic() - t0
    os.close(r)
    os.close(w)
    assert q.returncode == via_command(env, LIBEXEC / "shuush_caps.py", "has", "take_identity").returncode
    assert took < 2.0


# ── the cleanup with the daemon on ─────────────────────────────────────────

def _pp_box(tmp_path, name):
    from test_privacy_delivery import _sandbox_env, _write_exec  # noqa: PLC0415
    base = tmp_path / name
    commands = base / "bin"
    commands.mkdir(parents=True)
    env = _sandbox_env(base, commands)
    for c in ("wpctl", "notify-send", "wl-paste", "niri", "swaymsg", "qs", "kitten"):
        _write_exec(commands / c, "#!/bin/sh\nexit 1\n")
    _write_exec(commands / "hyprctl", '#!/bin/sh\n[ "$1" = activewindow ] && cat "$HOME/window"\n')
    _write_exec(commands / "wl-copy", '#!/bin/sh\ncat > "$HOME/copied"\n')
    win = {"address": "0xa", "pid": 1, "class": "kitty", "title": "zsh"}
    (base / "home/window").write_text(json.dumps(win))
    take = base / "rt/voxtype/takes/7"
    take.mkdir(parents=True)
    (base / "rt/voxtype/current_capture").write_text("7")
    for name, text in (("take_identity", ""), ("target_window", json.dumps(win)), ("target_profile", "default"),
                       ("take_screen_ctx.json", '{"password":false,"private":false,"known":"atspi"}'),
                       ("privacy", "known:atspi")):
        (take / name).write_text(text)
    env["VOXTYPE_TAKE_ID"] = "7"
    return base, env


@pytest.mark.parametrize("answer", ["We need to fix the login bug.", "We don't need anything.", ""])
def test_a_take_through_the_cleanup_is_identical_with_the_daemon(tmp_path, client, answer):
    import http.server
    bodies = []

    class Fake(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
            data = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
            self.send_response(200 if answer else 500)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    results = []
    try:
        for name, on in (("off", "0"), ("on", "1")):
            base, env = _pp_box(tmp_path, name)
            # Both boxes at the same paths would differ only by name; the daemon serves the second.
            (base / "config/voxtype/postprocess.env").write_text(
                f"PP_SCREEN_CONTEXT=0\nPP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY=http://127.0.0.1:{srv.server_port}\n"
                "PP_KEEP_ON_CLIPBOARD=1\nPP_HEDGE_MS=0\nPP_LOCAL_FALLBACK=0\n")
            env.update(PP_DAEMON=on, SHUUSH_CALL=str(client))
            d = Daemon(env) if on == "1" else None
            if d:
                env["SHUUSHD_SOCK"] = str(d.sock)
            try:
                bodies.clear()
                p = subprocess.run([str(LIBEXEC / "voxtype-postprocess.sh")],
                                   input="so we we need to fix the the login bug", capture_output=True,
                                   text=True, env=env, timeout=30)
                served = d.status()["served"] if d else 0
            finally:
                if d:
                    d.stop()
            hist = base / "state/voxtype/history.jsonl"
            end = time.monotonic() + 5
            while not hist.exists() and time.monotonic() < end:
                time.sleep(0.05)
            row = json.loads(hist.read_text().splitlines()[-1]) if hist.exists() else {}
            row = {k: v for k, v in row.items() if k != "history_id" and not re.search(r"(ms|ts|_t0|time|at)$", k)}
            results.append((p.returncode, p.stdout, [json.loads(b)["messages"][-1] for b in bodies],
                            sorted(row.items()), served))
    finally:
        srv.shutdown()
        srv.server_close()
    off, on = results
    assert off[:4] == on[:4]
    assert on[4] >= 2  # prepare and at least one more step ran in the daemon
