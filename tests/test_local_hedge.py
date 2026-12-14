"""The local model as a hedge beside a slow cloud call, and a long take's chunked fallback."""
import json
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_dictation_pass import LIBEXEC
from test_providers import take_env  # noqa: F401  (fixture)

sys.path.insert(0, str(LIBEXEC))
import shuush_local_hedge as hedge  # noqa: E402


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def fakes():
    """A cloud proxy and an Ollama, each with a delay, status and loaded flag the test sets."""
    state = {"cloud_delay": 0.0, "cloud_status": 200, "local_delay": 0.0, "loaded": True, "ps": True,
             "cloud_calls": 0, "local_calls": [], "cloud_text": "Send the report on Monday."}

    class Cloud(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            state["cloud_calls"] += 1
            time.sleep(state["cloud_delay"])
            try:
                self.send_response(state["cloud_status"])
                self.end_headers()
                if state["cloud_status"] == 200:
                    self.wfile.write(json.dumps(
                        {"choices": [{"message": {"content": state["cloud_text"]}}]}).encode())
            except OSError:
                pass

        def log_message(self, *_):
            pass

    class Ollama(BaseHTTPRequestHandler):
        def do_GET(self):
            if not state["ps"]:
                self.send_response(404)
                self.end_headers()
                return
            models = [{"name": "qwen3:1.7b", "model": "qwen3:1.7b"}] if state["loaded"] else []
            body = json.dumps({"models": models}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            said = re.search(r"<dictation>(.*)</dictation>", req["messages"][-1]["content"], re.S)[1]
            state["local_calls"].append(said)
            time.sleep(state["local_delay"])
            bad = state.get("local_bad")
            text = said[:1].upper() + said[1:]
            if state.get("local_reply") or (bad and bad in said):
                text = state.get("local_reply") or "ok"
            text = text if text.rstrip().endswith((".", "?", "!")) else text.rstrip() + "."
            body = json.dumps({"message": {"content": text}, "done_reason": "stop"}).encode()
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *_):
            pass

    cloud, ollama = _serve(Cloud), _serve(Ollama)
    state["cloud_url"] = f"http://127.0.0.1:{cloud.server_port}"
    state["local_url"] = f"http://127.0.0.1:{ollama.server_port}"
    yield state
    for server in (cloud, ollama):
        server.shutdown()
        server.server_close()


def _configure(tmp_path, fakes, extra=""):
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER="groq local"\nPP_ROUTE_POLICY=order\nPP_STREAM=0\n'
        f'PP_GROQ_PROXY={fakes["cloud_url"]}\nPP_LOCAL_URL="{fakes["local_url"]}"\n'
        f'PP_LOCAL_MODEL="qwen3:1.7b"\nPP_HEDGE_MS=300\nPP_LOCAL_PREWARM=0\n{extra}')


def _take(tmp_path, env, text):
    t0 = time.monotonic()
    # Streaming types as it goes and is never raced; a take with a target never streams.
    r = subprocess.run([str(Path(env["TEST_SCRIPTS"]) / "voxtype-postprocess.sh")], input=text,
                       capture_output=True, text=True, env=dict(env, VOXTYPE_STREAM_OUTPUT="0"),
                       timeout=30, check=True)
    ms = (time.monotonic() - t0) * 1000
    via = (tmp_path / "rt/voxtype/pp_result").read_text().split(" ")[1]
    log = (tmp_path / "rt/voxtype/pp.log").read_text()
    hedge_lines = re.findall(r"hedge  winner=\S+ cloud_ms=\S+ local_ms=\S+ local_rc=\S+ words=\d+", log)
    return r.stdout, via, ms, hedge_lines


def test_a_slow_cloud_call_is_hedged_by_the_local_model(tmp_path, take_env, fakes):
    fakes["cloud_delay"] = 2.0
    _configure(tmp_path, fakes)
    out, via, ms, lines = _take(tmp_path, take_env, "send the report on monday")
    assert via == "local" and out.strip() == "Send the report on Monday."
    assert len(fakes["local_calls"]) == 1 and lines and "winner=local" in lines[0]
    # Not the cloud's 2 s, nor its 2.5 s cap: the race ended before the cloud answered.
    # (The race's own times, not the wall clock, which a loaded machine stretches.)
    assert "cloud_ms=-" in lines[0]
    assert int(re.search(r"local_ms=(\d+)", lines[0])[1]) < 1500, (lines[0], ms)


def test_a_fast_cloud_answer_cancels_the_hedge(tmp_path, take_env, fakes):
    _configure(tmp_path, fakes)
    out, via, _, lines = _take(tmp_path, take_env, "send the report on monday")
    assert via == "groq" and out.strip() == "Send the report on Monday."
    time.sleep(0.5)  # past the hedge delay: the local model was never asked
    assert fakes["local_calls"] == [] and "winner=groq" in lines[0]


def test_a_failed_cloud_call_starts_the_local_model_at_once(tmp_path, take_env, fakes):
    fakes["cloud_status"] = 500
    _configure(tmp_path, fakes, "PP_HEDGE_MS=5000\n")
    out, via, ms, _ = _take(tmp_path, take_env, "send the report on monday")
    assert via == "local" and out.strip() == "Send the report on Monday."
    assert ms < 4000, ms


def test_a_cold_local_model_is_never_waited_for(tmp_path, take_env, fakes):
    fakes["loaded"] = False
    fakes["cloud_status"] = 500
    _configure(tmp_path, fakes)
    out, via, ms, lines = _take(tmp_path, take_env, "send the report on monday")
    assert fakes["local_calls"] == [] and via != "local"
    assert out.strip().lower().startswith("send the report on monday")
    assert ms < 3000, ms
    assert "local_rc=3" in lines[0]


def test_a_server_that_cannot_list_its_models_is_still_asked(tmp_path, take_env, fakes):
    fakes["ps"] = False
    fakes["cloud_status"] = 500
    _configure(tmp_path, fakes)
    out, via, _, _ = _take(tmp_path, take_env, "send the report on monday")
    assert via == "local" and out.strip() == "Send the report on Monday."


def test_a_long_take_gets_a_chunked_local_fallback(tmp_path, take_env, fakes):
    fakes["cloud_status"] = 500
    _configure(tmp_path, fakes, "PP_LOCAL_MAX_WORDS=16\n")
    said = ("we should ship the build on friday after the review. "
            "the release notes still need a final pass from the team. "
            "after that we can tag it and send the link to everyone on the list.")
    out, via, _, _ = _take(tmp_path, take_env, said)
    assert via == "local" and len(fakes["local_calls"]) == 3
    assert out.strip().startswith("We should ship the build on Friday after the review.")
    assert "The release notes" in out and "After that we can tag it" in out


def test_a_slow_long_take_keeps_the_chunks_it_missed_as_heard(tmp_path, take_env, fakes):
    fakes["cloud_status"] = 500
    fakes["local_delay"] = 0.9
    _configure(tmp_path, fakes, "PP_LOCAL_MAX_WORDS=16\nPP_BUDGET_MS=2600\nPP_LOCAL_RESERVE_MS=0\n")
    said = ("we should ship the build on friday after the review. "
            "the release notes still need a final pass from the team. "
            "after that we can tag it and send the link to everyone on the list.")
    out, via, ms, _ = _take(tmp_path, take_env, said)
    assert ms < 4000, ms
    words = out.lower().replace(".", "").split()
    assert words == said.replace(".", "").split()  # every word typed, cleaned or as heard
    assert out.count(". ") >= 1 and out != said  # the first chunk at least came back cleaned
    assert via == "local" and out.startswith("We should ship")
    log = (tmp_path / "rt/voxtype/pp.log").read_text()
    assert "winner=local" in log


def test_a_bad_local_answer_never_beats_a_slower_cloud_answer(tmp_path, take_env, fakes):
    fakes["cloud_delay"] = 1.5
    _configure(tmp_path, fakes, "PP_LOCAL_MAX_WORDS=16\n")
    said = ("we should ship the build on friday after the review "
            "the release notes still need a final pass from the team")
    fakes["cloud_text"] = said[:1].upper() + said[1:] + "."
    # Every chunk comes back as one word; the gate could rebuild each from the heard words.
    fakes["local_reply"] = "ok"
    out, via, _, lines = _take(tmp_path, take_env, said)
    assert via == "groq" and out.strip() == fakes["cloud_text"]
    assert fakes["local_calls"] and "winner=groq" in lines[0]


def test_a_held_partial_local_answer_is_typed_when_the_cloud_fails(tmp_path, take_env, fakes):
    fakes["cloud_delay"] = 1.2
    fakes["cloud_status"] = 500
    fakes["local_bad"] = "release"  # the middle chunk comes back unusable and stays as heard
    _configure(tmp_path, fakes, "PP_LOCAL_MAX_WORDS=16\n")
    said = ("we should ship the build on friday after the review. "
            "the release notes still need a final pass from the team. "
            "after that we can tag it and send the link to everyone on the list.")
    out, via, ms, lines = _take(tmp_path, take_env, said)
    assert via == "local" and out.startswith("We should ship the build on Friday")
    assert "release notes still need" in out and "After that we can tag it" in out
    assert ms >= 1100, ms  # held for the cloud call, not typed at once
    assert "winner=local" in lines[0]


def test_chunks_keep_whole_sentences_and_their_separators():
    text = "One two three. Four five six seven?\nEight nine ten eleven twelve thirteen fourteen."
    parts = hedge.chunks(text, 5)
    assert "".join(c + s for c, s in parts) == text
    assert [c for c, _ in parts] == ["One two three.", "Four five six seven?",
                                     "Eight nine ten eleven twelve", "thirteen fourteen."]


def test_a_chunk_drops_the_screen_context_but_keeps_hints():
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "<hints>a -> b</hints>\n<screen>lots</screen>\n<dictation>x</dictation>"}]
    out = hedge.with_dictation(msgs, "chunk", True)
    assert out[-1]["content"] == "<hints>a -> b</hints>\n<dictation>chunk</dictation>"
    assert msgs[-1]["content"].endswith("<dictation>x</dictation>")


