"""Spoken self-corrections ("send it on Tuesday, sorry, I meant Wednesday"):
the rules replace what the cue corrects when only one reading fits, leave the
cue for the local model when more than one does, and the gate lets a model's
correct correction through while keeping a wrong one out. Synthetic text only."""
from __future__ import annotations

import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))

import shuush_format as fmt  # noqa: E402
import shuush_speed as speed  # noqa: E402
import voxtype_pp_gate as gate  # noqa: E402
from test_formatting import _daemon_run  # noqa: E402


# ── The rules: one reading, replaced ─────────────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("send it on tuesday sorry I meant wednesday", "send it on Wednesday"),
    ("send it on Tuesday, sorry, I meant Wednesday", "send it on Wednesday"),
    ("we should use redis for the queue sorry I meant nats for the queue", "we should use nats for the queue"),
    ("use postgres sorry I meant sqlite for the cache", "use sqlite for the cache"),
    ("ping rahul about the deploy no wait ping priya about it", "ping priya about it"),
    ("send the report to the design team sorry I meant the marketing team",
     "send the report to the marketing team"),
    ("book a table for four make that six", "book a table for six"),
    ("the port is 8080 sorry I meant 8081", "the port is 8081"),
    ("move the standup to 10 am no wait 11 am", "move the standup to 11 AM"),
    ("deploy to staging scratch that deploy to production", "Deploy to production"),
    ("Keep this. Remove this. Scratch that! Try again.", "Keep this. Try again."),
    ("Do not, scratch that, do this now.", "Do this now."),
    ("I don't want scratch that I want the red one", "I want the red one"),
    ("call mom tomorrow I mean today", "call mom today"),
    ("set it to blue no wait red", "set it to red"),
    ("send it to rahul I meant to priya", "send it to priya"),
    ("the dog's name is max actually it's milo", "the dog's name is milo"),
    ("make the button green actually make it blue", "make the button blue"),
    ("we meet at the cafe on main street no wait the one on park street",
     "we meet at the cafe on park street"),
    ("email the deck to the board no actually just to priya", "email the deck to priya"),
])
def test_an_unambiguous_correction_keeps_only_the_new_words(heard, want):
    assert fmt.pre_llm(heard) == want


# ── The rules: more than one reading, left for the model ─────────────────

@pytest.mark.parametrize("heard", [
    # Redis or the queue?
    "we should use redis for the queue I mean nats",
    # The design team, or the report?
    "send the report to the design team sorry I meant marketing",
    # "actually" in front of a bare word: emphasis or a correction.
    "use postgres, actually, sqlite",
])
def test_an_ambiguous_correction_is_left_as_said_for_the_model(heard):
    assert fmt.backtrack(heard) == heard
    assert fmt.pending_correction(heard)
    route = speed.route_take(fmt.pre_llm(heard), raw=heard)
    assert route["tier"] == "local" and route["reason"] == "self_correction"
    assert not speed.already_clean(heard[0].upper() + heard[1:] + ".")


# ── Words that only look like a cue ──────────────────────────────────────

FALSE_POSITIVES = [
    "I mean it, this is important",
    "I mean it when I say we ship on Friday",
    "it actually works on the first try",
    "the build actually passed",
    "the test actually fails on CI",
    "there's no wait time at the clinic",
    "there is no wait time on weekends",
    "we have no wait list for the beta",
    "the bus came with no wait at all",
    "please wait no longer than five minutes",
    "sorry I meant to reply earlier",
    "I meant to send it yesterday",
    "I'm sorry I meant no harm",
    "I mean what I say",
    "make that change in the config file",
    "we need to make that work",
    "please make that call tomorrow",
    "actually I think we should ship",
    "sorry about the delay",
    "scratch that off the list",
    "we should not scratch that or move it",
    "Don't scratch that paint.",
    "Don\u2019t scratch that paint.",
    "never strike that line",
    "how do I say scratch that in French",
    "the tax correction applies next month",
]


@pytest.mark.parametrize("heard", FALSE_POSITIVES)
def test_ordinary_sentences_with_cue_words_pass_unchanged(heard):
    assert fmt.backtrack(heard) == heard
    assert not fmt.pending_correction(heard)


@pytest.mark.parametrize("heard", FALSE_POSITIVES)
def test_ordinary_sentences_are_not_routed_as_corrections(heard):
    assert speed.route_take(heard, raw=heard)["reason"] != "self_correction"


@pytest.mark.parametrize("heard", FALSE_POSITIVES[:8])
def test_the_gate_keeps_words_a_model_cut_around_a_false_cue(heard):
    # A model that read the cue as a correction and cut the words around it.
    keys = [t.key for t in gate.tokens(heard)]
    for cue in (["mean"], ["actually"], ["wait"]):
        if cue[0] in keys:
            at = keys.index(cue[0]) + 1
            break
    model = " ".join(t.surface for t in gate.tokens(heard)[at + 1:])
    out = gate.constrain(heard, model)
    assert [t.key for t in gate.tokens(out)] == keys


# ── The gate: a correct correction passes ────────────────────────────────

@pytest.mark.parametrize("heard,model", [
    ("send it on Tuesday, sorry I meant Wednesday", "Send it on Wednesday."),
    ("we should use redis for the queue sorry I meant nats for the queue", "We should use NATS for the queue."),
    ("we should use redis for the queue I mean nats", "We should use NATS for the queue."),
    ("we should use redis for the queue I mean nats", "We should use Redis for the NATS."),
    ("send the report to the design team I mean marketing", "Send the report to the marketing team."),
    ("use postgres sorry I meant sqlite for the cache", "Use SQLite for the cache."),
    ("use postgres actually sqlite", "Use SQLite."),
    ("ping rahul about the deploy no wait ping priya about it", "Ping Priya about it."),
    ("set the timeout to thirty seconds make that forty five", "Set the timeout to 45 seconds."),
    ("send it on Tuesday at noon, sorry I meant Wednesday", "Send it on Wednesday at noon."),
    ("tell sam the build is green no wait tell alex", "Tell Alex the build is green."),
])
def test_the_gate_lets_a_correct_correction_through(heard, model):
    out = gate.constrain(heard, model)
    assert out == model
    assert gate.output_invariants_ok(heard, out)


# ── The gate: a wrong one does not ───────────────────────────────────────

@pytest.mark.parametrize("heard,model,must", [
    # The correction dropped, the old words kept.
    ("send it on Tuesday, sorry I meant Wednesday", "Send it on Tuesday.", "wednesday"),
    ("we should use redis for the queue sorry I meant nats for the queue",
     "We should use Redis for the queue.", "nats"),
    # The new words cut with the cue: "I mean NATS" gone.
    ("we should use redis for the queue I mean nats", "We should use Redis for the queue.", "nats"),
    # Words after the correction lost.
    ("send it on Tuesday sorry I meant Wednesday and cc priya", "Send it on Wednesday.", "priya"),
    # A negation the speaker did not take back.
    ("don't deploy on friday sorry I meant monday", "Deploy on Monday.", "don't"),
    # A number the speaker did not take back.
    ("set the timeout to thirty seconds make that forty five", "Set the timeout to 30 seconds.", "forty"),
    # Both versions typed, the cue cut.
    ("meet on Tuesday sorry I meant Wednesday", "Meet on Tuesday Wednesday.", "meant"),
])
def test_the_gate_keeps_a_wrong_correction_out(heard, model, must):
    out = gate.constrain(heard, model)
    assert out != model or not gate.output_invariants_ok(heard, out)
    assert must in out.lower()


def test_a_model_cannot_swap_in_a_word_nobody_said():
    heard = "we should use redis for the queue I mean nats"
    for model in ("We should use Kafka for the queue.", "We should use NATS for the cache."):
        assert gate.constrain(heard, model) != model


def test_readings_keep_the_new_words_and_everything_outside_the_clause():
    heard = "Ship it today. Use redis for the queue, I mean nats. Then tell sam."
    readings = gate.correction_readings(heard)
    assert "Ship it today. Use nats for the queue. Then tell sam." in readings
    assert all(r.startswith("Ship it today. ") and r.endswith(". Then tell sam.") and "nats" in r
               for r in readings)
    assert gate.correction_readings("it actually works on the first try") == []


# ── Agent, code and chat fields stay one paragraph ───────────────────────

@pytest.mark.parametrize("style", ["agent", "code", "chat"])
def test_a_correction_in_a_single_paragraph_style_stays_one_line(style):
    spec = fmt.style_spec(style, cfg={})
    heard = "we should use redis for the queue sorry I meant nats for the queue new line then restart it"
    pre = fmt.pre_llm(heard, spec["steps"])
    out = fmt.post_llm(fmt.finalize_fallback(fmt.polish(pre), style), heard, style, cfg={}, fallback=True)
    assert "redis" not in out.lower() and "nats for the queue" in out.lower()
    assert out.count("\n") <= 1 and not out.endswith("\n")
    model = "We should use NATS for the queue.\n\n- Then restart it.\n"
    out = fmt.post_llm(model, heard, style, cfg={})
    assert "\n\n" not in out and "- " not in out and not out.endswith("\n")


# ── End to end, through voxtype-postprocess.sh ───────────────────────────

AGENT_FIELD = {"before": "", "after": ""}


def test_rules_only_take_resolves_the_correction(tmp_path):
    out = _daemon_run(tmp_path, "we should use redis for the queue sorry I meant nats for the queue", AGENT_FIELD)
    assert "redis" not in out.lower() and "sorry" not in out.lower()
    assert "nats for the queue" in out.lower()
    assert "\n" not in out


class _FakeModel(http.server.BaseHTTPRequestHandler):
    reply = ""
    seen: list[str] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        type(self).seen.append(body)
        out = json.dumps({"message": {"content": type(self).reply}, "done_reason": "stop"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def _with_model(tmp_path, heard: str, reply: str) -> tuple[str, list[str]]:
    handler = type("Model", (_FakeModel,), {"reply": reply, "seen": []})
    srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        out = _daemon_run(tmp_path, heard, AGENT_FIELD,
                          env_lines=f'PP_ORDER="local"\nPP_LOCAL_URL="{url}"\nPP_LOCAL_MODEL="test"\n')
    finally:
        srv.shutdown()
    return out, handler.seen


def test_an_ambiguous_take_goes_to_the_model_and_its_correction_is_typed(tmp_path):
    out, seen = _with_model(tmp_path, "we should use redis for the queue I mean nats",
                            "We should use NATS for the queue.")
    assert seen and "I mean nats" in seen[-1]
    assert out == "We should use NATS for the queue."


def test_a_model_that_drops_the_correction_is_not_typed(tmp_path):
    out, seen = _with_model(tmp_path, "we should use redis for the queue I mean nats",
                            "We should use Redis for the queue.")
    assert seen
    assert out != "We should use Redis for the queue."
    assert "nats" in out.lower()
