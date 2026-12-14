"""The route policy (owner decision 2026-12-15): rules for short takes, the
local model for the rest, the cloud only as a fallback for a long prompt to an
agent, inside one deadline per take; PP_OFFLINE keeps every path local. Also
the doctor's route report, the install marker and the self-corrections the
rules missed before 2026-12-15. Synthetic text and loopback fakes only."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_dictation_pass import LIBEXEC
from test_local_hedge import fakes  # noqa: F401  (fixture)
from test_providers import take_env  # noqa: F401  (fixture)

sys.path.insert(0, str(LIBEXEC))
import shuush_format as fmt  # noqa: E402
import shuush_local_hedge as hedge  # noqa: E402
import shuush_route as route  # noqa: E402
import voxtype_pp_gate as gate  # noqa: E402

T3 = {"address": "0xe0", "class": "com.t3tools.t3code", "title": "T3 Code", "pid": 4242}
TWELVE = "please send the quarterly report to the whole design team on monday"
LONG = ("we should split the cleanup router into a small policy module so that the doctor and the "
        "script agree on every route and then write tests that pin the table for short takes long "
        "prompts edits and the offline switch before we touch the provider order again")
CLOSED = "http://127.0.0.1:9"


def _configure(tmp_path, fakes, extra="", local_url=None):
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f'PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_STREAM=0\nPP_LOCAL_PREWARM=0\n'
        f'PP_GROQ_PROXY={fakes["cloud_url"]}\nPP_LOCAL_URL="{local_url or fakes["local_url"]}"\n'
        f'PP_LOCAL_MODEL="chat-model:test"\n{extra}')


def _take(tmp_path, env, text, mode="default", win=None, **more):
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True, exist_ok=True)
    if win is not None:
        (rt / "target_window").write_text(json.dumps(win))
    t0 = time.monotonic()
    r = subprocess.run([str(Path(env["TEST_SCRIPTS"]) / "voxtype-postprocess.sh"), mode], input=text,
                       capture_output=True, text=True, env=dict(env, VOXTYPE_STREAM_OUTPUT="0", **more),
                       timeout=30, check=True)
    ms = (time.monotonic() - t0) * 1000
    res = rt / "pp_result"
    via = res.read_text().split(" ")[1] if res.exists() else ""
    return r.stdout, via, ms, (rt / "pp.log").read_text()


# ── The route ────────────────────────────────────────────────────────────

def test_a_short_take_never_reaches_a_model(tmp_path, take_env, fakes):
    _configure(tmp_path, fakes, 'PP_ORDER="local groq"\n')
    out, via, _, log = _take(tmp_path, take_env, "send it to mike")
    assert via == "rules" and out.strip() == "Send it to mike."
    assert fakes["local_calls"] == [] and fakes["cloud_calls"] == 0
    assert "route  rules (short)" in log


def test_a_cloud_first_order_is_tried_local_first(tmp_path, take_env, fakes):
    _configure(tmp_path, fakes, 'PP_ORDER="groq local"\n')
    _out, via, _, _ = _take(tmp_path, take_env, TWELVE)
    assert via == "local" and fakes["cloud_calls"] == 0 and len(fakes["local_calls"]) == 1


def test_the_order_policy_keeps_the_order_as_written(tmp_path, take_env, fakes):
    _configure(tmp_path, fakes, 'PP_ORDER="groq local"\nPP_ROUTE_POLICY=order\nPP_HEDGE_MS=0\n')
    _out, via, _, _ = _take(tmp_path, take_env, TWELVE)
    assert via == "groq" and fakes["local_calls"] == []


def test_an_interactive_take_has_one_deadline_and_no_cloud(tmp_path, take_env, fakes):
    fakes["local_delay"] = 5.0
    _configure(tmp_path, fakes, 'PP_ORDER="local groq"\nPP_INTERACTIVE_BUDGET_MS=1200\nPP_LOCAL_TIMEOUT=6\n')
    out, via, ms, _ = _take(tmp_path, take_env, TWELVE)
    assert fakes["cloud_calls"] == 0
    assert via in ("rules", "passthrough") and "quarterly report" in out
    # The local model's own 6 s cap and the cloud never stretch it past the budget.
    assert ms < 1200 + 1800, ms


def test_a_long_agent_prompt_falls_back_inside_the_same_deadline(tmp_path, take_env, fakes):
    fakes["local_delay"] = 8.0
    fakes["cloud_text"] = LONG[0].upper() + LONG[1:] + "."
    _configure(tmp_path, fakes, 'PP_ORDER="local groq"\nPP_BUDGET_MS=5000\nPP_CLOUD_RESERVE_MS=2500\n')
    _out, via, ms, log = _take(tmp_path, take_env, LONG, win=T3)
    assert via == "groq" and fakes["cloud_calls"] == 1
    assert "provider=groq gate=accepted" in log
    assert ms < 5000 + 1800, ms


def test_offline_keeps_every_path_on_this_computer(tmp_path, take_env, fakes):
    _configure(tmp_path, fakes, 'PP_ORDER="groq local"\nPP_OFFLINE=1\nPP_CLOUD_FALLBACK=any\n'
                                'PP_SPEC_PROVIDER=primary\nPP_FAST_MODEL=fast\n', local_url=CLOSED)
    _take(tmp_path, take_env, LONG, win=T3)
    _take(tmp_path, take_env, TWELVE)
    (tmp_path / "rt/voxtype/command_selection").write_text("send me the file now")
    _take(tmp_path, take_env, "make this more polite", mode="command")
    _take(tmp_path, take_env, TWELVE, PP_SPEC_ROLE="segment", PP_WORKER_CLEANUP="1")
    _take(tmp_path, take_env, TWELVE, PP_REPLAY_LOCAL="1", PP_NO_HISTORY="1")
    assert fakes["cloud_calls"] == 0


def _shell_order(order: str, offline: str = "0", policy: str = "local-first") -> list[str]:
    script = (LIBEXEC / "voxtype-postprocess.sh").read_text()
    body = script[script.index("route_policy() {"):]
    body = body[:body.index("\n}\n") + 3]
    cloud = re.search(r'^CLOUD_PROVIDERS="[^"]*"', script, re.M)[0]
    r = subprocess.run(["bash", "-c", f'{cloud}\n{body}\nPP_ORDER="$1" PP_OFFLINE="$2" PP_ROUTE_POLICY="$3"\n'
                                      'route_policy; printf "%s" "$PP_ORDER"', "sh", order, offline, policy],
                       capture_output=True, text=True, check=True)
    return r.stdout.split()


@pytest.mark.parametrize("order,offline,policy", [
    ("local", "0", "local-first"), ("local groq", "0", "local-first"), ("groq local", "0", "local-first"),
    ("groq", "0", "local-first"), ("groq openrouter local", "0", "local-first"), ("offline", "0", "local-first"),
    ("groq local", "0", "order"), ("groq", "0", "order"), ("groq local", "1", "local-first"),
    ("groq", "1", "local-first"), ("local groq", "yes", "order"),
])
def test_the_doctor_reports_the_order_the_script_takes(order, offline, policy):
    env = {"PP_ORDER": order, "PP_OFFLINE": offline, "PP_ROUTE_POLICY": policy}
    assert route.effective(env)["order"] == _shell_order(order, offline, policy)


# ── The doctor ───────────────────────────────────────────────────────────

def test_options_shuush_never_read_are_named_without_their_values():
    env = {"PP_ORDER": "local groq", "PP_SMART_ROUTE": "secret-ish-1", "PP_SMART_LOCAL_WORDS": "12",
           "PP_NOT_A_THING": "value", "PP_LOCAL_MODEL": "m", "GROQ_API_KEY": "gsk_x"}
    o = route.options(env)
    assert set(o["deprecated"]) == {"PP_SMART_ROUTE", "PP_SMART_LOCAL_WORDS"}
    assert o["ignored"] == ["PP_NOT_A_THING"]
    assert "PP_ORDER" in o["recognised"] and "GROQ_API_KEY" not in json.dumps(o)
    checks = {c["id"]: c for c in route.checks(env)}
    text = json.dumps(checks)
    assert checks["options"]["status"] == "warn"
    assert "secret-ish-1" not in text and "gsk_x" not in text and '"value"' not in text


@pytest.mark.parametrize("env,status,says", [
    ({"PP_ORDER": "local groq"}, "ok", "Groq only for prompts of 40+ words to an agent"),
    ({"PP_ORDER": "groq local"}, "warn", "lists Groq first"),
    ({"PP_ORDER": "local"}, "ok", "local only"),
    ({"PP_ORDER": "groq local", "PP_OFFLINE": "1"}, "ok", "offline"),
    ({"PP_ORDER": "groq local", "PP_ROUTE_POLICY": "order"}, "warn", "cloud-first"),
])
def test_the_local_first_line_says_what_the_order_does(env, status, says):
    c = next(c for c in route.checks(env) if c["id"] == "local_first")
    assert c["status"] == status and says in c["label"]
    assert "local-first (PP_ORDER=\"groq" not in c["label"]


def test_the_route_table_names_rules_local_and_the_fallback():
    r = route.effective({"PP_ORDER": "local groq"})
    goes = {x["take"].split(" (")[0]: x["goes_to"] for x in r["routes"]}
    assert goes["up to 8 words the rules finish"] == "rules"
    assert "then Groq" in goes["a prompt of 40+ words to an agent"]
    assert "Groq" not in goes["everything else: corrections the rules leave, lists, fillers, longer takes, email, docs"]
    assert "qwen" not in json.dumps(r).lower()


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    return subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def test_the_doctor_says_when_the_installed_copy_lags_the_checkout(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _git(src, "init", "-q")
    (src / "a").write_text("1")
    _git(src, "add", "a")
    first = _git(src, "commit", "-qm", "one")
    prefix = tmp_path / "prefix"
    (prefix / "libexec").mkdir(parents=True)
    (prefix / "install.json").write_text(json.dumps(
        {"commit": first, "commit_date": "2026-12-15T00:00:00+00:00", "source": str(src), "dirty": False}))
    assert route.install(prefix / "libexec")["status"] == "ok"
    (src / "a").write_text("2")
    _git(src, "commit", "-qam", "two")
    lag = route.install(prefix / "libexec")
    assert lag["status"] == "warn" and "1 commit behind the checkout" in lag["label"]
    (prefix / "install.json").unlink()
    assert "no version marker" in route.install(prefix / "libexec")["label"]


def test_install_writes_the_version_marker():
    text = (Path(__file__).resolve().parent.parent / "install.sh").read_text()
    assert '"$PREFIX/install.json"' in text and "rev-parse" in text


# ── Self-corrections the rules used to append ────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("let's meet on Tuesday, no wait, I meant Wednesday", "let's meet on Wednesday"),
    ("Let's meet on Tuesday. No wait, I meant Wednesday.", "Let's meet on Wednesday."),
    ("let's meet on Tuesday no wait I meant Wednesday", "let's meet on Wednesday"),
    ("we need three servers, no wait, I mean four servers", "we need four servers"),
    ("I'll be there at 5, uh no wait, 6", "I'll be there at 6"),
    ("the price is 40 dollars, oh sorry, 50 dollars", "the price is $50"),
    ("set the timeout to 30 seconds, scratch that, 60 seconds", "Set the timeout to 60 seconds"),
    ("deploy to staging, no, production", "deploy to production"),
    ("book a table for four people, no, six people", "book a table for six people"),
    ("call it version 2, no, version 3", "call it version 3"),
    ("Ping Sarah about the PR, wait, ping Priya about the PR.", "Ping Priya about the PR."),
    ("the demo is on Tuesday, no, not Tuesday, Wednesday", "the demo is on Wednesday"),
    ("add three cups of flour, no, not three, two cups", "add two cups of flour"),
    ("the meeting is at 3 PM, not 3, 4 PM", "the meeting is at 4 PM"),
    ("Let's name it Falcon. Actually, scratch that, let's call it Osprey.", "Let's call it Osprey."),
    ("Reply to Tanvi and say yes. Wait, no, say maybe.", "Reply to Tanvi and say maybe."),
    ("the budget is 5,000 dollars, I mean 6,000 dollars", "the budget is $6,000"),
    ("put the logs in slash var slash log, actually make that slash tmp", "put the logs in /tmp"),
    ("the error is on line 88 of main dot py, no wait, line 98", "the error is on line 98 of main.py"),
])
def test_a_correction_replaces_what_it_corrects(heard, want):
    assert fmt.pre_llm(heard) == want


@pytest.mark.parametrize("heard", [
    "Is the build green? No, it's red.",
    "Did they ship it? No, they're still testing.",
    "no, I don't think that's a good idea",
    "wait, did you push the fix?",
    "we waited, no one came",
    "say no to the meeting, then wait for their reply",
    "we ship Tuesday, not Wednesday",
    "it's not Monday, it's Tuesday",
    "it's 4, not 5",
    "Thanks. No, really, it was great.",
    "I said no, no, no.",
    "Is it yes, no, or maybe?",
    "I mean no harm",
])
def test_no_and_wait_used_as_words_are_left_alone(heard):
    assert fmt.backtrack(heard) == heard
    assert not fmt.pending_correction(heard)


@pytest.mark.parametrize("heard,model,keeps,drops", [
    # S1-mini resolved these; the gate used to put the old words back.
    ("ask Ananya to review it, sorry, I mean Kavya", "Ask Kavya to review it.", "Kavya", "Ananya"),
    ("can you make the button red, sorry, I meant blue", "Can you make the button blue?", "blue", "red"),
])
def test_the_gate_accepts_a_model_that_resolved_a_correction(heard, model, keeps, drops):
    out = gate.constrain(fmt.pre_llm(heard), model)
    assert keeps in out and drops not in out


def test_a_correction_opening_a_sentence_stays_in_its_chunk():
    t = ("We should plan the launch party for the whole team and invite everyone from design and sales. "
         "Book the big room on Tuesday. No wait, I meant Wednesday. Also order pizza for twenty people.")
    parts = [c for c, _ in hedge.chunks(t, 12)]
    assert any("Tuesday" in c and "Wednesday" in c for c in parts)


@pytest.mark.parametrize("cases,corrections,negatives", [
    ("selfcorrect-heldout-2026-12-15.jsonl", 40, 21),
    ("selfcorrect-blind-2026-12-15.jsonl", 21, 10),
])
def test_the_rules_hold_their_self_correction_scores(cases, corrections, negatives):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "eval"))
    import selfcorrect_bench as bench
    rows = bench.run(Path(__file__).resolve().parent.parent, bench.ev.load_cases(bench.CASES.with_name(cases)))["rows"]
    assert sum(r["pass"] for r in rows if r["cat"] == "correction") >= corrections
    assert sum(r["pass"] for r in rows if r["cat"] == "negative") == negatives
