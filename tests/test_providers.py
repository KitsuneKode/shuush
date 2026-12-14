"""The provider pool: a quota that runs out is known, skipped until it is back, and said once."""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_dictation_pass import LIBEXEC, ROOT, _load_module, _sandbox_env, _write_exec

GROQ_TPD = ('{"error":{"message":"Rate limit reached for model `qwen/qwen3.8-27b` in organization `org_secret01` '
            'service tier `on_demand` on tokens per day (TPD): Limit 200000, Used 199655, Requested 2104. '
            'Please try again in 7m12.5s.","type":"tokens","code":"rate_limit_exceeded"}}')
GROQ_TPM = ('{"error":{"message":"Rate limit reached for model `qwen/qwen3.8-27b` on tokens per minute (TPM): '
            'Limit 8000, Used 7900, Requested 900. Please try again in 6.2s."}}')
OR_POOL = ('{"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"google/gemma-4-31b-it:free '
           'is temporarily rate-limited upstream.","limit_source":"upstream_provider_shared_pool"}}}')


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "config/voxtype").mkdir(parents=True)
    (tmp_path / "config/voxtype/secrets.env").write_text(
        'GROQ_API_KEY="gsk_one"\nGROQ_API_KEY2="gsk_two"\nOPENROUTER_API_KEY="sk-or-three"\n')
    (tmp_path / "config/voxtype/postprocess.env").write_text('PP_ORDER="groq groq2 openrouter"\nPP_ROUTE_POLICY=order\n')
    return _load_module("shuush_providers", LIBEXEC / "shuush_providers.py")


def test_reads_groq_and_openrouter_limits(pool):
    now = 1_000_000.0
    assert pool.parse_duration("2m59.56s") == pytest.approx(179.56)
    assert pool.parse_duration("120ms") == pytest.approx(0.12)
    h = pool.parse_headers({"x-ratelimit-remaining-requests": "14370", "x-ratelimit-limit-requests": "14400",
                            "x-ratelimit-reset-requests": "2m59.56s", "x-ratelimit-remaining-tokens": "17997",
                            "retry-after": "2"}, now)
    assert h["requests_left"] == 14370 and h["requests_limit"] == 14400 and h["minute_tokens_left"] == 17997
    assert h["requests_reset_at"] == pytest.approx(now + 179.56) and h["retry_at"] == now + 2
    o = pool.parse_headers({"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "50",
                            "X-RateLimit-Reset": "1000086400000"}, now)
    assert o["requests_left"] == 0 and o["requests_reset_at"] == 1_000_086_400
    b = pool.parse_body(GROQ_TPD, now)
    assert b["daily"] and b["day_tokens_limit"] == 200000 and b["day_tokens_used"] == 199655
    assert b["retry_at"] == pytest.approx(now + 432.5)
    assert "daily" not in pool.parse_body(GROQ_TPM, now)
    assert pool.parse_body(OR_POOL, now)["busy"]
    assert pool.parse_body('{"error":{"code":"free-models-per-day"}}', now)["retry_at"] == pool.next_utc_midnight(now)


def test_a_days_quota_blocks_the_key_and_then_the_provider(pool, tmp_path):
    now = time.time()
    pool.record("GROQ_API_KEY", "groq", 429, {"retry-after": "433"}, GROQ_TPD, now=now)
    st = pool.load()
    k = st["keys"]["GROQ_API_KEY"]
    assert k["blocked"] == "quota" and k["until"] == round(now + 433)
    assert "org_secret01" not in json.dumps(st)
    # One key out: groq still has the second through the proxy; groq2 has no other.
    assert pool.provider_block(st, "groq", now)[0] == 0
    assert pool.order(["groq", "groq2", "openrouter"], now) == (["groq", "groq2", "openrouter"], [])
    pool.record("GROQ_API_KEY2", "groq2", 429, {"retry-after": "433"}, GROQ_TPD, now=now)
    use, skipped = pool.order(["groq", "groq2", "openrouter"], now)
    assert use == ["openrouter"] and skipped == ["groq", "groq2"]
    lines = (tmp_path / "state/shuush/providers-pool").read_text().splitlines()
    assert f"block groq {round(now + 433)} quota" in lines and any(l.startswith("key GROQ_API_KEY2 ") for l in lines)
    # Past its reset it is tried again.
    assert pool.order(["groq"], now + 500) == (["groq"], [])


def test_short_limits_busy_pools_and_refused_keys(pool):
    now = time.time()
    k = pool.record("GROQ_API_KEY", "groq", 429, {}, GROQ_TPM, now=now)
    assert k["blocked"] == "limited" and k["until"] == round(now + 6.2)
    k = pool.record("OPENROUTER_API_KEY", "openrouter", 429, {}, OR_POOL, now=now)
    assert k["blocked"] == "busy" and k["until"] == round(now + pool.BUSY_BLOCK_S)
    k = pool.record("GROQ_API_KEY2", "groq2", 401, {}, "", now=now)
    assert k["blocked"] == "key"
    # A good answer clears the block and counts the day.
    k = pool.record("GROQ_API_KEY", "groq", 200, {"x-ratelimit-remaining-requests": "990"},
                    '{"usage":{"total_tokens":2100}}', ms=412, now=now + 10)
    assert "blocked" not in k and k["calls"] == 1 and k["tokens"] == 2100 and k["requests_left"] == 990
    assert pool.load()["latency"]["groq"] == [412]


def _touch_secrets(tmp_path):
    """A new secrets.env generation: only its mtime changes."""
    path = tmp_path / "config/voxtype/secrets.env"
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


@pytest.mark.parametrize("status", [401, 403])
def test_auth_refusal_is_latched_until_secrets_env_changes(pool, tmp_path, status):
    now = time.time()
    old = pool.secrets_stamp()
    assert old == str((tmp_path / "config/voxtype/secrets.env").stat().st_mtime_ns)
    pool.record("GROQ_API_KEY2", "groq2", status, now=now, auth_stamp=old)
    later = now + 2 * 86400  # the old 30-minute block would be long gone
    assert pool.key_blocked(pool.load(), "GROQ_API_KEY2", later) == pool.AUTH_BLOCK_UNTIL
    assert pool.written_block("groq2", later)
    assert pool.order(["groq2"], later) == ([], ["groq2"])
    assert {r["id"]: r["reset"] for r in pool.status(["groq2"], later)}["groq2"] == "when secrets.env changes"
    # A 429 for a refused key does not shorten the latch.
    pool.record("GROQ_API_KEY2", "groq2", 429, {}, GROQ_TPM, now=later)
    assert pool.key_blocked(pool.load(), "GROQ_API_KEY2", later + 3600) == pool.AUTH_BLOCK_UNTIL

    _touch_secrets(tmp_path)
    assert not pool.key_blocked(pool.load(), "GROQ_API_KEY2", later)
    assert not pool.written_block("groq2", later)
    assert pool.order(["groq2"], later) == (["groq2"], [])
    # A refusal that was in flight with the old credentials changes nothing.
    pool.record("GROQ_API_KEY2", "groq2", status, now=later, auth_stamp=old)
    assert not pool.key_blocked(pool.load(), "GROQ_API_KEY2", later)


def test_an_answer_clears_a_latched_key(pool):
    now = time.time()
    pool.record("GROQ_API_KEY2", "groq2", 401, now=now)
    k = pool.record("GROQ_API_KEY2", "groq2", 200, now=now + 5, auth_stamp=pool.secrets_stamp())
    assert "blocked" not in k and "auth_stamp" not in k
    assert not pool.key_blocked(pool.load(), "GROQ_API_KEY2", now + 5)


def test_credit_refusals_are_still_retried_after_half_an_hour(pool):
    now = time.time()
    k = pool.record("OPENROUTER_API_KEY", "openrouter", 402, now=now)
    assert k["blocked"] == "credit" and k["until"] == round(now + pool.CREDIT_BLOCK_S)
    assert "auth_stamp" not in k


def test_a_quota_change_is_said_once_and_its_end_too(pool, tmp_path):
    now = time.time()
    said = []
    note = lambda s, b, u: said.append(s)  # noqa: E731
    pool.record("GROQ_API_KEY", "groq", 429, {}, GROQ_TPD, now=now)
    pool.record("GROQ_API_KEY2", "groq2", 429, {}, GROQ_TPD, now=now)
    until_text = pool.when(round(now + 432.5), now)
    assert pool.announce("backup", "groq", "openrouter", now=now, notify=note) == f"Cleanup is using the backup model {until_text}"
    assert pool.announce("backup", "groq", "openrouter", now=now + 30, notify=note) == ""
    assert (tmp_path / "state/shuush/providers-notice").exists()
    pool.record("OPENROUTER_API_KEY", "openrouter", 429, {}, '{"error":{"code":"free-models-per-day"}}', now=now)
    line = pool.announce("off", "groq", "passthrough", now=now + 40, notify=note)
    assert line == f"Cleanup is off {until_text}: words are typed as heard"
    assert pool.announce("", "groq", "groq", now=now + 600, notify=note) == "Cleanup is back on the main model"
    assert pool.announce("", "groq", "groq", now=now + 700, notify=note) == ""
    assert len(said) == 3 and not (tmp_path / "state/shuush/providers-notice").exists()
    assert all("/" not in s and "shuush_" not in s for s in said)


def test_status_rows_for_the_studio_page(pool):
    now = time.time()
    pool.record("GROQ_API_KEY", "groq", 429, {}, GROQ_TPD, now=now)
    pool.record("GROQ_API_KEY2", "groq2", 429, {}, GROQ_TPD, now=now)
    rows = {r["id"]: r for r in pool.status(["groq", "groq2", "openrouter"], now=now)}
    assert rows["groq"]["state"] == "out of quota" and rows["groq"]["reset"]
    assert rows["groq"]["left"].startswith("~") and rows["openrouter"]["state"] == "ready"
    assert rows["cerebras"]["state"] == "no key" and rows["cerebras"]["signup"].startswith("https://")
    assert rows["groq"]["position"] == 1 and not rows["mistral"]["in_use"]
    assert "gsk_" not in json.dumps(rows)


# ── The proxy ────────────────────────────────────────────────────────────

def load_proxy():
    src = LIBEXEC / "voxtype-llm-proxy.py"
    loader = importlib.machinery.SourceFileLoader("llm_proxy_pool_test", str(src))
    spec = importlib.util.spec_from_loader("llm_proxy_pool_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_proxy_skips_a_key_that_is_out_and_answers_at_once_when_all_are(pool, monkeypatch):
    proxy = load_proxy()
    proxy.pool = pool
    sent = []

    class Fake(proxy.Upstream):
        def _send(self, method, path, body, key):
            sent.append(key)
            return 200, b'{"choices":[{"message":{"content":"Private words."}}],"usage":{"total_tokens":99}}', {}

    up = Fake(keys=lambda: [("GROQ_API_KEY", "gsk_one"), ("GROQ_API_KEY2", "gsk_two")])
    now = time.time()
    pool.record("GROQ_API_KEY", "groq", 429, {}, GROQ_TPD, now=now)
    assert up.request("POST", "/openai/v1/chat/completions", b"{}")[0] == 200
    assert sent == ["gsk_two"]
    k = pool.load()["keys"]["GROQ_API_KEY2"]
    assert k["tokens"] == 99 and "Private" not in json.dumps(pool.load())
    pool.record("GROQ_API_KEY2", "groq", 429, {}, GROQ_TPD, now=now)
    status, body = up.request("POST", "/openai/v1/chat/completions", b"{}")
    assert status == 429 and json.loads(body)["error"]["type"] == "quota" and sent == ["gsk_two"]


# ── The cleanup ──────────────────────────────────────────────────────────

@pytest.fixture
def take_env(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    env = _sandbox_env(tmp_path, commands)
    for name in ("wpctl", "wl-paste", "wl-copy", "niri", "swaymsg", "qs", "kitten", "hyprctl"):
        _write_exec(commands / name, "#!/bin/sh\nexit 1\n")
    _write_exec(commands / "notify-send", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/notified"\n')
    (tmp_path / "config/voxtype/secrets.env").write_text('GROQ_API_KEY="gsk_one"\nOPENROUTER_API_KEY="sk-or-three"\n')
    # A copy of the scripts whose field reader says the field is a known text field.
    scripts = tmp_path / "scripts"
    shutil.copytree(LIBEXEC, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "voxtype_screen_ctx.py").write_text(
        "import json; print(json.dumps(dict(password=False, private=False, known='atspi')))")
    env["TEST_SCRIPTS"] = str(scripts)
    return env


@pytest.fixture
def cloud():
    paths = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"Send the report on Monday."}}]}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", paths
    server.shutdown()
    server.server_close()


def block(tmp_path, *providers, until=None):
    until = until or int(time.time()) + 3600
    d = tmp_path / "state/shuush"
    d.mkdir(parents=True, exist_ok=True)
    (d / "providers-pool").write_text("".join(f"block {p} {until} quota\n" for p in providers))
    return until


def run_take(tmp_path, env, text="send the report on monday"):
    import subprocess
    r = subprocess.run([str(Path(env["TEST_SCRIPTS"]) / "voxtype-postprocess.sh")], input=text, capture_output=True, text=True,
                       env=env, timeout=20, check=True)
    return r.stdout, (tmp_path / "rt/voxtype/pp_result").read_text().split(" ")


def wait_for(path, timeout=5.0):
    end = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < end:
        time.sleep(0.05)
    return path.read_text() if path.exists() else ""


def test_an_exhausted_first_provider_is_skipped_and_the_backup_is_said(tmp_path, take_env, cloud):
    url, paths = cloud
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="groq openrouter"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\n')
    until = block(tmp_path, "groq")
    out, result = run_take(tmp_path, take_env)
    assert out.strip() == "Send the report on Monday."
    assert paths == ["/openrouter/v1/chat/completions"]
    assert result[1] == "openrouter" and result[3].strip() == "backup"
    said = wait_for(tmp_path / "home/notified")
    reset_time = time.strftime("%H:%M", time.localtime(until))
    assert any(f"Cleanup is using the backup model until {day}{reset_time}" in said for day in ("", "tomorrow "))


def test_every_provider_out_types_as_heard_and_says_cleanup_is_off(tmp_path, take_env, cloud):
    url, paths = cloud
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="groq openrouter"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\n')
    block(tmp_path, "groq", "openrouter")
    out, result = run_take(tmp_path, take_env)
    assert paths == [] and result[1] == "passthrough" and result[3].strip() == "off"
    assert "words are typed as heard" in wait_for(tmp_path / "home/notified")


def test_nothing_is_said_while_the_first_provider_answers(tmp_path, take_env, cloud):
    url, paths = cloud
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="groq openrouter"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\n')
    out, result = run_take(tmp_path, take_env)
    assert paths == ["/openai/v1/chat/completions"] and result[1] == "groq" and result[3].strip() == "-"
    time.sleep(0.3)
    assert not (tmp_path / "home/notified").exists()


def test_openrouter_asks_for_private_providers_and_no_thinking(tmp_path, take_env):
    bodies = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"Send the report on Monday."}}]}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (tmp_path / "config/voxtype/postprocess.env").write_text(
            f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="openrouter"\nPP_ROUTE_POLICY=order\n'
            f'PP_GROQ_PROXY=http://127.0.0.1:{server.server_port}\nPP_OPENROUTER_MODELS="qwen/qwen3.8-27b"\n')
        run_take(tmp_path, take_env)
    finally:
        server.shutdown()
        server.server_close()
    assert bodies[0]["provider"] == {"data_collection": "deny"}
    assert bodies[0]["reasoning"]["effort"] == "none" and bodies[0]["models"] == ["qwen/qwen3.8-27b"]


def test_bench_never_spends_groq_by_default():
    import subprocess
    r = subprocess.run(["python3", str(ROOT / "tests/eval/provider_bench.py"), "groq", "--n", "1"],
                       capture_output=True, text=True, timeout=20, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 2 and "BENCH_ALLOW_GROQ" in r.stderr


def test_blocked_cloud_uses_local_and_records_the_model(tmp_path, take_env):
    paths = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            paths.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["model"] == "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
            assert body["raw"] is True
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"model":"local-actual-model","response":"Send the report on Monday.","done_reason":"stop"}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    conf = tmp_path / "config/voxtype/postprocess.env"
    conf.write_text(f'PP_ORDER="groq"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY="{url}"\nPP_LOCAL_URL="{url}"\nPP_KEEP_ON_CLIPBOARD=0\n')
    block(tmp_path, "groq")
    try:
        out, pill = run_take(tmp_path, take_env)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert paths == ["/api/generate"]
    assert out == "Send the report on Monday."
    assert pill[1] == "local" and pill[3].strip() == "backup"
    hist = tmp_path / "state/voxtype/history.jsonl"
    row = json.loads(wait_for(hist))
    assert row["via"] == "local" and row["model"] == "local-actual-model"
    assert row["cleanup_note"] == "backup" and row["cleanup_reason"] == "primary_blocked"
    assert row["raw"] == "send the report on monday"
    assert row["clean"] == out
    assert row["pp_ms"] >= row["llm_ms"] > 0


def test_slow_groq_goes_straight_to_local(tmp_path, take_env):
    paths = []
    release_proxy = threading.Event()

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            paths.append(self.path)
            if self.path == "/openai/v1/chat/completions":
                release_proxy.wait(4)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"model":"local-fixture","message":{"content":"Send the report on Monday."}}')

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        conf = tmp_path / "config/voxtype"
        (conf / "postprocess.env").write_text(
            f'PP_ORDER="groq local"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY="{url}"\nPP_LOCAL_URL="{url}"\n'
            'PP_LOCAL_MODEL="qwen3:4b-instruct-2507-q4_K_M"\n'
            'PP_GROQ_TIMEOUT_MS=500\nPP_KEEP_ON_CLIPBOARD=0\n')
        # If a direct retry were attempted, record it without going online.
        direct_log = tmp_path / "home/direct"
        _write_exec(tmp_path / "bin/curl", '#!/bin/sh\n'
                    'case "$*" in *https://api.groq.com*) touch "$HOME/direct"; exit 1;; esac\n'
                    'exec /usr/bin/curl "$@"\n')
        try:
            out, pill = run_take(tmp_path, take_env)
        finally:
            release_proxy.set()
            server.shutdown()
            thread.join()
    assert paths == ["/openai/v1/chat/completions", "/api/chat"]
    assert not direct_log.exists()
    assert out == "Send the report on Monday." and pill[1] == "local"
    row = json.loads(wait_for(tmp_path / "state/voxtype/history.jsonl"))
    assert row["cleanup_reason"] == "primary_slow"


def test_provenance_handles_legacy_rows_and_skipped_takes():
    from voxtype_storage import cleanup_provenance, needs_cleanup

    raw = {"via": "passthrough", "cleanup_reason": "budget"}
    assert cleanup_provenance(raw) == ("Typed as heard", "Cleanup ran out of time")
    assert needs_cleanup(raw)
    assert cleanup_provenance({"via": "groq"}) == ("Cleaned by Groq (cloud) · model unrecorded", "")
    assert cleanup_provenance({"via": "local", "model": "S1-mini"}) == ("Cleaned on this computer · S1-mini", "")
    assert cleanup_provenance({"via": "rules", "cleanup_reason": "route_rules"}) == (
        "Cleaned by local rules", "Short take: the rules were enough")
    assert needs_cleanup({"via": "local-partial"})
    assert not needs_cleanup({"via": "rules", "raw": "the the report", "clean": "the report"})
    assert not needs_cleanup({"via": "passthrough", "original_clean": "one", "clean": "One"})


def test_rules_after_a_failed_model_is_not_cleaned_and_says_so():
    from voxtype_storage import cleanup_provenance, needs_cleanup

    failed = {"via": "rules", "cleanup_reason": "provider_blocked", "raw": "the the report", "clean": "The report"}
    assert cleanup_provenance(failed) == ("Typed as heard, after local rules", "A provider was unavailable or rate limited")
    assert needs_cleanup(failed)
    off = {"via": "rules", "cleanup_reason": "model_disabled"}
    assert cleanup_provenance(off) == ("Cleaned by local rules", "Model disabled for this destination")
    assert not needs_cleanup(off)


@pytest.mark.parametrize("reply", [":\n\nSend the report on Monday.", ",\n\nSend the report on Monday.",
                                   "---\n\nSend the report on Monday."])
def test_a_leading_line_of_only_punctuation_is_not_typed(tmp_path, take_env, reply):
    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"message": {"content": reply}, "done_reason": "stop"}).encode())

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    conf = tmp_path / "config/voxtype/postprocess.env"
    conf.write_text(
        f'PP_ORDER="local"\nPP_LOCAL_URL="http://127.0.0.1:{server.server_port}"\n'
        'PP_LOCAL_MODEL="qwen3:4b-instruct-2507-q4_K_M"\nPP_KEEP_ON_CLIPBOARD=0\n'
    )
    try:
        out, _ = run_take(tmp_path, take_env)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert out == "Send the report on Monday."


def test_a_long_take_keeps_a_slow_groq_answer_over_a_failed_local_hedge(tmp_path, take_env):
    """A 70-word take used to give Groq 1.4 s and then a CPU model that could not read the prompt
    in time, so a Groq answer at 2 s was lost and the take typed raw (2026-12-02). Now the local
    model races Groq in short chunks; when its chunks are refused, Groq's answer still wins."""
    paths = []
    words = ("we should send the report on monday after the review " * 7).split()[:70]
    cleaned = " ".join(words).capitalize() + "."

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            paths.append(self.path)
            if self.path == "/openai/v1/chat/completions":
                time.sleep(2.0)
                body = json.dumps({"model": "groq-fixture",
                                   "choices": [{"message": {"content": cleaned}}]}).encode()
            else:
                body = b'{"model":"local-fixture","message":{"content":"local"}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        (tmp_path / "config/voxtype/postprocess.env").write_text(
            f'PP_ORDER="groq local"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY="{url}"\nPP_LOCAL_URL="{url}"\n'
            'PP_LOCAL_MODEL="qwen3:4b-instruct-2507-q4_K_M"\n'
            'PP_LOCAL_RESERVE_MS=2500\nPP_KEEP_ON_CLIPBOARD=0\nPP_STREAM=0\n')
        try:
            out, pill = run_take(tmp_path, take_env, text=" ".join(words))
        finally:
            server.shutdown()
            thread.join()
    assert paths[0] == "/openai/v1/chat/completions"
    assert set(paths[1:]) <= {"/api/chat"}  # the hedge's chunks, each refused by the gate
    assert out == cleaned and pill[1] == "groq"


def test_refused_key_skips_transport_and_logs_backup_attempt(tmp_path, take_env, cloud, monkeypatch):
    url, paths = cloud
    conf = tmp_path / "config/voxtype"
    (conf / "postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="mistral groq"\nPP_ROUTE_POLICY=order\n'
        f'PP_GROQ_PROXY={url}\n')
    with (conf / "secrets.env").open("a") as f:
        f.write("MISTRAL_API_KEY=synthetic_fixture\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    providers = _load_module("refused_fixture_pool", LIBEXEC / "shuush_providers.py")
    providers.record("MISTRAL_API_KEY", "mistral", 401)
    assert "block mistral" in (tmp_path / "state/shuush/providers-pool").read_text()
    _, result = run_take(tmp_path, take_env)
    assert result[1] == "groq" and paths == ["/openai/v1/chat/completions"]
    log = (tmp_path / "rt/voxtype/pp.log").read_text()
    assert "provider=mistral" not in log
    assert "provider=groq route=proxy start_ms=" in log
    assert "provider=groq route=proxy first_byte_s=" in log and "http=200 rc=0" in log
    assert re.search(r"provider=groq gate=(accepted|restored)", log)
    assert "field_available=0  draft_available=0  context_included=0  reason_omitted=disabled" in log
    assert "Send the report" not in log


def test_the_cleanup_skips_a_refused_key_until_secrets_env_changes(tmp_path, take_env, cloud, monkeypatch):
    url, paths = cloud
    conf = tmp_path / "config/voxtype"
    (conf / "postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="groq"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\n')
    with (conf / "secrets.env").open("a") as f:
        f.write("GROQ_API_KEY=synthetic_fixture\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    providers = _load_module("latched_fixture_pool", LIBEXEC / "shuush_providers.py")
    providers.record("GROQ_API_KEY", "groq", 401)
    pool_file = (tmp_path / "state/shuush/providers-pool").read_text()
    assert f"block groq {providers.AUTH_BLOCK_UNTIL} key {providers.secrets_stamp()}" in pool_file
    _, result = run_take(tmp_path, take_env)
    assert paths == [] and result[1] == "passthrough"
    _touch_secrets(tmp_path)
    # The pool file still has the old line; the cleanup sees it is for old credentials.
    assert (tmp_path / "state/shuush/providers-pool").read_text() == pool_file
    _, result = run_take(tmp_path, take_env)
    assert paths == ["/openai/v1/chat/completions"] and result[1] == "groq"
