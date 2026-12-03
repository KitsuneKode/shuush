"""SHUUSH_TEST_DAEMON=1 runs the suite with the cleanup's Python steps going
through shuushd (docs/shuushd.md): one daemon for the session, started from
this checkout, and every sandboxed command a test starts gets PP_DAEMON=1.
A test's own HOME differs from the daemon's, so each step imports its modules
again in its child: this checks that the daemon changes no outcome, not its
speed. Without the variable nothing here does anything."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def rustc_env() -> dict[str, str]:
    """rustup's shim finds its toolchains from HOME, which install.sh's checks
    replace with a throwaway one: point it at the real ones."""
    import pwd
    home = pwd.getpwuid(os.getuid()).pw_dir
    env = dict(os.environ)
    env.setdefault("RUSTUP_HOME", os.path.join(home, ".rustup"))
    env.setdefault("CARGO_HOME", os.path.join(home, ".cargo"))
    return env


def find_rustc() -> str | None:
    import pwd
    return shutil.which("rustc") or next(
        (p for p in [os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".cargo/bin/rustc")] if os.access(p, os.X_OK)), None)


_ROUTE = {"on": True}


@pytest.fixture(autouse=True)
def _not_for_the_daemons_own_tests(request):
    # tests/test_shuushd.py compares command and daemon itself, with daemons of its own.
    _ROUTE["on"] = request.module.__name__.rsplit(".", 1)[-1] != "test_shuushd"
    yield
    _ROUTE["on"] = True


@pytest.fixture(scope="session", autouse=True)
def _shuushd_for_the_suite():
    if os.environ.get("SHUUSH_TEST_DAEMON") != "1":
        yield
        return
    rustc = find_rustc()
    assert rustc, "SHUUSH_TEST_DAEMON=1 needs rustc to build shuush-call"
    box = Path(tempfile.mkdtemp(prefix="sdt"))
    client = box / "shuush-call"
    subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=2", "-o", str(client),
                    str(ROOT / "ime/src/bin/shuush-call.rs")], check=True, capture_output=True, timeout=120,
                   env=rustc_env())
    sock = box / "d.sock"
    (box / "home").mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(box / "home"), "LC_ALL": "C.UTF-8", "SHUUSHD_SOCK": str(sock),
           "XDG_RUNTIME_DIR": str(box)}
    err = open(box / "stderr", "w")
    proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "libexec/shuushd.py"), "serve"], env=env,
                            stdout=subprocess.DEVNULL, stderr=err)
    end = time.monotonic() + 10
    while not sock.exists() and time.monotonic() < end:
        time.sleep(0.02)
    real_init = subprocess.Popen.__init__

    def init(self, args, *a, **kw):
        e = kw.get("env")
        if _ROUTE["on"] and isinstance(e, dict) and "XDG_RUNTIME_DIR" in e and "PP_DAEMON" not in e and "SHUUSHD_SOCK" not in e:
            kw["env"] = dict(e, PP_DAEMON="1", SHUUSH_CALL=str(client), SHUUSHD_SOCK=str(sock))
        real_init(self, args, *a, **kw)

    subprocess.Popen.__init__ = init
    try:
        yield
    finally:
        subprocess.Popen.__init__ = real_init
        st = subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuushd.py"), "status"], env=env,
                            capture_output=True, text=True, timeout=10).stdout
        out = os.environ.get("SHUUSH_TEST_DAEMON_REPORT")
        if out:
            Path(out).write_text(st)
        try:
            data = json.loads(st)
            print(f"\nshuushd: served {data.get('served')} steps ({data.get('cold')} cold), misses {data.get('misses')}")
        except ValueError:
            pass
        proc.send_signal(signal.SIGTERM)
        proc.wait(10)
        err.close()
        shutil.rmtree(box, ignore_errors=True)
