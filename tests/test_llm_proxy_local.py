"""The cleanup proxy answers only shuush's own scripts: no browser page and no rebound name can spend the owner's API keys."""
import http.client
import importlib.machinery
import importlib.util
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "libexec/voxtype-llm-proxy.py"


@pytest.fixture
def proxy():
    loader = importlib.machinery.SourceFileLoader("llm_proxy_under_test", str(SRC))
    spec = importlib.util.spec_from_loader("llm_proxy_under_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    calls = []

    class Up:
        def request(self, method, path, body):
            calls.append(path)
            return 200, b'{"ok":true}'

        def warm(self):
            calls.append("warm")

        def hold(self, s):
            pass

        hold_until = 0.0

    mod.UP = Up()
    mod.OPENROUTER = Up()
    mod.ROUTES = (("/openai/v1/", mod.UP, ""), ("/openrouter/v1/", mod.OPENROUTER, "/openrouter"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    port = server.server_address[1]
    mod.LOCAL_HOSTS = {f"127.0.0.1:{port}", f"localhost:{port}"}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port, calls
    server.shutdown()


def post(port, path, headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", path, body=b'{"messages":[]}', headers=headers)
    return c.getresponse().status


def test_shuush_own_json_call_goes_through(proxy):
    port, calls = proxy
    assert post(port, "/openai/v1/chat/completions", {"Content-Type": "application/json"}) == 200
    assert calls == ["/openai/v1/chat/completions"]


def test_a_browser_page_or_a_rebound_name_is_refused(proxy):
    port, calls = proxy
    assert post(port, "/openai/v1/chat/completions", {"Content-Type": "text/plain"}) == 415
    assert post(port, "/openai/v1/chat/completions", {"Content-Type": "application/json", "Origin": "https://evil.example"}) == 403
    assert post(port, "/openai/v1/chat/completions", {"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"}) == 403
    assert post(port, "/openai/v1/chat/completions", {"Content-Type": "application/json", "Host": "evil.example:11435"}) == 403
    assert calls == []


def test_only_the_two_completion_paths_are_forwarded(proxy):
    port, calls = proxy
    for path in ("/openai/v1/models", "/openai/v1/../v1/files", "/openrouter/v1/keys", "/openai/v1/chat/completions/../x"):
        assert post(port, path, {"Content-Type": "application/json"}) == 404
    assert calls == []


def test_a_connection_pooled_before_a_suspend_is_not_reused_after_it(monkeypatch):
    """time.monotonic() stops in suspend; the pool's clock must not."""
    loader = importlib.machinery.SourceFileLoader("llm_proxy_suspend", str(SRC))
    spec = importlib.util.spec_from_loader("llm_proxy_suspend", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    opened, closed = [], []

    class Conn:
        def __init__(self, host, timeout=None):
            opened.append(self)

        def connect(self):
            pass

        def close(self):
            closed.append(self)

    monkeypatch.setattr(mod.http.client, "HTTPSConnection", Conn)
    now = [1000.0]
    monkeypatch.setattr(mod, "clock", lambda: now[0])
    monkeypatch.setattr(mod.time, "monotonic", lambda: 50.0)   # frozen through the suspend
    up = mod.Upstream()
    old = Conn("h")
    up._give(old)
    now[0] += 10
    assert up._take() is old            # seconds later: reused
    up._give(old)
    now[0] += 3600                      # an hour asleep
    new = up._take()
    assert new is not old and old in closed
