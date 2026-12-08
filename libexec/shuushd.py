#!/usr/bin/env python3
"""shuushd: the cleanup's Python steps in one warm process (docs/shuushd.md).

Every take used to start Python several times on the way to the field
(`prepare`, `constrain-finish`, `finish`, `cmdfix`, ...), each one paying the
interpreter's start and the imports again (~60 ms each, more under load).
shuushd imports those modules once and runs each step in a child forked from
the warm process, so a step costs a fork and its own work.

A step runs exactly as `python3 -I PROGRAM ARGS` would: the same `main`, the
caller's argv, environment, working directory, umask, stdin, stdout and
stderr (as bytes) and exit status. The child is thrown away afterwards, so
nothing from one take is held for the next, and anything a step reads (the
vocabulary, postprocess.env, styles.toml) is read fresh, as the command does.

    shuushd.py serve      the service (shuushd.service)
    shuushd.py status     counts as JSON (served, misses, ms per step); never text
    shuushd.py doctor     `shuush doctor`'s line
    shuushd.py probe      what a step sees (for the parity tests)

The client is `shuush-call PROGRAM ARGS...` (ime/src/bin/shuush-call.rs).
It runs `python3 -I PROGRAM ARGS` itself whenever the daemon is missing,
slow, stale or answers with a miss, so the daemon is never required.

Socket: $XDG_RUNTIME_DIR/shuush/shuushd.sock (directory 0700, socket 0600),
same uid only (SO_PEERCRED). Logs carry counts only: the step's name, its
time, byte counts and exit status, never its text or arguments.
"""
from __future__ import annotations

import collections.abc
import fcntl
import gc
import io
import json
import os
import select
import signal
import socket
import struct
import sys
import time

LIBEXEC = os.path.dirname(os.path.realpath(__file__))
if LIBEXEC not in sys.path:
    sys.path.insert(0, LIBEXEC)

MAGIC = b"SHD1"
MAX_REQUEST = 32 << 20
# A step ends by SIGALRM after CHILD_LIMIT_S, or after the caller's own
# deadline (SHUUSHD_TIMEOUT_MS) plus 2 s when that is longer: by then the
# client has run the command itself. HARD_LIMIT_S is the parent's backstop.
CHILD_LIMIT_S = float(os.environ.get("SHUUSHD_CHILD_LIMIT_S") or 60)
HARD_LIMIT_S = 900.0
MAX_CHILDREN = 32
SUSPEND_JUMP_S = 2.0      # BOOTTIME ran ahead of MONOTONIC: the machine slept
LOG_MAX = 262144

# The programs the daemon runs, as each file's `if __name__ == "__main__":`
# block calls its main: "argv" = main(sys.argv), "args" = main(sys.argv[1:]),
# "none" = main(). tests/test_shuushd.py checks this against the files.
ENTRIES = {
    "voxtype_pp_gate_run.py": ("voxtype_pp_gate", "argv"),
    "voxtype_pp_gate.py": ("voxtype_pp_gate", "argv"),
    "shuush_cmdfix.py": ("shuush_cmdfix", "argv"),
    "shuush_timing.py": ("shuush_timing", "args"),
    "shuush_caps.py": ("shuush_caps", "args"),
    "shuush_spoken_send.py": ("shuush_spoken_send", "args"),
    "shuush_local_prime.py": ("shuush_local_prime", "none"),
    "shuush_providers.py": ("shuush_providers", "args"),
    "shuush_reliability.py": ("shuush_reliability", "args"),
    "shuush_take_vocab.py": ("shuush_take_vocab", "none"),
    "shuush_shell_ctx.py": ("shuush_shell_ctx", "argv"),
    "shuush_speed.py": ("shuush_speed", "argv"),
    "shuushd.py": ("shuushd", "args"),
}

# Read at import by some module (and so fixed in the warm process): a caller
# with other values gets its modules imported again in its own child.
ALWAYS_IMPORT_KEYS = {"HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
                      "XDG_CACHE_HOME", "VOXTYPE_SNIPPETS"}
# Python chose its stdio and file encodings from these at start. A caller
# with other values is served when its LC_CTYPE has the daemon's codeset and
# is not C or POSIX (the child sets it, and picks stdio's error handler, as
# Python's start would: stdio_errors); otherwise its command runs.
LOCALE_KEYS = ("LC_ALL", "LC_CTYPE", "LANG")
# Locales whose stdio uses surrogateescape (CPython's coercion targets).
COERCION_TARGETS = ("C.UTF-8", "C.utf8", "UTF-8")


def runtime_dir() -> str:
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def socket_path() -> str:
    return os.environ.get("SHUUSHD_SOCK") or os.path.join(runtime_dir(), "shuush", "shuushd.sock")


# ── wire format ────────────────────────────────────────────────────────────
# A frame is MAGIC, a u32 length, then that many bytes: a u32 count of items,
# each a u32 length and its bytes. The daemon sends b"A" as soon as it has
# accepted (the client's short deadline), then one reply frame.

def pack(items: list[bytes]) -> bytes:
    body = struct.pack(">I", len(items)) + b"".join(struct.pack(">I", len(i)) + i for i in items)
    return MAGIC + struct.pack(">I", len(body)) + body


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise EOFError("short read")
        buf += chunk
    return bytes(buf)


def unpack_from(conn: socket.socket) -> list[bytes]:
    head = _recv_exact(conn, 8)
    if head[:4] != MAGIC:
        raise ValueError("bad magic")
    (size,) = struct.unpack(">I", head[4:])
    if size > MAX_REQUEST:
        raise ValueError("too large")
    body = _recv_exact(conn, size)
    (count,) = struct.unpack(">I", body[:4])
    items, at = [], 4
    for _ in range(count):
        (n,) = struct.unpack(">I", body[at:at + 4])
        at += 4
        items.append(body[at:at + n])
        at += n
    if at != len(body):
        raise ValueError("trailing bytes")
    return items


# Programs whose first argument is a subcommand ("prepare", "mark"); the
# others take a window class or a path first, which is never logged.
SUBCOMMANDS = {"voxtype_pp_gate_run.py", "voxtype_pp_gate.py", "shuush_timing.py", "shuush_caps.py",
               "shuush_spoken_send.py", "shuush_providers.py", "shuush_reliability.py", "shuush_speed.py",
               "shuushd.py"}


def op_name(program: str, args: list[str]) -> str:
    """The step's name for counts: the program, and its subcommand when it
    has one. Never an argument that could be text (a window title, a path)."""
    base = os.path.basename(program)
    name = base.removesuffix(".py")
    if base in SUBCOMMANDS and args and len(args[0]) <= 20 and args[0].islower() \
            and args[0].replace("-", "").replace("_", "").isalpha():
        name += ":" + args[0]
    return name


# ── the warm process ───────────────────────────────────────────────────────

class _EnvWatch(collections.abc.MutableMapping):
    """os.environ during the warm imports, noting every key a module reads."""

    def __init__(self, real):
        self.real, self.seen = real, set()

    def __getitem__(self, k):
        self.seen.add(k)
        return self.real[k]

    def __contains__(self, k):
        self.seen.add(k)
        return k in self.real

    def get(self, k, default=None):
        self.seen.add(k)
        return self.real.get(k, default)

    def __setitem__(self, k, v):
        self.real[k] = v

    def __delitem__(self, k):
        del self.real[k]

    def __iter__(self):
        self.seen.add("*")
        return iter(self.real)

    def __len__(self):
        return len(self.real)

    def copy(self):
        self.seen.add("*")
        return dict(self.real)


IMPORT_KEYS: set[str] = set(ALWAYS_IMPORT_KEYS)
IMPORT_ENV: dict[str, str | None] = {}
LOCALE_ENV: dict[str, str | None] = {}
WARM_MODULES: list[str] = []


def warm() -> None:
    """Import every module a step can need, noting the environment they read."""
    import importlib
    watch = _EnvWatch(os.environ)
    real = os.environ
    os.environ = watch
    try:
        for name in dict.fromkeys(m for m, _ in ENTRIES.values() if m != "shuushd"):
            try:
                importlib.import_module(name)
                WARM_MODULES.append(name)
            except Exception as e:  # a module that cannot load here is run as a command
                print(f"shuushd: {name} not warm ({type(e).__name__})", file=sys.stderr)
        # Imported inside functions on the cleanup's way; loaded now so a step never pays for them.
        for name in ("shuush_format", "shuush_sounds_like", "shuush_shell_ctx", "voxtype_learn", "voxtype_storage", "tomllib",
                     "difflib", "urllib.request", "subprocess", "tempfile", "fcntl", "argparse", "threading"):
            try:
                importlib.import_module(name)
            except Exception:
                pass
    finally:
        os.environ = real
    IMPORT_KEYS.update(k for k in watch.seen if k != "*")
    if "*" in watch.seen:  # a module read the whole environment at import: every key counts
        IMPORT_KEYS.update(os.environ)
    IMPORT_ENV.update({k: os.environ.get(k) for k in IMPORT_KEYS})
    LOCALE_ENV.update({k: os.environ.get(k) for k in LOCALE_KEYS})


def module_files() -> dict[str, tuple[int, int]]:
    """The loaded code from this libexec, to notice an install."""
    out = {}
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if f and os.path.dirname(os.path.realpath(f)) == LIBEXEC:
            try:
                st = os.stat(f)
                out[f] = (st.st_mtime_ns, st.st_size)
            except OSError:
                out[f] = (0, 0)
    me = os.path.realpath(__file__)
    st = os.stat(me)
    out[me] = (st.st_mtime_ns, st.st_size)
    return out


def tree_changed(snapshot: dict[str, tuple[int, int]]) -> bool:
    for f, sig in snapshot.items():
        try:
            st = os.stat(f)
        except OSError:
            return True
        if (st.st_mtime_ns, st.st_size) != sig:
            return True
    return False


def sleep_offset() -> float:
    """How long the machine has slept since boot (BOOTTIME counts a suspend, MONOTONIC doesn't)."""
    off = time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
    fake = os.environ.get("SHUUSHD_FAKE_SLEEP")  # tests
    if fake:
        try:
            with open(fake) as f:
                off += float(f.read().strip() or 0)
        except (OSError, ValueError):
            pass
    return off


class Stats:
    def __init__(self):
        self.pid = os.getpid()
        self.started = time.time()
        self.served = 0
        self.cold = 0
        self.errors = 0
        self.killed = 0
        self.misses: dict[str, int] = {}
        self.ms: dict[str, list[float]] = {}
        self.restarts = int(os.environ.get("SHUUSHD_RESTARTS", "0") or 0)
        self.last_restart = os.environ.get("SHUUSHD_RESTART_WHY", "")

    def add(self, line: str) -> None:
        # "op ms rc cold in out" or "miss reason"
        parts = line.split()
        if not parts:
            return
        if parts[0] == "miss" and len(parts) == 2:
            self.misses[parts[1]] = self.misses.get(parts[1], 0) + 1
            return
        if len(parts) != 6:
            return
        op, ms, rc, cold = parts[0], float(parts[1]), parts[2], parts[3]
        self.served += 1
        self.cold += cold == "1"
        self.errors += rc not in ("0", "1")
        self.ms.setdefault(op, []).append(ms)
        if len(self.ms[op]) > 500:
            del self.ms[op][:250]

    def miss(self, reason: str) -> None:
        self.misses[reason] = self.misses.get(reason, 0) + 1

    def as_json(self) -> dict:
        def pct(v, p):
            s = sorted(v)
            return round(s[min(len(s) - 1, int(p * len(s)))], 1)
        return {
            "pid": self.pid, "uptime_s": round(time.time() - self.started), "served": self.served,
            "cold": self.cold, "errors": self.errors, "killed": self.killed, "misses": self.misses, "restarts": self.restarts,
            "last_restart": self.last_restart, "modules": len(WARM_MODULES),
            "rss_kb": _rss_kb(self.pid),
            "steps": {op: {"n": len(v), "p50_ms": pct(v, 0.5), "p90_ms": pct(v, 0.9)} for op, v in sorted(self.ms.items())},
        }


def _rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


class Log:
    """Counts-only lines in $XDG_RUNTIME_DIR/shuush/shuushd.log (in RAM, capped)."""

    def __init__(self, path: str):
        self.path = path

    def line(self, text: str) -> None:
        try:
            if os.path.getsize(self.path) > LOG_MAX:
                with open(self.path, "rb") as f:
                    f.seek(-LOG_MAX // 4, os.SEEK_END)
                    tail = f.read()
                tmp = self.path + ".tmp"
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
                    f.write(tail[tail.find(b"\n") + 1:])
                os.replace(tmp, self.path)
        except OSError:
            pass
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with open(fd, "a") as f:
                f.write(time.strftime("%H:%M:%S  ") + text + "\n")
        except OSError:
            pass


def prepare_socket(path: str) -> socket.socket:
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.stat(d)
    if st.st_uid != os.getuid():
        raise SystemExit(f"shuushd: {d} is not ours")
    os.chmod(d, 0o700)
    if os.path.exists(path):
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(0.5)
        try:
            probe.connect(path)
            probe.close()
            raise SystemExit("shuushd: already running")
        except (ConnectionRefusedError, FileNotFoundError, socket.timeout, OSError) as e:
            if isinstance(e, SystemExit):
                raise
            probe.close()
            os.unlink(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        s.bind(path)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    s.listen(64)
    return s


def serve() -> int:
    t0 = time.monotonic()
    path = socket_path()
    inherited = os.environ.pop("SHUUSHD_FD", "")
    ino = int(os.environ.pop("SHUUSHD_INO", "0") or 0)
    if inherited:
        lsock = socket.socket(fileno=int(inherited))
    else:
        lsock = prepare_socket(path)
        ino = os.stat(path).st_ino
    lsock.set_inheritable(False)
    log = Log(os.path.join(os.path.dirname(path), "shuushd.log"))
    warm()
    snapshot = module_files()
    gc.collect()
    gc.freeze()
    stats = Stats()
    stats_r, stats_w = os.pipe()
    os.set_blocking(stats_r, False)
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    flags = {"stop": False, "reload": ""}

    def on_term(*_):
        flags["stop"] = True

    def on_hup(*_):
        flags["reload"] = "hup"

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGHUP, on_hup)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    children: dict[int, float] = {}
    offset = sleep_offset()
    last_check = time.monotonic()
    ready_ms = (time.monotonic() - t0) * 1000
    print(f"shuushd: ready in {ready_ms:.0f} ms, {len(WARM_MODULES)} modules, pid {os.getpid()}", file=sys.stderr, flush=True)
    log.line(f"ready  ms={ready_ms:.0f}  modules={len(WARM_MODULES)}  restarts={stats.restarts}")
    buf = b""

    def reexec(why: str) -> None:
        log.line(f"restart  reason={why}")
        print(f"shuushd: restarting ({why})", file=sys.stderr, flush=True)
        lsock.set_inheritable(True)
        env = dict(os.environ, SHUUSHD_FD=str(lsock.fileno()), SHUUSHD_INO=str(ino),
                   SHUUSHD_RESTARTS=str(stats.restarts + 1), SHUUSHD_RESTART_WHY=why)
        signal.set_wakeup_fd(-1)
        os.execve(sys.executable, [sys.executable, "-I", os.path.realpath(__file__), "serve"], env)

    while True:
        try:
            ready, _, _ = select.select([lsock, stats_r, wake_r], [], [], 1.0)
        except InterruptedError:
            ready = []
        if wake_r in ready:
            try:
                while os.read(wake_r, 512):
                    pass
            except BlockingIOError:
                pass
        # reap (children of an earlier image too, after a re-exec) and time out children
        while True:
            try:
                pid, wstatus = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            children.pop(pid, None)
            if os.WIFSIGNALED(wstatus) and os.WTERMSIG(wstatus) in (signal.SIGALRM, signal.SIGKILL):
                stats.killed += 1
                log.line("step  killed  (past its time limit)")
        now = time.monotonic()
        for pid, born in list(children.items()):
            if now - born > HARD_LIMIT_S:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if stats_r in ready:
            try:
                while True:
                    chunk = os.read(stats_r, 65536)
                    if not chunk:
                        break
                    buf += chunk
            except BlockingIOError:
                pass
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                line = raw.decode("ascii", "replace")
                stats.add(line)
                p = line.split()
                if len(p) == 6:
                    log.line(f"step  {p[0]}  ms={p[1]}  rc={p[2]}  cold={p[3]}  in={p[4]}B  out={p[5]}B")
                elif len(p) == 2:
                    log.line(f"miss  reason={p[1]}")
        if flags["stop"]:
            log.line("stop")
            try:
                if os.stat(path).st_ino == ino:  # still ours, not a newer daemon's
                    os.unlink(path)
            except OSError:
                pass
            return 0
        if flags["reload"]:
            reexec(flags["reload"])
        if now - last_check >= 1.0:
            last_check = now
            off = sleep_offset()
            if off - offset > SUSPEND_JUMP_S:
                reexec("suspend")
            offset = off
            if tree_changed(snapshot):
                reexec("install")
        if lsock in ready:
            try:
                conn, _ = lsock.accept()
            except (BlockingIOError, InterruptedError):
                continue
            accept(conn, lsock, (stats_r, stats_w, wake_r, wake_w), children, stats, snapshot)
            if tree_changed(snapshot):
                reexec("install")


def accept(conn, lsock, pipes, children, stats, snapshot) -> None:
    try:
        cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", cred)
    except OSError:
        conn.close()
        return
    if uid != os.getuid():
        stats.miss("uid")
        conn.close()
        return
    try:
        conn.setblocking(True)
        conn.settimeout(1.0)
        if len(children) >= MAX_CHILDREN:
            stats.miss("busy")
            conn.sendall(b"A" + pack([b"miss", b"0", b"", b"", b"busy"]))
            conn.close()
            return
        if tree_changed(snapshot):
            stats.miss("stale")
            conn.sendall(b"A" + pack([b"miss", b"0", b"", b"", b"stale"]))
            conn.close()
            return
        conn.sendall(b"A")
    except OSError:
        conn.close()
        return
    pid = os.fork()
    if pid == 0:
        try:
            lsock.close()
            stats_r, stats_w, wake_r, wake_w = pipes
            signal.set_wakeup_fd(-1)
            for fd in (stats_r, wake_r, wake_w):
                os.close(fd)
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGCHLD):
                signal.signal(sig, signal.SIG_DFL)
            gc.enable()
            child(conn, stats_w, stats)
        finally:
            os._exit(70)
    conn.close()
    children[pid] = time.monotonic()


# ── one step, in a forked child ────────────────────────────────────────────

def reply(conn, status: bytes, rc: int = 0, out: bytes = b"", err: bytes = b"", reason: bytes = b"") -> None:
    conn.sendall(pack([status, str(rc).encode(), out, err, reason]))


def child(conn: socket.socket, stats_w: int, stats: Stats) -> None:
    conn.settimeout(10.0)
    try:
        items = unpack_from(conn)
    except Exception:
        os._exit(0)
    kind = items[0] if items else b""
    if kind == b"status":
        reply(conn, b"ok", 0, json.dumps(stats.as_json()).encode())
        os._exit(0)
    if kind != b"run" or len(items) < 5:
        reply(conn, b"miss", reason=b"protocol")
        os._exit(0)
    t0 = time.monotonic()
    cwd, umask, stdin = items[1], items[2], items[3]
    argc = int(items[4])
    argv = [os.fsdecode(a) for a in items[5:5 + argc]]
    env = {}
    for kv in items[5 + argc:]:
        k, sep, v = kv.partition(b"=")
        if sep and k:
            env[os.fsdecode(k)] = os.fsdecode(v)

    def miss(reason: str) -> None:
        try:
            os.write(stats_w, f"miss {reason}\n".encode())
            reply(conn, b"miss", reason=reason.encode())
        finally:
            os._exit(0)

    if not argv:
        miss("protocol")
    program = os.path.realpath(os.path.join(os.fsdecode(cwd), argv[0]))
    base = os.path.basename(program)
    if os.path.dirname(program) != LIBEXEC or base not in ENTRIES:
        miss("program")
    if not same_python(env):
        miss("python")
    try:
        os.chdir(cwd)
        os.umask(int(umask, 8))
    except (OSError, ValueError):
        miss("cwd")
    try:
        wait_s = int(env.get("SHUUSHD_TIMEOUT_MS") or 4000) / 1000
    except ValueError:
        wait_s = 4.0
    signal.alarm(max(1, int(max(CHILD_LIMIT_S, wait_s + 2) + 0.999)))
    cold = any(env.get(k) != IMPORT_ENV.get(k) for k in IMPORT_KEYS)
    os.environ.clear()
    os.environ.update(env)
    time.tzset()
    in_errors = out_errors = stdio_errors(env)
    if not in_errors:
        miss("locale")
    if "tempfile" in sys.modules:
        sys.modules["tempfile"].tempdir = None
    if cold:
        # Another HOME or XDG directory than the warm imports saw (a test's
        # sandbox): this child imports its modules again, as the command would.
        for name, m in list(sys.modules.items()):
            f = getattr(m, "__file__", None)
            if f and name != "__main__" and os.path.dirname(os.path.realpath(f)) == LIBEXEC:
                del sys.modules[name]
    modname, style = ENTRIES[base]
    try:
        if modname == "shuushd":
            module = sys.modules[__name__]
        else:
            import importlib
            module = importlib.import_module(modname)
    except Exception:
        miss("import")
    # The step's stdin, stdout and stderr are files in memory on fds 0-2, so
    # a program it starts writes to the same place as with the command.
    fds = []
    for fd, data in ((0, stdin), (1, b""), (2, b"")):
        mfd = os.memfd_create(f"shuushd-{fd}")
        if data:
            os.write(mfd, data)
            os.lseek(mfd, 0, os.SEEK_SET)
        os.dup2(mfd, fd)
        fds.append(mfd)
    enc = sys.stdout.encoding if sys.stdout else "utf-8"
    sys.stdin = sys.__stdin__ = io.TextIOWrapper(io.BufferedReader(io.FileIO(0, "rb", closefd=False)),
                                                 encoding=enc, errors=in_errors, newline="\n")
    sys.stdout = sys.__stdout__ = io.TextIOWrapper(io.BufferedWriter(io.FileIO(1, "wb", closefd=False)),
                                                   encoding=enc, errors=out_errors, newline="\n")
    sys.stderr = sys.__stderr__ = io.TextIOWrapper(io.BufferedWriter(io.FileIO(2, "wb", closefd=False)),
                                                   encoding=enc, errors="backslashreplace", newline="\n",
                                                   line_buffering=True)
    sys.argv = list(argv)
    end_with_caller(conn)
    rc = run_main(module, style)
    try:
        import threading
        threading._shutdown()
    except Exception:
        pass
    try:
        import atexit
        atexit._run_exitfuncs()
    except Exception:
        pass
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:
            pass
    signal.alarm(0)
    out = _read_all(fds[1])
    err = _read_all(fds[2])
    ms = (time.monotonic() - t0) * 1000
    op = op_name(argv[0], argv[1:])
    signal.signal(signal.SIGIO, signal.SIG_IGN)  # the caller may close as soon as it has the reply
    try:
        reply(conn, b"ok", rc, out, err)
    finally:
        try:
            os.write(stats_w, f"{op} {ms:.1f} {rc} {int(cold)} {len(stdin)} {len(out)}\n".encode())
        except OSError:
            pass
        os._exit(0)


def end_with_caller(conn: socket.socket) -> None:
    """The step, and anything it starts, ends when its caller goes away (the
    client's deadline, a `timeout` around it, a cancelled take), as the
    command would with its caller: the client then runs the command itself,
    and the step must not go on to do its work a second time. The caller
    sends nothing after its request, so the socket turning readable (SIGIO)
    means it closed."""
    os.setpgid(0, 0)

    def gone(*_):
        os.killpg(0, signal.SIGKILL)
    signal.signal(signal.SIGIO, gone)
    fd = conn.fileno()
    fcntl.fcntl(fd, fcntl.F_SETOWN, os.getpid())
    fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_ASYNC)
    if select.select([fd], [], [], 0)[0]:  # gone before the signal was armed
        gone()


def stdio_errors(env: dict[str, str]) -> str | None:
    """With the caller's environment applied: its LC_CTYPE set as Python's
    start sets it, and the error handler Python's stdio would then use
    (CPython config_get_stdio_errors). None when this process cannot be
    what the command would be: a C or POSIX locale (coercion and UTF-8
    mode), a locale that does not exist here, another codeset."""
    import locale
    if all(env.get(k) == LOCALE_ENV.get(k) for k in LOCALE_KEYS):
        return sys.stdout.errors if sys.stdout else "strict"
    if sys.flags.utf8_mode:  # the daemon itself started in a C locale
        return None
    try:
        codeset = locale.nl_langinfo(locale.CODESET)
        loc = locale.setlocale(locale.LC_CTYPE, "")
    except (locale.Error, AttributeError):
        return None
    if loc in ("C", "POSIX") or locale.nl_langinfo(locale.CODESET) != codeset:
        return None
    return "surrogateescape" if loc in COERCION_TARGETS else "strict"


def same_python(env: dict[str, str]) -> bool:
    """The caller's `python3` (the command shuush-call would run) is this interpreter."""
    import shutil
    found = shutil.which(env.get("SHUUSHD_PYTHON") or "python3", path=env.get("PATH", os.defpath))
    return bool(found) and os.path.realpath(found) == os.path.realpath(sys.executable)


def run_main(module, style: str) -> int:
    """`sys.exit(main(...))` as the interpreter would end it."""
    try:
        if style == "argv":
            code = module.main(sys.argv)
        elif style == "args":
            code = module.main(sys.argv[1:])
        else:
            code = module.main()
    except SystemExit as e:
        code = e.code
    except BaseException:
        sys.excepthook(*sys.exc_info())
        return 1
    if code is None:
        return 0
    if isinstance(code, int):
        return code & 0xFF
    try:
        print(code, file=sys.stderr)
    except Exception:
        pass
    return 1


def _read_all(fd: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while True:
        b = os.read(fd, 1 << 20)
        if not b:
            break
        chunks.append(b)
    return b"".join(chunks)


# ── commands ───────────────────────────────────────────────────────────────

def request(items: list[bytes], timeout: float = 2.0) -> list[bytes]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
        s.sendall(pack(items))
        if s.recv(1) != b"A":
            raise ConnectionError("no ack")
        return unpack_from(s)
    finally:
        s.close()


def status() -> int:
    try:
        r = request([b"status"])
    except (OSError, EOFError, ValueError) as e:
        print(json.dumps({"running": False, "why": type(e).__name__}))
        return 1
    data = json.loads(r[2]) if r and r[0] == b"ok" else {}
    data["running"] = True
    data["socket"] = socket_path()
    print(json.dumps(data))
    return 0


def probe() -> int:
    """What a step sees, for the parity tests (no dictated text involved)."""
    import locale
    data = sys.stdin.read()
    print(json.dumps({
        "argv": sys.argv[1:], "cwd": os.getcwd(), "umask": oct(os.umask(0o22)),
        "stdin": data, "env": {k: v for k, v in sorted(os.environ.items()) if k.startswith(("PP", "PROBE", "TZ", "LC_", "LANG"))},
        "stdin_enc": [sys.stdin.encoding, sys.stdin.errors], "stdout_enc": [sys.stdout.encoding, sys.stdout.errors],
        "stderr_enc": [sys.stderr.encoding, sys.stderr.errors], "pref": locale.getpreferredencoding(False),
        "tz": time.strftime("%z", time.localtime(0)),
    }, ensure_ascii=False))
    print("to stderr", file=sys.stderr)
    time.sleep(float(os.environ.get("PROBE_SLEEP", "0")))
    if os.environ.get("PROBE_TOUCH"):  # a side effect after the sleep, counted by the tests
        with open(os.environ["PROBE_TOUCH"], "a") as f:
            f.write("done\n")
    return int(os.environ.get("PROBE_RC", "0"))


def flag() -> str:
    """PP_DAEMON as the cleanup reads it: the environment, else postprocess.env."""
    v = os.environ.get("PP_DAEMON", "")
    if v:
        return v[:1]
    conf = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "voxtype", "postprocess.env")
    try:
        with open(conf, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("PP_DAEMON="):
                    v = line[len("PP_DAEMON="):].strip().lstrip("\"'")[:1]
    except OSError:
        pass
    return v if v in ("0", "1") else "0"


def doctor() -> int:
    """`shuush doctor`'s line, as JSON {status, label, hint}: counts only."""
    on = flag() == "1"
    client = os.path.join(os.path.dirname(LIBEXEC), "bin", "shuush-call")
    try:
        r = request([b"status"], timeout=1.0)
        st = json.loads(r[2]) if r and r[0] == b"ok" else {}
    except (OSError, EOFError, ValueError):
        st = {}
    misses = 0
    day = time.time() - 86400
    try:
        with open(os.path.join(os.path.dirname(socket_path()), "shuushd-miss.log")) as f:
            for line in f:
                p = line.split()
                if len(p) == 2 and p[0].isdigit() and int(p[0]) >= day:
                    misses += 1
    except OSError:
        pass
    served = st.get("served", 0)
    steps = st.get("steps", {})
    prep = steps.get("voxtype_pp_gate_run:prepare", {})
    timing = f", prepare p90 {prep['p90_ms']:g} ms" if prep else ""
    if not on:
        label = "shuushd off (PP_DAEMON=0): each cleanup step starts Python" + (" (the service runs)" if st else "")
        out = {"status": "ok", "label": label, "hint": ""}
    elif not st:
        out = {"status": "warn", "label": "shuushd is not answering (PP_DAEMON=1; every step runs as a command)",
               "hint": "systemctl --user enable --now shuushd.service"}
    elif not os.access(client, os.X_OK):
        out = {"status": "warn", "label": "shuush-call is missing (PP_DAEMON=1; every step runs as a command)",
               "hint": "./install.sh with rustc installed builds it"}
    else:
        total = served + misses
        rate = misses / total if total else 0.0
        label = f"shuushd on: {served} steps served since {st.get('uptime_s', 0) // 60} min ago, {misses} missed today{timing}"
        out = {"status": "warn" if total >= 20 and rate > 0.05 else "ok", "label": label,
               "hint": "see $XDG_RUNTIME_DIR/shuush/shuushd-miss.log for the reasons" if rate > 0.05 else ""}
    out.update(enabled=on, running=bool(st), served=served, missed_today=misses)
    print(json.dumps(out))
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "doctor":
        return doctor()
    if cmd == "serve":
        return serve()
    if cmd == "status":
        return status()
    if cmd == "probe":
        return probe()
    print(__doc__.strip().splitlines()[0], file=sys.stderr)
    print("usage: shuushd.py serve|status|probe", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
