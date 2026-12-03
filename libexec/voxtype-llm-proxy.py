#!/usr/bin/env python3
"""voxtype-llm-proxy: hold one warm HTTPS connection to Groq for cleanup calls.

Every cleanup used to be a fresh `curl`, which pays DNS + TCP + TLS on each
dictation. On a slow network that measured 0.4-2.1s for TLS alone (2026-10-10),
which is more than the model call itself. This proxy keeps a persistent
connection, and voxtype-live-osd hits /warm when recording starts, so the
handshake happens while the user is still talking.

    POST http://127.0.0.1:11435/openai/v1/chat/completions   forwarded as-is
    GET  http://127.0.0.1:11435/warm[?hold=S&also=openrouter] open/refresh the connection
    POST http://127.0.0.1:11435/openrouter/v1/chat/completions   to openrouter.ai/api/v1

`hold=S` keeps a fresh connection ready for S seconds (at most 900), and
`hold=0` ends that: a long take is not followed by a cold handshake because
the warm connection went idle while the speaker talked. Each upstream keeps a small pool, so a
speculative cleanup still running (shuush_speed.py) never makes the take's
own cleanup wait for the lock.

A request with "stream": true is relayed as it arrives (server-sent events),
so the cleanup can start typing on the first sentence; anything else is
buffered and answered with a Content-Length, as before.

The API key is read from ~/.config/voxtype/secrets.env and added here, so it
never appears in a process command line. Every GROQ_API_KEY* entry is used:
on a 429 (free tier: ~8K tokens/min per account) the request is retried with
the next key over the same warm connection, and that key stays current until
it is limited too. Keys from separate accounts have separate quotas (verified
2026-10-12); two keys from one account would share one.

Each answer is noted in the provider pool (shuush_providers.py): the
rate-limit headers, a 429 and whether it is a minute's limit or the day's
quota, a refused key, the tokens used. A key known to be out until its reset
is skipped without a request; when every key is out the proxy answers 429
itself at once, and the cleanup moves on.
"""
import http.client
import json
import os
import re
import threading
import time
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import shuush_providers as pool
except ImportError:  # the proxy still forwards without the pool
    pool = None

HOST = "api.groq.com"
LISTEN = ("127.0.0.1", 11435)
IDLE_REFRESH_S = 45      # reconnect proactively if idle longer than this on /warm
HOLD_REFRESH_S = 30      # while held warm, refresh a connection idle this long
MAX_HOLD_S = 900
POOL = 2                 # idle connections kept per upstream


def clock() -> float:
    """Seconds that keep counting through suspend.

    time.monotonic() stops while the machine sleeps, so a connection pooled
    just before a suspend looked seconds old on wake and the first take after
    it went out on a dead socket (and waited out its timeout).
    """
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return time.time()


def _secrets() -> str:
    conf = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"
    secrets = conf / "secrets.env"
    if not secrets.is_file():
        return ""
    try:
        return secrets.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def named_keys(pattern: str, limit: int = 0) -> list[tuple[str, str]]:
    """(name in secrets.env, key) pairs: the pool knows a key by its name only."""
    found = re.findall(rf'^({pattern})\s*=\s*"?([^"\n]+)"?', _secrets(), re.M)
    return found[:limit] if limit else found


def groq_keys() -> list[tuple[str, str]]:
    return named_keys(r"GROQ_API_KEY\d*")


def openrouter_named() -> list[tuple[str, str]]:
    return named_keys(r"OPENROUTER_API_KEY", 1)


def api_keys() -> list[str]:
    return [k for _, k in groq_keys()]


def openrouter_keys() -> list[str]:
    return [k for _, k in openrouter_named()]


TOKENS = re.compile(rb'"total_tokens"\s*:\s*(\d+)')


def note(name: str, provider: str, status: int, headers, body: bytes, started: float, auth_stamp: str | None = None) -> None:
    """Tell the pool what this key's answer said. A successful answer's
    words are never passed on: only its token count."""
    if pool is None or not name:
        return
    if status == 200:
        m = TOKENS.findall(body[-4096:] if body else b"")
        text = f'{{"usage":{{"total_tokens":{int(m[-1])}}}}}' if m else ""
    else:
        text = (body or b"")[:2048].decode("utf-8", "replace")
    try:
        pool.record(name, provider, status, dict(headers.items()) if headers else {}, text,
                    (time.monotonic() - started) * 1000, auth_stamp=auth_stamp)
    except Exception:  # noqa: BLE001 - the pool is advice; forwarding goes on
        pass


def usable(named: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], float]:
    """The keys not known to be out, and when the first out one is back."""
    if pool is None:
        return named, 0.0
    try:
        st, now = pool.load(), time.time()
        out = [(n, k) for n, k in named if not pool.key_blocked(st, n, now)]
        back = min((pool.key_blocked(st, n, now) for n, _ in named), default=0.0)
    except Exception:  # noqa: BLE001
        return named, 0.0
    return out, back


def all_out(back: float) -> bytes:
    return json.dumps({"error": {"type": "quota", "message": "every key is out until its reset",
                                 "until": int(back)}}).encode()


class Upstream:
    """Keep-alive HTTPS connections to one host, a few at a time."""

    def __init__(self, host: str = HOST, keys=groq_keys, prefix: str = "", provider: str = "groq") -> None:
        self.host = host
        self.named = keys
        self.provider = provider
        self.prefix = prefix     # path prefix upstream ("/api" for OpenRouter)
        self.lock = threading.Lock()          # guards the pool and key_index
        self.idle: list[tuple[http.client.HTTPSConnection, float]] = []
        self.last_used = 0.0
        self.key_index = 0       # sticky: stay on the key that last worked
        self.hold_until = 0.0
        self.holder: threading.Thread | None = None

    # The pool. A connection is used by one request at a time and goes back
    # only after its response was read to the end.
    def _take(self, fresh: bool = False) -> http.client.HTTPSConnection:
        with self.lock:
            while self.idle and not fresh:
                conn, used = self.idle.pop()
                if clock() - used < IDLE_REFRESH_S * 2:
                    return conn
                conn.close()
        conn = http.client.HTTPSConnection(self.host, timeout=10)
        conn.connect()
        return conn

    def _give(self, conn: http.client.HTTPSConnection) -> None:
        now = clock()
        with self.lock:
            self.last_used = now
            self.idle.append((conn, now))
            while len(self.idle) > POOL:
                self.idle.pop(0)[0].close()

    def _drop(self) -> None:
        with self.lock:
            for conn, _ in self.idle:
                conn.close()
            self.idle.clear()

    def keys(self) -> list[str]:
        return [k for _, k in self.named()]

    def _rotation(self) -> tuple[list[tuple[str, str]], float]:
        """Every key once, starting with the one that last worked, minus the
        ones known to be out."""
        named = self.named()
        if not named:
            return [], 0.0
        start = self.key_index % len(named)
        return usable(named[start:] + named[:start])

    def _advance(self, name: str) -> None:
        names = [n for n, _ in self.named()]
        with self.lock:
            if name in names:
                self.key_index = (names.index(name) + 1) % len(names)

    def _open(self, method: str, path: str, body: bytes | None, key: str):
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                   "User-Agent": "voxtype-llm-proxy/1.0", "Connection": "keep-alive"}
        for attempt in (1, 2):   # one retry: the server may have closed an idle connection
            conn = None
            try:
                conn = self._take(fresh=attempt == 2)
                conn.request(method, self.prefix + path, body=body, headers=headers)
                return conn, conn.getresponse()
            except (http.client.HTTPException, OSError):
                if conn:
                    conn.close()
                if attempt == 2:
                    raise
        raise RuntimeError("unreachable")

    def request(self, method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
        if not self.named():
            return 503, b'{"error":"no_api_key"}'
        auth_stamp = pool.secrets_stamp() if pool is not None else None
        keys, back = self._rotation()
        if not keys:
            return 429, all_out(back)
        status, data = 503, b"{}"
        for name, key in keys:
            started = time.monotonic()
            status, data, headers = self._send(method, path, body, key)
            note(name, self.provider, status, headers, data, started, auth_stamp)
            if status not in (401, 403, 429):
                return status, data
            self._advance(name)
        return status, data

    def _send(self, method: str, path: str, body: bytes | None, key: str):
        conn, resp = self._open(method, path, body, key)
        try:
            data = resp.read()
        except (http.client.HTTPException, OSError):
            conn.close()
            raise
        if resp.will_close:
            conn.close()
        else:
            self._give(conn)
        return resp.status, data, resp.headers

    def stream(self, path: str, body: bytes, start, write) -> None:
        """Relay a streamed completion: start(status, content_type) once,
        then write(bytes) per piece as the upstream sends it."""
        if not self.named():
            start(503, "application/json")
            write(b'{"error":"no_api_key"}')
            return
        auth_stamp = pool.secrets_stamp() if pool is not None else None
        keys, back = self._rotation()
        if not keys:
            start(429, "application/json")
            write(all_out(back))
            return
        for n, (name, key) in enumerate(keys):
            started = time.monotonic()
            conn, resp = self._open("POST", path, body, key)
            if resp.status != 200:
                data = resp.read()
                note(name, self.provider, resp.status, resp.headers, data, started, auth_stamp)
                if resp.will_close:
                    conn.close()
                else:
                    self._give(conn)
                if resp.status in (401, 403, 429) and n + 1 < len(keys):
                    self._advance(name)
                    continue
                start(resp.status, resp.getheader("Content-Type", "application/json"))
                write(data)
                return
            start(resp.status, resp.getheader("Content-Type", "text/event-stream"))
            tail = b""
            try:
                while True:
                    piece = resp.read1(65536)
                    if not piece:
                        break
                    tail = (tail + piece)[-4096:]
                    write(piece)
            except (http.client.HTTPException, OSError):
                # Caller went away (cancel, timeout) or upstream broke
                # mid-body: the connection is half-read, never reuse it.
                conn.close()
                raise
            note(name, self.provider, 200, resp.headers, tail, started, auth_stamp)
            if resp.will_close:
                conn.close()
            else:
                self._give(conn)
            return

    def warm(self) -> None:
        """A connection with its TLS done, opened or refreshed when needed."""
        if not self.keys():
            return
        with self.lock:
            fresh = any(clock() - used < IDLE_REFRESH_S for _, used in self.idle)
        if fresh:
            return
        conn = http.client.HTTPSConnection(self.host, timeout=10)
        conn.connect()
        self._give(conn)

    def hold(self, seconds: float) -> None:
        """Keep a fresh connection for `seconds` (a take in progress)."""
        with self.lock:
            self.hold_until = max(self.hold_until, clock() + min(seconds, MAX_HOLD_S))
            if self.holder and self.holder.is_alive():
                return
            self.holder = threading.Thread(target=self._hold_loop, daemon=True)
            self.holder.start()

    def _hold_loop(self) -> None:
        while clock() < self.hold_until:
            time.sleep(5)
            with self.lock:
                stale = all(clock() - used >= HOLD_REFRESH_S for _, used in self.idle)
            if stale:
                try:
                    conn = http.client.HTTPSConnection(self.host, timeout=10)
                    conn.connect()
                    self._give(conn)
                except OSError:
                    pass


UP = Upstream()
OPENROUTER = Upstream("openrouter.ai", openrouter_named, "/api", "openrouter")
ROUTES = (("/openai/v1/", UP, ""), ("/openrouter/v1/", OPENROUTER, "/openrouter"))
MAX_BODY = 1 << 20   # a cleanup request is a few KB
POST_PATHS = ("/openai/v1/chat/completions", "/openrouter/v1/chat/completions")
LOCAL_HOSTS = {f"127.0.0.1:{LISTEN[1]}", f"localhost:{LISTEN[1]}"}


class Handler(BaseHTTPRequestHandler):
    # A caller that stops reading would otherwise hold the upstream lock, and
    # every later cleanup with it.
    timeout = 10

    def log_message(self, *_):   # quiet; failures are visible in the caller's timings
        pass

    def _reply(self, status: int, body: bytes) -> None:
        # The caller gives up when its budget runs out; its answer has nowhere to go.
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _from_shuush(self) -> bool:
        """Only shuush's own scripts: a browser sends Origin or Sec-Fetch-*, and a
        rebound name arrives with a foreign Host."""
        if self.headers.get("Host", "") not in LOCAL_HOSTS:
            return False
        return not any(self.headers.get(h) for h in ("Origin", "Sec-Fetch-Site", "Sec-Fetch-Mode", "Referer"))

    def do_GET(self) -> None:
        if not self._from_shuush():
            return self._reply(403, b"{}")
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/warm":
            return self._reply(404, b"{}")
        q = urllib.parse.parse_qs(url.query)
        ups = [UP] + ([OPENROUTER] if "openrouter" in q.get("also", [""])[0].split(",") else [])
        try:
            hold = float(q.get("hold", ["0"])[0])
        except ValueError:
            hold = 0.0
        if "hold" in q and hold <= 0:
            # The take is over: stop refreshing (an idle proxy opens nothing).
            for up in (UP, OPENROUTER):
                up.hold_until = 0.0
            return self._reply(200, b'{"held":false}')
        try:
            for up in ups:
                up.warm()
                if hold > 0:
                    up.hold(hold)
            self._reply(200, b'{"warm":true}')
        except Exception as e:  # noqa: BLE001 - report, never crash the server
            self._reply(502, f'{{"error":"{type(e).__name__}"}}'.encode())

    def _route(self):
        for prefix, up, strip in ROUTES:
            if self.path.startswith(prefix):
                return up, self.path[len(strip):]
        return None, ""

    def do_POST(self) -> None:
        if not self._from_shuush():
            return self._reply(403, b"{}")
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            return self._reply(415, b"{}")
        if urllib.parse.urlsplit(self.path).path not in POST_PATHS:
            return self._reply(404, b"{}")
        up, path = self._route()
        if up is None:
            return self._reply(404, b"{}")
        length = int(self.headers.get("Content-Length", 0) or 0)
        if not 0 <= length <= MAX_BODY:
            return self._reply(413, b"{}")
        body = self.rfile.read(length)
        try:
            streaming = json.loads(body or b"{}").get("stream") is True
        except ValueError:
            streaming = False
        if streaming:
            return self._relay(up, path, body)
        try:
            status, data = up.request("POST", path, body)
            self._reply(status, data)
        except Exception as e:  # noqa: BLE001
            self._reply(502, f'{{"error":"{type(e).__name__}"}}'.encode())

    def _relay(self, up: Upstream, path: str, body: bytes) -> None:
        started = False

        def start(status: int, content_type: str) -> None:
            nonlocal started
            started = True
            # HTTP/1.0 response without a length: the body ends when this
            # connection closes, so each piece can be written as it comes.
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

        def write(piece: bytes) -> None:
            self.wfile.write(piece)
            self.wfile.flush()

        try:
            up.stream(path, body, start, write)
        except Exception as e:  # noqa: BLE001
            if not started:
                self._reply(502, f'{{"error":"{type(e).__name__}"}}'.encode())


if __name__ == "__main__":
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()
