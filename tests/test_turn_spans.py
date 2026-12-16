"""Every attempt is a span: provider, attempt number, start and end on one
monotonic clock, outcome, Ollama's load time; `unexplained_ms` is key up to
text minus what the spans cover. Loopback fakes only; no take text in any of it."""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_dictation_pass import LIBEXEC, _load_module
from test_speed import box, make_take, model, one_shot, run_final  # noqa: F401  (fixtures)

timing = _load_module("shuush_timing_spans", LIBEXEC / "shuush_timing.py")
stats = _load_module("shuush_stats_spans", LIBEXEC / "shuush_stats.py")

RAW = "we need to fix the login page today and the button too"


# ── The summary: clocks, union, labels ───────────────────────────────────────


def test_spans_overlapping_count_once_and_the_rest_is_unexplained():
    ts = {"key_release": 1000, "transcript_ready": 1200, "delivery_start": 2900, "delivery_done": 3000}
    spans = [
        {"kind": "attempt", "start_ms": 1300, "end_ms": 2300},   # cloud
        {"kind": "attempt", "start_ms": 1800, "end_ms": 2800},   # local, raced beside it
        {"kind": "request", "start_ms": 1850, "end_ms": 2000},   # a chunk inside the local one
    ]
    got = timing.explain(ts, spans)
    # ears 1000-1200, attempts 1300-2800, delivery 2900-3000: gaps 100 + 100.
    assert got == {"release_to_text_ms": 2000, "explained_ms": 1800, "unexplained_ms": 200}


def test_a_span_keeps_numbers_and_fixed_labels_only(tmp_path):
    take = tmp_path / "17"
    take.mkdir()
    timing.record_span(take, {"kind": "attempt", "start_ms": 5, "end_ms": 9, "provider": "local",
                              "outcome": "ok", "verdict": "send the report on monday", "load_ms": 12,
                              "ttfb_ms": None, "route": "x" * 80, "text": "secret words"})
    rec = json.loads((take / "timing.jsonl").read_text())
    assert rec["event"] == "span" and rec["take_id"] == "17"
    assert rec["span"] == {"kind": "attempt", "start_ms": 5, "end_ms": 9, "provider": "local",
                           "outcome": "ok", "load_ms": 12, "ttfb_ms": None}
    timing.record_span(take, {"kind": "words", "start_ms": 1, "end_ms": 2})
    timing.record_span(take, {"kind": "stage", "start_ms": 3, "end_ms": 1})
    assert len((take / "timing.jsonl").read_text().splitlines()) == 1


def test_a_shell_span_moves_from_the_wall_clock_to_the_monotonic_one(tmp_path):
    take = tmp_path / "18"
    take.mkdir()
    wall = time.time_ns() // 1_000_000
    mono = timing.mono_ms()
    with (take / "timing.jsonl").open("a") as f:
        f.write(json.dumps({"take_id": "18", "event": "span", "span": {
            "kind": "stage", "name": "prepare", "start_wall_ms": wall - 300, "end_wall_ms": wall - 250}}) + "\n")
    _ts, meta = timing.read_events(take)
    (span,) = meta["spans"]
    assert abs(span["start_ms"] - (mono - 300)) <= 15 and span["ms"] == 50


def test_nothing_streamed_means_no_first_byte(tmp_path):
    take = tmp_path / "19"
    take.mkdir()
    timing.record_events(take, ["transcript_ready"], ts_ms=100)
    timing.record_events(take, ["cleanup_last_byte"], ts_ms=400)
    doc = timing.summarize(take, write_file=False)
    assert doc["durations_ms"]["cleanup_ttfb_ms"] is None and doc["durations_ms"]["cleanup_ms"] == 300
    assert timing.compact_for_history(doc)["cleanup_ttfb_ms"] is None


def test_a_take_from_before_spans_explains_nothing(tmp_path):
    take = tmp_path / "20"
    take.mkdir()
    timing.record_events(take, ["key_release"], ts_ms=100)
    timing.record_events(take, ["delivery_done"], ts_ms=900)
    assert "unexplained_ms" not in timing.summarize(take, write_file=False)["durations_ms"]


# ── The cleanup records every attempt ────────────────────────────────────────


@pytest.fixture
def slow_local():
    """An Ollama that takes longer than the take gives it, and says how long it loaded."""
    calls = []

    class Ollama(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"models": [{"name": "qwen3:1.7b", "model": "qwen3:1.7b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            time.sleep(state["delay"])
            user = body["messages"][-1]["content"]
            dictation = re.search(r"<dictation>(.*)</dictation>", user, re.S).group(1)
            out = json.dumps({"model": body["model"], "message": {"content": one_shot(dictation)},
                              "done_reason": "stop", "load_duration": 1_234_000_000}).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except OSError:
                pass

        def log_message(self, *_):
            pass

    state = {"delay": 2.0, "calls": calls}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _settled(take, want=("cleanup_last_byte", "delivery_start"), timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ts, _ = timing.read_events(take)
        if all(k in ts for k in want):
            return
        time.sleep(0.05)
    raise AssertionError(f"marks missing: {want}")


def _attempts(take):
    _ts, meta = timing.read_events(take)
    return [s for s in meta.get("spans", []) if s["kind"] == "attempt"]


def test_a_local_timeout_and_the_groq_answer_after_it_are_both_spans(tmp_path, box, model, slow_local):
    url, _ = model
    rt, take = make_take(tmp_path)
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_ORDER="local groq"\nPP_ROUTE_POLICY=order\nPP_CLOUD_FALLBACK=any\n'
        f'PP_GROQ_PROXY={url}\nPP_LOCAL_URL="{slow_local["url"]}"\nPP_LOCAL_MODEL="qwen3:1.7b"\n'
        'PP_LOCAL_TIMEOUT=1\nPP_RULES_MAX_WORDS=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_SPECULATIVE=0\nPP_HEDGE_MS=0\n')
    timing.record_events(take, ["key_release"])
    r = run_final(box, RAW, take)
    assert r.returncode == 0 and r.stdout.strip() == one_shot(RAW)
    _settled(take)
    timing.record_events(take, ["delivery_done"])

    local, groq = _attempts(take)
    assert (local["provider"], local["attempt"], local["outcome"], local["rc"]) == ("local", 1, "timeout", 28)
    assert 900 <= local["ms"] <= 1800
    assert (groq["provider"], groq["attempt"], groq["outcome"]) == ("groq", 2, "ok")
    assert groq["start_ms"] >= local["end_ms"] and groq["ttfb_ms"] is None

    doc = timing.summarize(take)
    names = {s.get("name") for s in doc["spans"] if s["kind"] == "stage"}
    assert {"ears", "prepare", "gate", "delivery"} <= names
    d = doc["durations_ms"]
    assert d["release_to_text_ms"] == d["explained_ms"] + d["unexplained_ms"]
    assert 0 <= d["unexplained_ms"] < d["release_to_text_ms"] - local["ms"]
    hist = timing.compact_for_history(doc)
    assert [a["outcome"] for a in hist["attempts"]] == ["timeout", "ok"]
    assert hist["llm_all_ms"] >= local["ms"] + groq["ms"]
    # The record holds counts and labels, never the take's words.
    blob = (take / "timing.jsonl").read_text() + (take / "timing.json").read_text()
    for word in ("login", "button", "Login"):
        assert word not in blob


def test_the_local_model_answer_carries_its_load_time(tmp_path, box, slow_local):
    slow_local["delay"] = 0.05
    rt, take = make_take(tmp_path)
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_ORDER="local"\nPP_LOCAL_URL="{slow_local["url"]}"\nPP_LOCAL_MODEL="qwen3:1.7b"\n'
        'PP_RULES_MAX_WORDS=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_SPECULATIVE=0\n')
    r = run_final(box, RAW, take)
    assert r.returncode == 0
    _settled(take)
    (only,) = _attempts(take)
    assert (only["provider"], only["outcome"], only["load_ms"], only["rc"]) == ("local", "ok", 1234, 0)


def test_a_long_take_in_chunks_is_one_attempt_with_a_span_per_request(tmp_path, box, slow_local):
    slow_local["delay"] = 0.02
    rt, take = make_take(tmp_path)
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_ORDER="local"\nPP_LOCAL_URL="{slow_local["url"]}"\nPP_LOCAL_MODEL="qwen3:1.7b"\n'
        'PP_RULES_MAX_WORDS=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_SPECULATIVE=0\nPP_LOCAL_MAX_WORDS=8\n')
    raw = "send the report on monday. then check the build and tell me what failed. after that we can look at the logs"
    r = run_final(box, raw, take)
    assert r.returncode == 0
    _settled(take)
    _ts, meta = timing.read_events(take)
    (turn,) = [s for s in meta["spans"] if s["kind"] == "attempt"]
    requests = [s for s in meta["spans"] if s["kind"] == "request"]
    assert turn["chunks"] == len(requests) >= 3 and turn["load_ms"] == len(requests) * 1234
    assert [s["chunk"] for s in requests] == list(range(len(requests)))
    assert all(turn["start_ms"] - 30 <= s["start_ms"] and s["end_ms"] <= turn["end_ms"] + 30 for s in requests)


def test_a_hedge_records_the_loser_too(tmp_path, box, model, slow_local):
    """Groq slow, the local model quick beside it: local wins, Groq is a
    cancelled attempt rather than nothing."""
    url, _ = model
    slow_local["delay"] = 0.05
    rt, take = make_take(tmp_path)
    groq = slow_local["url"]   # the same slow fake answers /api/chat only; groq goes to a server that hangs

    class Hang(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(4)

        def log_message(self, *_):
            pass

    hang = ThreadingHTTPServer(("127.0.0.1", 0), Hang)
    threading.Thread(target=hang.serve_forever, daemon=True).start()
    try:
        (tmp_path / "config/voxtype/postprocess.env").write_text(
            f'PP_SCREEN_CONTEXT=0\nPP_ORDER="groq local"\nPP_ROUTE_POLICY=order\n'
            f'PP_GROQ_PROXY=http://127.0.0.1:{hang.server_port}\nPP_LOCAL_URL="{groq}"\nPP_LOCAL_MODEL="qwen3:1.7b"\n'
            'PP_HEDGE_MS=100\nPP_RULES_MAX_WORDS=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_SPECULATIVE=0\n')
        r = run_final(box, RAW, take)
    finally:
        hang.shutdown()
        hang.server_close()
    assert r.returncode == 0 and r.stdout.strip() == one_shot(RAW)
    _settled(take)
    by = {a["provider"]: a for a in _attempts(take)}
    assert by["local"]["outcome"] == "ok" and by["local"]["route"] == "hedge"
    assert by["groq"]["outcome"] == "cancelled"
    assert by["local"]["start_ms"] >= by["groq"]["start_ms"] + 80


# ── The speculation span ─────────────────────────────────────────────────────


def test_stitch_says_why_speculation_stopped_and_what_it_reused(tmp_path, box, model):
    sp = _load_module("shuush_speed_spans", LIBEXEC / "shuush_speed.py")
    rt, take = make_take(tmp_path)
    first = "we need to fix the login page today"
    sp.save_state(take, {"stopped": "", "segments": [
        {"raw": first, "keys": sp.keys(first), "clean": one_shot(first), "status": "done", "t0": 1, "t1": 2}]})
    r = run_final(box, first + " and the button too", take)
    assert r.returncode == 0
    _settled(take, want=("cleanup_last_byte",))
    _ts, meta = timing.read_events(take)
    (spec,) = [s for s in meta["spans"] if s["kind"] == "spec"]
    assert spec["stopped"] == "none" and spec["words_reused"] == 8 and spec["words_total"] == 12
    assert spec["segments"] == spec["segments_done"] == 1
    (seg,) = [s for s in meta["spans"] if s["kind"] == "spec_attempt"]
    assert (seg["start_ms"], seg["end_ms"], seg["outcome"]) == (1, 2, "ok")


# ── shuush stats latency ─────────────────────────────────────────────────────


def test_stats_show_the_unexplained_wait_and_keep_legacy_rows_apart(tmp_path, capsys):
    rows = [
        {"pp_ms": 900, "llm_ms": 700, "clean": "x"},
        {"pp_ms": 300, "llm_ms": 200, "clean": "y" * 90, "delivery_method": "daemon",
         "timing": {"release_to_done_ms": 800, "cleanup_ms": 300, "unexplained_ms": 40}},
        {"pp_ms": 400, "llm_ms": 250, "clean": "z" * 90, "delivery_method": "daemon",
         "timing": {"release_to_done_ms": 900, "cleanup_ms": 350, "unexplained_ms": 160}},
        {"pp_ms": 500, "llm_ms": 300, "clean": "w" * 90, "delivery_method": "daemon",
         "timing": {"release_to_done_ms": 950, "cleanup_ms": 380}},
    ]
    hist = tmp_path / "history.jsonl"
    hist.write_text("".join(json.dumps(r) + "\n" for r in rows))
    report = stats.analyze(stats.load_rows(hist))
    assert report["with_stage_timing"] == 3 and report["with_spans"] == 2 and report["legacy_rows"] == 1
    assert report["unexplained_within_100ms"] == 1
    assert report["overall"]["metrics"]["cleanup_ms"]["n"] == 3      # the legacy row's pp_ms is not mixed in
    assert report["overall"]["metrics"]["llm_ms"]["n"] == 3
    assert report["overall"]["metrics"]["unexplained_ms"]["n"] == 2
    assert report["legacy"]["pp_ms"]["p50"] == 900
    stats.main(["latency", "--history", str(hist)])
    out = capsys.readouterr().out
    assert "unexplained" in out and "Unexplained wait within 100 ms: 1 of 2" in out
    assert "Legacy rows" in out
