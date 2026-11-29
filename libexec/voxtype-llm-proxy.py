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
"""
import http.client
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "api.groq.com"
LISTEN = ("127.0.0.1", 11435)
IDLE_REFRESH_S = 45      # reconnect proactively if idle longer than this on /warm
HOLD_REFRESH_S = 30      # while held warm, refresh a connection idle this long
MAX_HOLD_S = 900
POOL = 2                 # idle connections kept per upstream


def _secrets() -> str:
    conf = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"
    secrets = conf / "secrets.env"
    if not secrets.is_file():
        return ""
    try:
        return secrets.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def api_keys() -> list[str]:
    return re.findall(r'^GROQ_API_KEY\d*\s*=\s*"?([^"\n]+)"?', _secrets(), re.M)


def openrouter_keys() -> list[str]:
    return re.findall(r'^OPENROUTER_API_KEY\s*=\s*"?([^"\n]+)"?', _secrets(), re.M)[:1]


class Upstream:
    """Keep-alive HTTPS connections to one host, a few at a time."""

    def __init__(self, host: str = HOST, keys=api_keys, prefix: str = "") -> None:
        self.host = host
        self.keys = keys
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
                if time.monotonic() - used < IDLE_REFRESH_S * 2:
                    return conn
                conn.close()
        conn = http.client.HTTPSConnection(self.host, timeout=10)
        conn.connect()
        return conn

    def _give(self, conn: http.client.HTTPSConnection) -> None:
        now = time.monotonic()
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

    def _key(self, n: int) -> str:
        keys = self.keys()
        return keys[(self.key_index + n) % len(keys)]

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
        keys = self.keys()
        if not keys:
            return 503, b'{"error":"no_api_key"}'
        status, data = 503, b"{}"
        for n in range(len(keys)):
            status, data = self._send(method, path, body, self._key(0))
            if status != 429:
                return status, data
            with self.lock:
                self.key_index = (self.key_index + 1) % len(keys)
        return status, data

    def _send(self, method: str, path: str, body: bytes | None, key: str) -> tuple[int, bytes]:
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
        return resp.status, data

    def stream(self, path: str, body: bytes, start, write) -> None:
        """Relay a streamed completion: start(status, content_type) once,
        then write(bytes) per piece as the upstream sends it."""
        keys = self.keys()
        if not keys:
            start(503, "application/json")
            write(b'{"error":"no_api_key"}')
            return
        for n in range(len(keys)):
            conn, resp = self._open("POST", path, body, self._key(0))
            if resp.status == 429 and n + 1 < len(keys):
                resp.read()
                self._give(conn)
                with self.lock:
                    self.key_index = (self.key_index + 1) % len(keys)
                continue
            start(resp.status, resp.getheader("Content-Type", "text/event-stream"))
            try:
                while True:
                    piece = resp.read1(65536)
                    if not piece:
                        break
                    write(piece)
            except (http.client.HTTPException, OSError):
                # Caller went away (cancel, timeout) or upstream broke
                # mid-body: the connection is half-read, never reuse it.
                conn.close()
                raise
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
            fresh = any(time.monotonic() - used < IDLE_REFRESH_S for _, used in self.idle)
        if fresh:
            return
        conn = http.client.HTTPSConnection(self.host, timeout=10)
        conn.connect()
        self._give(conn)

    def hold(self, seconds: float) -> None:
        """Keep a fresh connection for `seconds` (a take in progress)."""
        with self.lock:
            self.hold_until = max(self.hold_until, time.monotonic() + min(seconds, MAX_HOLD_S))
            if self.holder and self.holder.is_alive():
                return
            self.holder = threading.Thread(target=self._hold_loop, daemon=True)
            self.holder.start()

    def _hold_loop(self) -> None:
        while time.monotonic() < self.hold_until:
            time.sleep(5)
            with self.lock:
                stale = all(time.monotonic() - used >= HOLD_REFRESH_S for _, used in self.idle)
            if stale:
                try:
                    conn = http.client.HTTPSConnection(self.host, timeout=10)
                    conn.connect()
                    self._give(conn)
                except OSError:
                    pass


UP = Upstream()
OPENROUTER = Upstream("openrouter.ai", openrouter_keys, "/api")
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
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
