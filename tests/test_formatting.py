"""Formatting around the cleanup model: self-corrections, spoken
punctuation, entities, numbers, lists, destination styles, the field."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests/eval"))

import shuush_format as fmt  # noqa: E402
import voxtype_pp_gate as gate  # noqa: E402


# ── Self-corrections ─────────────────────────────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("Let's book a meeting at 4. No, actually let's do it at 3.30", "Let's book a meeting at 3:30"),
    ("Let's get the cow no actually let's get the dog out", "Let's get the dog out"),
    ("send the invoice on friday no wait monday morning", "send the invoice on Monday morning"),
    ("the deadline is the fifteenth sorry the sixteenth of march", "the deadline is the 16th of March"),
    ("assign the ticket to rahul sorry priya not rahul", "assign the ticket to priya"),
    ("push it to the staging branch scratch that push it to main", "Push it to main"),
    ("we should use postgres I mean sqlite for the local cache", "we should use sqlite for the local cache"),
    ("set the timeout to five seconds no make it ten seconds", "set the timeout to 10 seconds"),
    ("the meeting is in room four oh two wait no four oh three", "the meeting is in room 403"),
    ("I don't want the blue one no wait I want the green one", "I want the green one"),
    ("rename it to load config actually no call it read config", "rename it to read config"),
    ("What is the reason that T3 code or voxtype oh no I mean T3 code or browsers like Zen are slow",
     "What is the reason that T3 code or browsers like Zen are slow"),
    ("it is not blue no wait green", "it is not green"),
    ("Fix the header. Fix the footer. Scratch that", "Fix the header."),
])
def test_self_corrections_keep_the_final_version(heard, want):
    assert fmt.pre_llm(heard) == want


@pytest.mark.parametrize("heard", [
    "I mean it when I say the onboarding flow needs work",
    "sorry for the late reply I was traveling all week",
    "I'm sorry, I can't make it today",
    "it's fine, I mean, we could ship it",
    "Is it actually no longer supported",
    "Can you actually check if the build passes on CI",
    "we should make that faster",
    "the correction is applied on save",
    "No wait, that is wrong",
    "send it to John not Jane",
])
def test_words_that_only_look_like_corrections_stay(heard):
    assert fmt.backtrack(heard) == heard


def test_a_correction_never_reaches_past_its_sentence():
    heard = "We shipped the parser yesterday. The docs are late. Use the blue theme no wait the dark theme"
    out = fmt.backtrack(heard)
    assert out == "We shipped the parser yesterday. The docs are late. Use the dark theme"


# ── Spoken punctuation ───────────────────────────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("hey john comma how are you question mark", "Hey john, how are you?"),
    ("first line new line second line", "First line\nSecond line"),
    ("the intro is done new paragraph now the details", "The intro is done\n\nNow the details"),
    ("that's amazing exclamation mark", "That's amazing!"),
    ("the options are red comma green comma and blue period", "The options are red, green, and blue."),
    ("Hey John, comma, how are you", "Hey John, how are you"),
])
def test_spoken_punctuation_becomes_marks(heard, want):
    assert fmt.spoken_punctuation(heard) == want


@pytest.mark.parametrize("heard", [
    "add a comma after the greeting",
    "the trial period ends next week",
    "use a comma separated list",
    "put each item on a new line",
    "I need a new line of credit",
    "is there a question mark at the end",
    "the colon is part of the large intestine",
    "the grace period is over and we start again",
])
def test_punctuation_words_used_as_words_stay(heard):
    assert fmt.spoken_punctuation(heard) == heard


# ── Emails, URLs, paths, flags ───────────────────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("send it to john dot smith at gmail dot com", "send it to john.smith@gmail.com"),
    ("you can reach the team at dev at example dot org", "you can reach the team at dev@example.org"),
    ("the docs are at shuush dot kitsunekode dot in slash docs", "the docs are at shuush.kitsunekode.in/docs"),
    ("open github dot com slash kitsunekode slash shuush", "open github.com/kitsunekode/shuush"),
    ("go to https colon slash slash example dot com slash pricing", "go to https://example.com/pricing"),
    ("edit tilde slash dot config slash voxtype slash config dot toml", "edit ~/.config/voxtype/config.toml"),
    ("check libexec slash voxtype underscore pp underscore gate dot py", "check libexec/voxtype_pp_gate.py"),
    ("the scripts live in package dot json", "the scripts live in package.json"),
    ("the setting is PP underscore screen underscore context", "the setting is PP_SCREEN_CONTEXT"),
    ("run git checkout dash b feat slash formatting", "run git checkout -b feat/formatting"),
    ("docker compose up dash d", "docker compose up -d"),
    ("ls dash la", "ls -la"),
    ("run it with dash dash verbose", "run it with --verbose"),
    ("cd tilde slash projects slash shuush", "cd ~/projects/shuush"),
])
def test_spoken_entities_are_written_out(heard, want):
    assert fmt.entities(heard) == want


@pytest.mark.parametrize("heard", [
    "meet me at noon",
    "look at the dot product",
    "add a dash of salt",
    "the docs are at the usual place",
    "connect the dots slash lines later",
])
def test_ordinary_words_are_not_entities(heard):
    out = fmt.entities(heard)
    assert "@" not in out and ".product" not in out and "-of" not in out


# ── Numbers ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("heard,want", [
    ("it costs twenty five dollars a month", "it costs $25 a month"),
    ("we're at ninety five percent coverage", "we're at 95% coverage"),
    ("the file is about three hundred megabytes", "the file is about 300 MB"),
    ("call me at five thirty pm", "call me at 5:30 PM"),
    ("the standup is at nine am", "the standup is at 9 AM"),
    ("let's meet at five thirty", "let's meet at 5:30"),
    ("the release is on march twenty first", "the release is on March 21"),
    ("the meeting is on the third of december at four pm", "the meeting is on the 3rd of December at 4 PM"),
    ("it was the twenty third attempt", "it was the 23rd attempt"),
    ("set the timeout to one point five seconds", "set the timeout to 1.5 seconds"),
    ("upgrade node to version twenty two", "upgrade node to version 22"),
    ("use Opus five five for the review", "use Opus 5.5 for the review"),
    ("the price went up by fifteen rupees", "the price went up by ₹15"),
    ("it costs ten dollars and fifty cents", "it costs $10.50"),
    ("she came second out of twelve", "she came second out of 12"),
    ("we need two thousand five hundred requests", "we need 2500 requests"),
    ("about forty thousand users", "about 40,000 users"),
    ("open PR three four three", "open PR 343"),
    ("the release slipped to next march", "the release slipped to next March"),
    ("see you on friday", "see you on Friday"),
    ("make it two and a half percent", "make it 2.5%"),
    ("the cache is one and a quarter gigabytes", "the cache is 1.25 GB"),
])
def test_numbers_are_written_as_typed(heard, want):
    assert fmt.numbers(heard) == want


@pytest.mark.parametrize("heard", [
    "I have three things to say",
    "one of them is broken",
    "it runs twenty four seven",
    "a hundred times better",
    "it's two fifty",
    "we march on",
    "may I ask a question",
    "give me a second",
    "I spent three hours on it",
    "it took three and a half hours",
    "two and a half men",
])
def test_numbers_that_read_as_words_stay(heard):
    assert fmt.numbers(heard) == heard


# ── Lists ────────────────────────────────────────────────────────────────

def test_numbered_list_with_a_lead_in():
    heard = "for tomorrow I want to cover three things number one the budget number two hiring number three the launch"
    assert fmt.lists(heard) == ("for tomorrow I want to cover three things:\n1. The budget\n2. Hiring\n"
                                "3. The launch")


def test_ordinal_and_bullet_lists():
    assert fmt.lists("things to pack first the charger second the passport") == \
        "things to pack:\n1. The charger\n2. The passport"
    assert fmt.lists("bullet point fix the login bug bullet point update the docs") == \
        "- Fix the login bug\n- Update the docs"
    assert fmt.lists("two things one the pill flickers and two the history doesn't save") == \
        "two things:\n1. The pill flickers\n2. The history doesn't save"


@pytest.mark.parametrize("heard,want", [
    ("number two remove the duplicate header", "2. Remove the duplicate header"),
    ("item 3, update the docs", "3. Update the docs"),
])
def test_one_item_of_a_list_the_take_continues(heard, want):
    assert fmt.lists(heard) == want


def test_a_number_that_is_not_an_item_stays():
    assert fmt.lists("number two is my favourite") == "number two is my favourite"


@pytest.mark.parametrize("heard", [
    "first I need to fix the build and then we can talk about the release",
    "first sentence arrives now second sentence follows quickly third sentence finishes",
    "she came second in the first round",
    "one more thing two people asked about it",
])
def test_prose_with_ordinals_is_not_a_list(heard):
    assert fmt.lists(heard) == heard


def test_the_gate_accepts_the_spoken_ordinal_back_over_its_digit():
    assert gate.replace_ok(["1"], ["first"], [])


# ── Destination styles ───────────────────────────────────────────────────

@pytest.mark.parametrize("cls,title,mode,want", [
    ("ZapZap", "ZapZap", "chat", "chat"),
    ("zen", "Ishaan Verma - WhatsApp — Zen Browser", "default", "chat"),
    ("zen", "Inbox - Gmail — Zen Browser", "default", "email"),
    ("thunderbird", "Write: Re: invoice", "default", "email"),
    ("zen", "Q3 planning - Google Docs — Zen Browser", "default", "docs"),
    ("zen", "New chat - Claude — Zen Browser", "default", "agent"),
    ("kitty", "✳ Claude Code", "terminal", "agent"),
    ("kitty", "~/Projects/shuush", "terminal", "code"),
    ("com.t3tools.t3code", "T3 Code", "agent", "agent"),
    ("code", "main.py - shuush", "terminal", "code"),
    ("", "", "default", "default"),
])
def test_resolve_style(cls, title, mode, want):
    assert fmt.resolve_style(cls, title, mode, cfg={}) == want


def test_styles_toml_adds_apps_sites_and_overrides(tmp_path):
    toml = tmp_path / "styles.toml"
    toml.write_text('[chat]\nsites = ["mattermost"]\nguide = "Short and lowercase."\n'
                    'shots = [["ok cool", "ok cool"]]\n\n[email]\napps = ["mymail"]\n', encoding="utf-8")
    cfg = fmt.load_style_config(toml)
    assert fmt.resolve_style("firefox", "Town Square | Mattermost", "default", cfg) == "chat"
    assert fmt.resolve_style("mymail", "", "default", cfg) == "email"
    spec = fmt.style_spec("chat", cfg)
    assert spec["guide"] == "Short and lowercase." and spec["shots"] == [["ok cool", "ok cool"]]
    assert any(r["style"] == "chat" and r["custom"] for r in fmt.styles_table(cfg))
    assert fmt.resolve_style("x", "", "default", {"chat": {"apps": ["(unclosed"]}}) == "default"
    (tmp_path / "broken.toml").write_text("[chat\nguide=", encoding="utf-8")
    assert fmt.load_style_config(tmp_path / "broken.toml") == {}


def test_every_style_has_a_guide_and_short_examples():
    for name, spec in fmt.STYLES.items():
        assert spec["guide"].strip(), name
        assert len(spec["shots"]) <= 3, name
        assert all(len(s) == 2 for s in spec["shots"]), name


@pytest.mark.parametrize("style,text,want", [
    ("chat", "Yeah that works for me, see you at 8.", "Yeah that works for me, see you at 8"),
    ("chat", "Are you coming?", "Are you coming?"),
    ("code", "Git status.", "git status"),
    ("code", "Docker compose up -d", "docker compose up -d"),
    ("code", "Git is broken again.", "Git is broken again."),
    ("code", "Find the bug and fix it.", "Find the bug and fix it."),
    ("email", "Hey team, just a quick update. Thanks, Alex.",
     "Hey team,\n\nJust a quick update.\n\nThanks,\nAlex"),
    ("email", "Let me know if that works, thanks again.", "Let me know if that works, thanks again."),
])
def test_post_llm_destination_touches(style, text, want):
    assert fmt.post_llm(text, text, style, cfg={}) == want


def test_fallback_ends_sentences_except_in_chat_and_terminal():
    assert fmt.finalize_fallback("Can you check why the build is failing", "agent") == \
        "Can you check why the build is failing?"
    assert fmt.finalize_fallback("We decided to postpone the launch", "docs") == "We decided to postpone the launch."
    assert fmt.finalize_fallback("see you at 8", "chat") == "see you at 8"
    assert fmt.finalize_fallback("git status now", "code") == "git status now"


def test_entities_keep_their_spelling_through_the_model_and_the_vocabulary():
    heard = "open github.com/kitsunekode/shuush"
    assert fmt.restore_entities("Open GitHub.com/kitsunekode/Shuush.", heard) == "Open github.com/kitsunekode/shuush."
    assert gate.finish("see github.com/kitsunekode and github", ["GitHub"]) == "see github.com/kitsunekode and GitHub"


# ── The field ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,before,after,want", [
    ("And it still crashes.", "I tried restarting the service ", "", "and it still crashes."),
    ("But the tests are flaky.", "The build passed", "", " but the tests are flaky."),
    ("let's sync tomorrow.", "Thanks for the update.", "", " Let's sync tomorrow."),
    ("The deploy logs.", "Can you also check", " before Friday?", " the deploy logs"),
    ("Kubernetes experts about this.", "We should ask ", "", "Kubernetes experts about this."),
    ("thanks for the review.", "Hi Anirudh,\n\n", "", "Thanks for the review."),
    ("Hiring plan delayed to March.", "Notes:\n- budget approved\n- ", "", "hiring plan delayed to March"),
    ("I think so.", "Well", "", " I think so."),
    ("First words.", "", "", "First words."),
])
def test_join_fits_the_text_into_the_field(text, before, after, want):
    assert fmt.join(text, before, after) == want


def test_read_field_refuses_old_big_or_odd_files(tmp_path):
    f = tmp_path / "field_text.json"
    f.write_text(json.dumps({"before": "Hello there", "after": "!"}))
    assert fmt.read_field(str(f)) == ("Hello there", "!")
    old = time.time() - 3600
    os.utime(f, (old, old))
    assert fmt.read_field(str(f)) is None
    f.write_text("[1, 2]")
    assert fmt.read_field(str(f)) is None
    assert fmt.read_field(str(tmp_path / "missing.json")) is None


def _prep(tmp_path, field: dict | None, **extra) -> dict:
    req = {"raw": "anirud can you check the second commit", "mode": "chat", "cls": "zen",
           "title": "Review - Slack", "app_ctx": True, "screen_ctx": True}
    if field is not None:
        p = tmp_path / "field_text.json"
        p.write_text(json.dumps(field))
        req["field_path"] = str(p)
    req.update(extra)
    return gate.prepare_payload(req, clipboard_reader=lambda: None)


def test_prepare_sends_the_field_bounded_and_redacted(tmp_path):
    secret = "sk-" + "a" * 30
    got = _prep(tmp_path, {"before": "x " * 600 + f"token {secret} Thanks @Anirudh\n", "after": "more " * 100})
    assert "‸" in got["field"] and "Anirudh" in got["field"]
    assert secret not in got["field"] and len(got["field"]) < 900
    assert got["join"] is True and got["join_before"].endswith("Anirudh\n")
    assert got["style"] == "chat" and got["style_guide"].startswith("A chat message")
    assert "window: Review - Slack" in got["app"]


def test_field_adds_a_spelling_hint_for_an_unambiguous_identifier(tmp_path, monkeypatch):
    req = {"raw": "deck a map to catch the mismatch", "mode": "terminal", "cls": "com.t3tools.t3code"}
    prepared = _prep(tmp_path, {"before": "DecaMap is ready.", "after": ""}, **req)
    assert '"deck a map" -> DecaMap' in prepared["hints"]
    assert "decamap" in prepared["screen_terms"].split()
    assert "DecaMap" not in prepared["hard"]
    monkeypatch.setenv("PP_SCREEN_TERMS", prepared["screen_terms"])
    assert gate.constrain(prepared["hard"], "DecaMap to catch the mismatch") == "DecaMap to catch the mismatch"
    ambiguous = _prep(tmp_path, {"before": "DecaMap and DeckAMap are ready.", "after": ""}, **req)
    assert "DecaMap" not in ambiguous["hints"] and "DeckAMap" not in ambiguous["hints"]
    assert ambiguous["hard"].startswith("DeckAMap to catch")  # the letters said are one visible spelling


def test_private_takes_never_read_the_field(tmp_path):
    got = _prep(tmp_path, {"before": "hunter2", "after": ""}, atspi_password=True)
    assert set(got) == {"private_why"}
    got = _prep(tmp_path, {"before": "hunter2", "after": ""}, cls="org.keepassxc.KeePassXC")
    assert set(got) == {"private_why"}


def test_no_screen_context_means_no_field(tmp_path):
    got = _prep(tmp_path, {"before": "Thanks @Anirudh", "after": ""}, screen_ctx=False)
    assert got["field"] == "" and got["join"] is False
    got = _prep(tmp_path, {"before": "Thanks @Anirudh", "after": ""}, app_ctx=False)
    assert got["field"] == "" and "window:" not in got["app"]


def test_window_title_loses_addresses_numbers_and_home():
    t = gate.window_title(f"Inbox (3) - me@example.com - call +91 98765 43210 - {Path.home()}/notes")
    assert "me@example.com" not in t and "98765" not in t and str(Path.home()) not in t
    assert "Inbox" in t


def test_formatting_and_styles_can_be_turned_off(tmp_path):
    got = _prep(tmp_path, None, raw="it costs twenty five dollars", format=False, styles=False)
    assert got["hard"] == "it costs twenty five dollars" and got["style"] == ""


# ── Cost ─────────────────────────────────────────────────────────────────

def test_the_pre_model_pass_is_cheap():
    takes = [
        "so um we need to fix the login bug and also the signup page is broken okay no wait the settings page",
        "send it to john dot smith at gmail dot com by five thirty pm on march twenty first",
        "the steps are one install the package two run shuush wire three restart voxtype",
        "Can you actually audit the project to find out what's missing here and also how can we improve " * 3,
    ]
    fmt.pre_llm("warm up")
    t0 = time.perf_counter()
    for _ in range(50):
        for t in takes:
            fmt.pre_llm(t)
    per_take_ms = (time.perf_counter() - t0) * 1000 / (50 * len(takes))
    assert per_take_ms < 5, per_take_ms


# ── The evaluation's scorer ──────────────────────────────────────────────

def test_eval_checks_and_summary():
    import shuush_eval as ev
    cases = ev.load_cases(ROOT / "tests/eval/cases.example.jsonl")
    assert len(cases) >= 5 and len({c["cat"] for c in cases}) >= 4
    c = {"id": "x", "cat": "numbers", "raw": "", "expect": "It costs $25.", "must": ["$25", "re:^It"],
         "must_not": ["twenty"]}
    assert ev.check(c, "It costs $25.")["pass"] and ev.check(c, "It costs $25.")["exact"]
    bad = ev.check(c, "it costs twenty five dollars")
    assert not bad["pass"] and bad["missing"] == ["$25", "re:^It"] and bad["present"] == ["twenty"]
    s = ev.summary([{"cat": "numbers", **ev.check(c, "It costs $25.")}, {"cat": "lists", **bad}])
    assert s["ALL"]["pass"] == 1 and s["numbers"]["pass"] == 1 and s["lists"]["pass"] == 0


def test_eval_runs_the_real_pipeline_offline_on_the_example_cases(tmp_path):
    out = tmp_path / "res.jsonl"
    import subprocess
    p = subprocess.run([sys.executable, str(ROOT / "tests/eval/shuush_eval.py"), "run", "--cases",
                        str(ROOT / "tests/eval/cases.example.jsonl"), "--out", str(out)],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert rows and all(r["via"] in ("passthrough", "short", "rules") for r in rows)
    assert sum(r["pass"] for r in rows) >= len(rows) - 1


def _daemon_run(tmp_path, raw: str, field: dict | None, env_lines: str = "", styles: str = "") -> str:
    """voxtype-postprocess.sh as the daemon runs it, with no provider."""
    import subprocess
    shim = tmp_path / "shim"
    shim.mkdir(parents=True)
    for c in ("wl-paste", "wl-copy", "hyprctl", "niri", "swaymsg", "notify-send", "kitten"):
        (shim / c).write_text("#!/bin/sh\nexit 1\n")
        (shim / c).chmod(0o755)
    conf = tmp_path / "config/voxtype"
    conf.mkdir(parents=True)
    (conf / "postprocess.env").write_text('PP_ORDER="offline"\nPP_KEEP_ON_CLIPBOARD=0\n' + env_lines)
    if styles:
        (conf / "styles.toml").write_text(styles)
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True)
    capture = rt
    if field is not None:
        capture = rt / "takes/1"
        capture.mkdir(parents=True)
        (rt / "current_capture").write_text("1")
        (capture / "target_window").write_text('{"address":"0x1","class":"com.t3tools.t3code","pid":1}')
        (capture / "take_window").touch()
        (rt / "field_text.json").write_text(json.dumps(field))
    (capture / "take_screen_ctx.json").write_text('{"password": false, "private": false, "known": "atspi", "draft": "", "screen": ""}')
    env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "XDG_RUNTIME_DIR": str(tmp_path / "rt"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "SHUUSH_VOXTYPE_BIN": str(ROOT / "tests/fixtures/fake-voxtype")}
    p = subprocess.run(["bash", str(ROOT / "libexec/voxtype-postprocess.sh")], input=raw, text=True,
                       capture_output=True, env=env, timeout=30)
    return p.stdout


def test_the_daemon_path_formats_and_joins_into_the_field(tmp_path):
    out = _daemon_run(tmp_path, "But the tests cost twenty five dollars", {"before": "The build passed", "after": ""})
    assert out == " but the tests cost $25."
    assert _daemon_run(tmp_path / "b", "the deploy logs", {"before": "Check", "after": " before Friday?"}) == \
        " the deploy logs"


def test_switches_turn_formatting_and_the_join_off(tmp_path):
    (tmp_path / "a").mkdir()
    out = _daemon_run(tmp_path / "a", "it costs twenty five dollars", None, "PP_FORMAT=0\n")
    assert "twenty five dollars" in out
    (tmp_path / "b").mkdir()
    out = _daemon_run(tmp_path / "b", "But it works", {"before": "The build passed", "after": ""}, "PP_SMART_JOIN=0\n")
    assert out == "But it works."


def test_doctor_lists_the_styles():
    import subprocess
    p = subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuush_format.py"), "styles", "--json"],
                       capture_output=True, text=True, timeout=20)
    doc = json.loads(p.stdout)
    assert {r["style"] for r in doc["styles"]} >= {"chat", "email", "docs", "code", "agent", "default"}


def test_a_style_can_list_its_steps_replace_words_and_turn_the_model_off(tmp_path):
    styles = ('[default]\nmodel = false\nsteps = ["fillers", "numbers"]\n'
              'replacements = { "shoosh" = "Shuush" }\n')
    # PP_ORDER names a provider that would answer if asked: model = false never asks.
    out = _daemon_run(tmp_path, "um shoosh costs twenty five dollars no wait thirty dollars", None,
                      'PP_ORDER="groq"\nPP_ROUTE_POLICY=order\n', styles)
    assert out == "Shuush costs $25 no wait $30."
    assert (tmp_path / "rt/voxtype/pp_result").read_text().split()[1] == "rules"


def test_fillers_quotes_and_polish():
    assert fmt.fillers("um so uh we need, erm, to fix it") == "so we need to fix it"
    assert fmt.fillers("uh-huh, the umbrella and hummus") == "uh-huh, the umbrella and hummus"
    assert fmt.spoken_quotes("he said quote ship it unquote and left") == 'he said "ship it" and left'
    assert fmt.spoken_quotes("open quote hello close quote she wrote") == '"hello" she wrote'
    assert fmt.spoken_quotes("send me a quote for the job") == "send me a quote for the job"
    assert fmt.polish("i think so . what do i do ? ok") == "I think so. What do I do? Ok"
    assert fmt.polish("see github.com/x and ~/.config/i.txt. then i'm done") == \
        "See github.com/x and ~/.config/i.txt. Then I'm done"
    assert fmt.post_llm("i'm in.", "i'm in", "chat", cfg={}) == "i'm in"
    assert fmt.post_llm("i'm in", "i'm in", "docs", cfg={}) == "I'm in"


def test_the_judge_asks_once_and_reads_a_grade(monkeypatch):
    import http.server
    import threading
    import shuush_eval as ev
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"message": {"content": "4"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("PP_JUDGE_URL", f"http://127.0.0.1:{srv.server_address[1]}/api/chat")
    monkeypatch.setenv("PP_JUDGE_MODEL", "judge-model:test")
    case = {"raw": "it costs twenty five dollars", "expect": "It costs $25.", "mode": "default", "app": {}}
    assert ev.judge_one(case, "It costs $25") == 4
    srv.shutdown()
    assert len(seen) == 1 and "IDEAL: It costs $25." in seen[0]["messages"][1]["content"]


def test_after_the_model_names_breaks_list_markers_and_chat_questions():
    names = fmt.names_from("Ishaan Verma - WhatsApp — Zen Browser", "Thanks @Anirudh for the Review")
    assert "Ishaan" in names and "Anirudh" not in names  # "@Anirudh" is a handle, left as typed
    assert fmt.post_llm("hey ishaan, the review is done", "", "chat", cfg={}, names=names) == \
        "hey Ishaan, the review is done"
    assert fmt.post_llm("The intro is done. Now the details.", "The intro is done\n\nNow the details", "docs",
                        cfg={}) == "The intro is done.\n\nNow the details."
    assert fmt.join("- Hiring plan delayed to March", "Notes:\n- budget approved\n- ", "") == \
        "hiring plan delayed to March"
    assert fmt.post_llm("are you coming to the party tonight", "", "chat", cfg={}) == \
        "are you coming to the party tonight?"
    assert fmt.post_llm("see you there", "", "chat", cfg={}) == "see you there"


# ── Destination by window (2026-11-30): recorded classes and titles ─────────────

def _window_rows():
    rows = []
    for line in (Path(__file__).parent / "fixtures" / "window-styles.tsv").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            rows.append(tuple(line.split("\t")))
    return rows


@pytest.mark.parametrize("cls,title,profile,want", _window_rows())
def test_the_window_picks_its_style(cls, title, profile, want):
    assert fmt.resolve_style(cls, title, profile, {}) == want


def test_a_recipient_named_in_the_title_picks_their_style():
    cfg = {"email": {"recipients": ["Rao Legal"]}, "chat": {"recipients": ["Mom"]}}
    assert fmt.resolve_style("Slack", "Rao Legal (DM) - Acme - Slack", "chat", cfg) == "email"
    assert fmt.resolve_style("zen", "Re: Dinner - Mom - Gmail — Zen Browser", "default", cfg) == "chat"
    assert fmt.resolve_style("Slack", "Momentum (Channel) - Acme - Slack", "chat", cfg) == "chat"
    assert fmt.resolve_style("zen", "Inbox - Gmail", "default", cfg) == "email"


# ── "actually" corrects only a slot said again (2026-11-30) ─────────────────────

@pytest.mark.parametrize("heard,want", [
    ("let's meet at 3 actually 4", "let's meet at 4"),
    ("the deadline is friday actually monday", "the deadline is Monday"),
    ("send it to rahul actually send it to priya", "send it to priya"),
    ("assign the bug to ankit actually to meera", "assign the bug to meera"),
    ("we have 3 open bugs actually 4", "we have 4 open bugs"),
    ("buy 2 kilos of rice actually 3 kilos", "buy 3 kilos of rice"),
    ("the api returns a 404 actually a 403", "the api returns a 403"),
    ("let's go with plan a actually plan b", "let's go with plan b"),
    ("set the alarm for 6 am actually 6 30", "set the alarm for 6 30"),
    ("tag it as a bug actually as a feature request", "tag it as a feature request"),
])
def test_actually_takes_back_a_slot_said_again(heard, want):
    assert fmt.pre_llm(heard) == want


@pytest.mark.parametrize("heard", [
    "i actually like the blue one and the red one",
    "can you actually check if the build passes",
    "the movie is actually three hours long",
    "it's actually 4 not 5 like you said",
    "i'm actually free at 3 and at 4",
    "it was 10 degrees actually which is cold for march",
    "the app crashed twice actually three times today",
    "the kids are 6 and 8 actually 7 and 9 as well",
    "we spent 3 hours actually and still didn't finish",
    "there are actually two ways to do this",
])
def test_actually_as_emphasis_stays(heard):
    assert fmt.backtrack(heard) == heard


# ── Clipboard terms for a cloud provider (2026-11-30) ──────────────────────────

@pytest.mark.parametrize("copied,heard,want", [
    ("Hi team, Ishaan from the platform group will run the demo on Friday. Thanks, Meera",
     "reply to ishan", ["Ishaan", "Meera"]),
    ("export function useDebouncedSearch(query: string) {", "refactor use debounced search", ["useDebouncedSearch"]),
    ("https://supabase.com/docs/guides/auth/row-level-security", "read the super base guide", ["supabase.com", "supabase"]),
    ("M  src/components/CheckoutForm.tsx", "revert checkout form", ["CheckoutForm.tsx", "CheckoutForm"]),
    ("The hero section on the landing page needs a new headline.", "rewrite the heater section", ["hero section"]),
    ("Venue: Taj Mahal Palace, Colaba", "book the taj mahal palace", ["Taj Mahal Palace", "Colaba"]),
    ("We validate every request with zod.", "use a zod schema", ["zod"]),
])
def test_clipboard_terms_keep_what_can_be_misspelt(copied, heard, want):
    got = [t.strip() for t in gate.clipboard_terms(copied, heard).split(",")]
    for w in want:
        assert w in got, (w, got)


def test_clipboard_terms_leave_the_rest_of_the_copy_out():
    copied = "Can you send me the report by tomorrow? The numbers look off to me."
    got = gate.clipboard_terms(copied, "sounds good")
    for w in ("send", "report", "numbers", "look", "Can", "The"):
        assert w not in [t.strip() for t in got.split(",")]


def test_clipboard_terms_never_carry_a_secret_or_a_link_id():
    copied = ("key sk-abcdefghijklmnop1234567890 and https://docs.google.com/document/d/1AbC2dEf3GhI4jKl5MnO/edit "
              "and token ghp_abcdefghijklmnopqrstuvwxyz0123")
    got = gate.clipboard_terms(copied, "")
    assert "sk-" not in got and "ghp_" not in got and "1AbC2dEf3GhI4jKl5MnO" not in got
    assert "docs" in got
    assert gate.clipboard_terms("Tr0ub4dor&3xyz", "") == ""


def test_disfluency_gate_repairs_restarts_without_touching_literals():
    req = {"raw": 'So if you so if you see "um very very", use the image or like run it.', "format": True}
    prepared = gate.prepare_payload(req)
    assert prepared["hard"] == 'So if you see "um very very", use the image or run it.'
    assert gate.constrain(prepared["hard"], 'So if you see "very", use the image or run it.') == prepared["hard"]


def test_explicit_resaying_uses_a_grounded_spelling():
    raw = "Open PilotDusk—PilotDesk and check the inbox."
    assert gate.repair_resaid_word(raw, "", "agent", "code") == raw
    assert gate.repair_resaid_word(raw, "PilotDesk", "agent", "code") == "Open PilotDesk and check the inbox."
    assert gate.repair_resaid_word(raw, "PilotDusk, PilotDesk", "agent", "code") == raw


@pytest.mark.parametrize("text", [
    "I was, I think, wrong about that.",
    "Ask him, no, wait.",
    "Use the use case doc.",
    "Make a make target for tests.",
    "Thank you you guys are great.",
    "That that is the plan.",
    "It was very very slow.",
    "No, no, no, that is wrong.",
    "I would like run a quick test.",
    "Is it done? No, not yet.",
])
def test_disfluency_rules_keep_what_was_meant(text):
    assert fmt.pre_llm(text) == text


@pytest.mark.parametrize("raw, want", [
    ("When you when you are ready, call me.", "When you are ready, call me."),
    ("After the after lunch, ping me.", "After lunch, ping me."),
    ("Create a create the config file.", "Create the config file."),
    ("Invite Anika, no, Anita to the call.", "Invite Anita to the call."),
    ("Should I install the DMG or like run it in Linux?", "Should I install the DMG or run it in Linux?"),
])
def test_disfluency_rules_on_phrasings_they_were_not_tuned_on(raw, want):
    assert fmt.pre_llm(raw) == want


def test_a_clause_that_opens_with_when_is_not_a_question():
    assert not fmt._QUESTION_START.match("When you are ready, call me")
    assert fmt._QUESTION_START.match("When is the demo")


def test_a_reply_that_only_joins_two_words_keeps_the_heard_spacing():
    raw = 'Write "very very very" in the example.'
    assert gate.constrain(raw, 'Write "very very very"in the example.') == raw


@pytest.mark.parametrize("heard,proposal,want", [
    ("Keep the cap", "Keep the cat.", "Keep the cap."),
    ("Use cash today", "Use cache today.", "Use cash today."),
    ("Keep the cap and use cash", "Keep the cat and use cache.", "Keep the cap and use cash."),
    ("Use cash today. Keep the cap, no wait, the cat.",
     "Use cache today. Keep the cat.", "Use cash today. Keep the cat."),
])
def test_gate_restores_unsupported_word_swaps(monkeypatch, tmp_path, heard, proposal, want):
    monkeypatch.setattr(gate, "VOCAB_FILE", str(tmp_path / "vocabulary.txt"))
    monkeypatch.delenv("PP_SCREEN_TERMS", raising=False)
    monkeypatch.delenv("PP_TITLE_PAIR", raising=False)
    assert gate.constrain(heard, proposal, pairs=[]) == want


def test_gate_accepts_a_spoken_correction():
    heard = "Keep the cap, no wait, the cat."
    assert gate.constrain(heard, "Keep the cat.", pairs=[]) == "Keep the cat."


def test_gate_accepts_take_context_and_a_scoped_pair(monkeypatch, tmp_path):
    table = tmp_path / "corrections.tsv"
    table.write_text("cap\tcat\thint\t3\tapp:diagram\n")
    monkeypatch.setattr(gate, "TSV", table)
    monkeypatch.setattr(gate, "VOCAB_FILE", str(tmp_path / "vocabulary.txt"))
    monkeypatch.delenv("PP_SCREEN_TERMS", raising=False)
    monkeypatch.delenv("PP_TITLE_PAIR", raising=False)
    monkeypatch.setenv("PP_APP_CLASS", "diagram")
    assert gate.constrain("Keep the cap", "Keep the cat.") == "Keep the cat."
    monkeypatch.setenv("PP_APP_CLASS", "editor")
    assert gate.constrain("Keep the cap", "Keep the cat.") == "Keep the cap."
    monkeypatch.setenv("PP_SCREEN_TERMS", "cache Claude")
    assert gate.constrain("Use cash today", "Use cache today.") == "Use cache today."
    assert gate.constrain("Ask clawed to check", "Ask Claude to check.") == "Ask Claude to check."


def test_prepared_take_terms_ground_vocabulary_memory_and_terminal(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "CONF", tmp_path)
    monkeypatch.setattr(gate, "TSV", tmp_path / "corrections.tsv")
    monkeypatch.setattr(gate, "VOCAB_FILE", str(tmp_path / "vocabulary.txt"))
    (tmp_path / "vocabulary.txt").write_text("Cache\n")
    (tmp_path / "memory.md").write_text("## Vocabulary\n- WattRelay\n")
    terminal = tmp_path / "terminal-vocabulary.json"
    terminal.write_text(json.dumps(["TidalForge"]))
    req = {"raw": "Use cash, watrelay and tidallforge", "mode": "terminal", "replay": True,
           "include_vocab": True, "terminal_path": str(terminal), "format": False, "styles": False}
    want = "Use cache, WattRelay and TidalForge."
    prepared = gate.prepare_payload(req)
    monkeypatch.setenv("PP_SCREEN_TERMS", prepared["screen_terms"])
    assert gate.constrain(req["raw"], want, pairs=[]) == want
    prepared = gate.prepare_payload(dict(req, terminal_path=""))
    monkeypatch.setenv("PP_SCREEN_TERMS", prepared["screen_terms"])
    assert gate.constrain(req["raw"], want, pairs=[]) == "Use cache, WattRelay and tidallforge."


# ── Exact spellings from the take's context ──────────────────────────────

_VISIBLE = ("Current discussion: Tailwind, PostCSS, DeltaLatch, maxRetries, userId, getUser, "
            "fetch_config, config.yaml, EC2, DDL, schema.sql, SQLite, Keevin, Ely, Terraform, IT")


@pytest.mark.parametrize("heard,want", [
    # Two ordinary words that would make a capitalised name stay words: the
    # model gets them as a hint and judges from context ("tail wind" may be
    # weather). Spelled letters still join.
    ("the guide uses tail wind and post c s s", "the guide uses tail wind and PostCSS"),
    ("please pass user i d to get user", "please pass userId to getUser"),
    ("send this to e c two", "send this to EC2"),
    ("keep the d d l in schema dot sql", "keep the DDL in schema.sql"),
    ("we still need the fetch config function", "we still need the fetch_config function"),
    ("tell keevin to use sqlite", "tell Keevin to use SQLite"),
    ("what does the terrafarm provider do", "what does the Terraform provider do"),
    ("put ellie on the afternoon shift", "put Ely on the afternoon shift"),
    ("call delta latch with max retries", "call delta latch with maxRetries"),
])
def test_a_visible_spelling_is_written_as_it_is_written(heard, want):
    ids = gate.visible_identifiers(_VISIBLE)
    assert gate.recase_identifiers(heard, ids) == want


@pytest.mark.parametrize("heard", [
    "it is fine",                       # IT is visible; "it" is a word
    "the cat clawed the sofa",          # Claude-like sounds are not names
    "open the tailwind.config.js file", # inside a file name
    "see `get user` in the docs",       # inside a code span
    "the user's id",                    # a possessive is not userId
    "fetch, config",                    # a comma splits the span
])
def test_ordinary_words_and_literals_keep_their_spelling(heard):
    ids = gate.visible_identifiers(_VISIBLE + ", Claude")
    assert gate.recase_identifiers(heard, ids) == heard


def test_ordinary_words_that_would_make_a_name_are_only_a_hint():
    ids = gate.visible_identifiers(_VISIBLE + ", HiveMind")
    unsure = []
    assert gate.identifier_edits("a hive mind and tail wind", ids, unsure) == []
    assert unsure == [("hive mind", "HiveMind"), ("tail wind", "Tailwind")]


def test_a_span_that_could_be_two_spellings_is_left_alone():
    ids = gate.visible_identifiers("userId and UserID")
    assert gate.recase_identifiers("pass user i d", ids) == "pass user i d"


def test_capitalised_words_that_start_a_sentence_are_not_names():
    assert gate.visible_identifiers("Current state. Settings\nOpen the file") == []
    assert gate.visible_identifiers("see the Bloom filter") == ["Bloom"]


def test_the_prepared_take_uses_only_its_own_permitted_context():
    req = {"raw": "tell keevin about delta latch", "app_ctx": True, "screen_ctx": True, "styles": False,
           "screen_raw": "Keevin: is DeltaLatch merged?"}
    prepared = gate.prepare_payload(req)
    assert prepared["hard"].startswith("tell Keevin about delta latch")
    assert '"delta latch" -> DeltaLatch' in prepared["hints"]
    assert "keevin" in gate.prepare_payload({**req, "screen_ctx": False})["hard"].lower()
    assert "Keevin" not in gate.prepare_payload({**req, "screen_ctx": False})["hard"]
    assert "Keevin" not in gate.prepare_payload({**req, "app_ctx": False})["hard"]


# ── The whole-output gate: negations and numbers ─────────────────────────

@pytest.mark.parametrize("heard,out,ok", [
    # A marker elsewhere in the take does not license a negation change.
    ("I don't want to deploy. Move it to Tuesday, no wait, Wednesday.",
     "I want to deploy. Move it to Wednesday.", False),
    ("Do not deploy. Thursday, no wait Friday.", "Friday.", False),
    ("It is not blue, no wait, green.", "It is green.", False),
    ("I don't like it. Actually, let's go", "I like it. Actually, let's go.", False),
    ("it's not actually broken", "It's broken.", False),
    ("we should not scratch that or move it", "We should scratch that or move it.", False),
    ("I can't make it", "I can make it.", False),
    # The corrected span itself.
    ("I don't think no wait I do think it works", "I do think it works.", True),
    ("No actually use the cache", "Use the cache.", True),
    ("Do not deploy. Move it to Tuesday, no wait, Wednesday.",
     "Do not deploy. Move it to Wednesday.", True),
    ("it is not five no make it six", "It is not 6.", True),
    ("it is not five no make it six", "It is 6.", False),
])
def test_a_negation_changes_only_in_the_span_the_speaker_took_back(heard, out, ok):
    assert gate.output_invariants_ok(heard, out) is ok


@pytest.mark.parametrize("heard,out,ok", [
    ("set the timeout to five seconds", "Set the timeout to 5 seconds.", True),
    ("set the timeout to five seconds", "Set the timeout to 6 seconds.", False),
    ("it costs $25 a month", "It costs $26 a month.", False),
    ("five or six people", "Five people.", False),
    ("we have bugs", "We have 3 bugs.", False),
    ("add a test", "Add 1 test.", False),
    ("set the timeout to five no make it ten seconds", "Set the timeout to 10 seconds.", True),
    ("I have two no three bugs", "I have three bugs.", True),
    ("we need 2500 requests", "We need 2,500 requests.", True),
    ("it took two and a half hours", "It took 2.5 hours.", True),
    ("I have one bug", "I have 1 bug.", True),
    ("deploy to e c two then ping me", "Deploy to EC2. Then ping me.", True),
    ("number one fix the login number two update docs", "1. Fix the login\n2. Update docs", True),
    ("first the charger second the passport", "1. The charger\n2. The passport", True),
])
def test_numbers_change_only_where_the_speaker_corrected_them(heard, out, ok):
    assert gate.output_invariants_ok(heard, out) is ok


@pytest.mark.parametrize("heard,out", [
    ("They is ready to review it.", "They are ready to review it."),
    ("he have a car", "He has a car."),
    ("Check weather it is ready.", "Check whether it is ready."),
    ("it's better then before", "It's better than before."),
    ("we need a update", "We need an update."),
])
def test_closed_class_repairs_the_neighbours_decide_pass(heard, out):
    assert gate.constrain(heard, out, pairs=[]) == out


@pytest.mark.parametrize("heard,out", [
    ("Keep the cap", "Keep the cat."),
    ("I then left", "I than left."),
    ("the weather is nice", "The whether is nice."),
    ("they is", "They were."),
    ("we need a unicorn", "We need an unicorn."),
])
def test_repairs_the_neighbours_do_not_decide_are_kept_out(heard, out):
    assert gate.constrain(heard, out, pairs=[]) != out


def test_a_spoken_version_takes_its_visible_spelling_and_only_that(tmp_path):
    """Ported from the phase-1 scratch copy: "point" joins like "dot", over up to
    seven spoken pieces, and only into a spelling the take's context shows."""
    terms = tmp_path / "terms.json"
    terms.write_text('["v2.3.1"]')
    raw = "Use get user id and user underscore id in readme dot md with v 2 point 3 point 1."
    prep = _prep(tmp_path, {"before": "getUserId()", "after": ""}, raw=raw, mode="terminal",
                 screen_raw="user_id", sel_raw="See README.md", terminal_path=str(terms), include_vocab=True)
    assert prep["hard"] == "Use getUserId and user_id in README.md with v2.3.1."
    assert gate.recase_identifiers("The point 3 of the plan.", ["v2.3.1"]) == "The point 3 of the plan."
    assert gate.recase_identifiers("Move to point 2 point 3.", ["v2.3.1"]) == "Move to point 2 point 3."


@pytest.mark.parametrize("out,want", [
    (": We can ship it or try the beta.", "We can ship it or try the beta."),
    (".  \n\nI think we should archive this.", "I think we should archive this."),
    (".env stays as it is.", ".env stays as it is."),
])
def test_a_stray_mark_before_the_answer_is_dropped(out, want):
    assert gate.strip_stray_lead("heard words", out) == want
    assert gate.strip_stray_lead("... and then", ". and then") == ". and then"


def test_an_answer_that_copies_the_style_guide_is_refused():
    heard = "We need to we need to check the queue."
    copied = ("Email.  \nGreeting goes on its own line ending with a comma, then a blank line.  \n\n"
              "We need to check the queue.")
    assert gate.echoes_style(heard, copied, "email")
    assert not gate.echoes_style(heard, "We need to check the queue.", "email")
    assert not gate.echoes_style(heard, copied, "")
    # Said by the speaker: not a copy.
    said = "the body in full sentences please"
    assert not gate.echoes_style(said, "The body in full sentences, please.", "email")


# ── Single-paragraph formatting for terminals, agent composers and chat ──

@pytest.mark.parametrize("cls,title,mode,want", [
    ("com.t3tools.T3Code", "T3 Code", "agent", "agent"),
    ("t3-code", "T3 Code", "default", "agent"),
    ("kitty", "✳ Claude Code", "terminal", "agent"),
    ("kitty", "codex", "terminal", "agent"),
    ("kitty", "~/Projects/rice", "terminal", "code"),
    ("com.mitchellh.ghostty", "~/src", "terminal", "code"),
    ("Slack", "#eng - Slack", "chat", "chat"),
    ("discord", "Discord", "chat", "chat"),
    ("vesktop", "Vesktop", "default", "chat"),
    ("zapzap", "WhatsApp", "chat", "chat"),
    ("Claude", "Claude", "default", "agent"),
])
def test_agent_terminal_and_chat_apps_resolve_to_single_paragraph_styles(cls, title, mode, want):
    style = fmt.resolve_style(cls, title, mode, cfg={})
    assert style == want
    spec = fmt.style_spec(style, cfg={})
    assert spec["single_paragraph"] is True
    assert "lists" not in spec["steps"]


@pytest.mark.parametrize("style", ["agent", "code", "chat"])
def test_single_paragraph_strips_unrequested_blank_lines_bullets_headings_and_trailing_newline(style):
    heard = "check the build log and restart the server then run the tests"
    # Model invents headings, bullets, blank lines, and a stray trailing newline.
    model_out = "## Plan\n\n- Check the build log.\n\n- Restart the server.\n* Then run the tests.\n\n"
    out = fmt.post_llm(model_out, heard, style, cfg={})
    assert "\n" not in out
    assert not out.endswith("\n")
    assert "##" not in out
    assert "- " not in out and "* " not in out
    assert "Check the build log." in out and "Restart the server." in out


@pytest.mark.parametrize("style", ["agent", "code", "chat"])
def test_single_paragraph_keeps_spoken_new_line_and_new_paragraph_only(style):
    # Explicit spoken "new line" survives, while model-invented extra blank lines do not.
    raw = "check the build log new line restart the server and run tests"
    spec = fmt.style_spec(style, cfg={})
    heard = fmt.pre_llm(raw, spec["steps"])
    assert heard == "Check the build log\nRestart the server and run tests"
    model_out = "Check the build log.\n\nRestart the server.\n\nAnd run tests.\n"
    out = fmt.post_llm(model_out, heard, style, cfg={})
    assert out == "Check the build log.\nRestart the server. And run tests."
    assert "\n\n" not in out and not out.endswith("\n")

    # Explicit spoken "new paragraph" keeps its blank line, but no trailing newline.
    raw2 = "intro done new paragraph now the details"
    heard2 = fmt.pre_llm(raw2, spec["steps"])
    model_out2 = "Intro done.\n\nNow the details.\n"
    out2 = fmt.post_llm(model_out2, heard2, style, cfg={})
    assert out2 == "Intro done.\n\nNow the details."
    assert not out2.endswith("\n")

    # Trailing spoken "new line" never leaves a stray trailing newline that submits early.
    raw3 = "check the build log new line"
    heard3 = fmt.pre_llm(raw3, spec["steps"])
    out3 = fmt.post_llm("Check the build log.\n", heard3, style, cfg={})
    assert not out3.endswith("\n")


@pytest.mark.parametrize("style", ["agent", "code", "chat"])
def test_single_paragraph_does_not_auto_list_ordinals_or_numbers(style):
    spec = fmt.style_spec(style, cfg={})
    heard = "first check the build log second restart the server"
    pre = fmt.pre_llm(heard, spec["steps"])
    assert "\n" not in pre
    assert "1." not in pre
    heard2 = "two things one fix the auth bug and two update the config"
    pre2 = fmt.pre_llm(heard2, spec["steps"])
    assert "\n" not in pre2


def test_docs_and_email_still_keep_lists_and_paragraph_breaks():
    assert fmt.style_spec("docs", cfg={})["single_paragraph"] is False
    assert fmt.style_spec("email", cfg={})["single_paragraph"] is False
    assert "\n1." in fmt.pre_llm(
        "two things one fix the auth bug and two update the config",
        fmt.style_spec("docs", cfg={}).get("steps"),
    )
    out = fmt.post_llm("First paragraph.\n\nSecond paragraph.\n", "first paragraph second paragraph", "docs", cfg={})
    assert out == "First paragraph.\n\nSecond paragraph."


def test_stream_mode_collapses_unrequested_newlines_and_bullets_in_agent_style(monkeypatch):
    import io
    import voxtype_pp_stream as stream

    monkeypatch.setenv("PP_STYLE", "agent")
    deltas = ["## Steps\n\n", "- Check the build log.\n", "- Restart the server.\n"]
    monkeypatch.setattr(
        stream, "stream_deltas",
        lambda *a, **k: iter([(d, None, None) for d in deltas] + [("", "stop", None)]),
    )
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    code, text = stream.run("http://fake", {}, "check the build log restart the server", "")
    assert code == stream.EXIT_OK
    assert "\n" not in text
    assert "##" not in text and "- " not in text
    assert not text.endswith("\n")


def test_daemon_pipeline_keeps_agent_output_one_paragraph_without_trailing_newline(tmp_path):
    import http.server
    import threading

    class FakeModel(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            reply = "Check the build log.\n\n- Restart the server.\n- Run the tests.\n\n"
            body = json.dumps({"message": {"content": reply}, "done_reason": "stop"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        out = _daemon_run(
            tmp_path,
            "check the build log restart the server run the tests",
            {"before": "", "after": ""},
            env_lines=f'PP_ORDER="local"\nPP_LOCAL_URL="{url}"\nPP_LOCAL_MODEL="test"\n',
        )
    finally:
        srv.shutdown()
    assert "\n" not in out
    assert not out.endswith("\n")
    assert "- " not in out
    assert "Check the build log." in out and "Restart the server." in out and "Run the tests." in out


def test_hard_apply_never_rewrites_ordinary_words_like_shush_or_grog(monkeypatch, tmp_path):
    table = tmp_path / "corrections.tsv"
    table.write_text("shush\tshuush\tuser\t3\ngrog\tGroq\tuser\t3\n", encoding="utf-8")
    monkeypatch.setattr(gate, "TSV", table)
    monkeypatch.setattr(gate, "VOCAB_FILE", str(tmp_path / "vocabulary.txt"))
    assert gate.hard_apply("Please shush the baby before the dog wakes up.") == \
        "Please shush the baby before the dog wakes up."
    assert gate.hard_apply("Pour a glass of grog.") == "Pour a glass of grog."
