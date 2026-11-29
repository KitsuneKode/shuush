"""Voice first, phase 3: agents by voice. The agent grammar (a module the router asks before the
core grammar), which ask "allow" means, the request id carried to the answer, the cards only a
voice answers, tell / stop / status / slash, and the agents captured at key-down.
Fakes only: a fake kuwai-agents (it refuses a stale id the way kuwai does), no compositor, no daemon."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_agents as ag  # noqa: E402
import shuush_command as g  # noqa: E402
import shuush_do as do  # noqa: E402

from test_voice_commands import AGENT, KITTY, T3, Desk  # noqa: E402

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
world = json.load(open(os.environ["FAKE_AGENTS_WORLD"]))
args = sys.argv[1:]
text = sys.stdin.read() if args and args[0] == "tell" else ""
with open(os.environ["FAKE_AGENTS_LOG"], "a") as f:
    f.write(json.dumps({"args": args, "stdin": text}) + "\n")
def out(o):
    print(json.dumps(o)); sys.exit(0 if o.get("ok") else 3)
if args[:1] == ["list"]:
    print(json.dumps({"v": 1, "agents": world["agents"]})); sys.exit(0)
verb, src, key = args[0], args[1], args[2]
a = next((x for x in world["agents"] if x["src"] == src and x["key"] == key), None)
if a is None:
    out({"ok": False, "why": "gone"})
if verb == "answer":
    k = a.get("ask")
    if not k:
        out({"ok": False, "why": "gone"})
    if k["id"] != args[3]:
        out({"ok": False, "why": "changed"})
    if args[4] not in k["can"]:
        out({"ok": False, "why": "unsupported"})
    out({"ok": True, "via": k["via"]})
if verb == "tell" and src != "kitty":
    out({"ok": False, "why": "unsupported"})
if verb == "tell" and a.get("ask"):
    out({"ok": False, "why": "asking"})
out({"ok": True, "via": "kitty"})
'''


def agent(n, src, key, name, project, ask=None, since=100, state="working", pid=0, title=""):
    return {"n": n, "src": src, "key": key, "agent": name.lower(), "name": name, "project": project, "title": title,
            "state": "needs" if ask else state, "word": "Approval" if ask else "", "since": since, "pid": pid, "w": "",
            "windowClass": "", "ask": ask}


def kask(id_, what, via="hook", can=("allow", "deny")):
    return {"id": id_, "via": via, "kind": "approval", "tool": "Bash" if via != "t3" else "Run", "what": what,
            "readable": True, "can": list(can)}


CLAUDE = agent(1, "kitty", "w14.1", "Claude", "kuwai", kask("aaaa1111", "Run: npm test"), since=10, pid=14)
CODEX = agent(2, "kitty", "w14.2", "Codex", "shuush", None, pid=14)
THREAD = agent(3, "t3", "thr-1", "Claude", "kittymux", None, title="Hooks review")


@pytest.fixture
def agents_world(tmp_path, monkeypatch):
    rt = tmp_path / "voxtype"
    rt.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("SHUUSH_DO_READ_STATUS", raising=False)
    monkeypatch.setattr(do, "before_caret", lambda w: None)
    fake = tmp_path / "kuwai-agents"
    fake.write_text(FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    world = tmp_path / "agents.json"
    log = tmp_path / "agents.log"
    monkeypatch.setenv("SHUUSH_AGENTS_BIN", str(fake))
    monkeypatch.setenv("FAKE_AGENTS_WORLD", str(world))
    monkeypatch.setenv("FAKE_AGENTS_LOG", str(log))
    desk = Desk([dict(T3), dict(KITTY), dict(AGENT)], AGENT["address"])

    class W:
        def __init__(self):
            self.rt, self.desk = rt, desk

        def set(self, agents):
            world.write_text(json.dumps({"agents": agents}))

        def calls(self):
            return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

        def acted(self):
            return [c for c in self.calls() if c["args"][0] != "list"]

        def capture(self, agents, take="1000"):
            d = rt / "takes" / take
            d.mkdir(parents=True, exist_ok=True)
            (d / "agents.json").write_text(json.dumps({"agents": agents}))
            return take

        def say(self, words, win=AGENT, take=""):
            return do.route(words, win, rt, desk, take=take)

        def ledger(self):
            p = rt.parent / "state/shuush/do.jsonl"
            return p.read_text() if p.exists() else ""

    w = W()
    w.set([CLAUDE, CODEX, THREAD])
    return w


# ── the grammar ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("said,want", [
    ("Allow.", {"verb": "answer", "decision": "allow"}),
    ("approve it", {"verb": "answer", "decision": "allow"}),
    ("allow always", {"verb": "answer", "decision": "always"}),
    ("Always allow.", {"verb": "answer", "decision": "always"}),
    ("allow for this session", {"verb": "answer", "decision": "always"}),
    ("Deny.", {"verb": "answer", "decision": "deny"}),
    ("deny two", {"verb": "answer", "decision": "deny", "n": 2}),
    ("allow number 2", {"verb": "answer", "decision": "allow", "n": 2}),
    ("allow the second one", {"verb": "answer", "decision": "allow", "n": 2}),
    ("allow claude", {"verb": "answer", "decision": "allow", "name": "claude"}),
    ("allow kuwai always", {"verb": "answer", "decision": "always", "name": "kuwai"}),
    ("Agent 3.", {"verb": "go", "n": 3}),
    ("go to agent two", {"verb": "go", "n": 2}),
    ("the second agent", {"verb": "go", "n": 2}),
    ("go to agent kuwai", {"verb": "go", "name": "kuwai"}),
    ("go to kuwai claude", {"verb": "go", "name": "kuwai claude", "soft": True}),
    ("tell codex run the tests", {"verb": "tell", "words": ["codex", "run", "the", "tests"]}),
    ("stop claude", {"verb": "stop", "name": "claude"}),
    ("stop agent two", {"verb": "stop", "n": 2}),
    ("stop the agent", {"verb": "stop", "here": True}),
    ("Status.", {"verb": "status"}),
    ("What are the agents doing?", {"verb": "status"}),
    ("slash compact", {"verb": "slash", "command": "compact"}),
    ("Slash clear.", {"verb": "slash", "command": "clear"}),
    ("slash compakt", {"verb": "slash", "command": "compact"}),
])
def test_the_agent_grammar(said, want):
    assert ag.parse(said) == want


@pytest.mark.parametrize("said", ["send", "next agent", "stop", "never mind", "press escape", "workspace 3",
                                  "tell", "tell codex", "copy that", "yes", "two", ""])
def test_the_core_keeps_its_own_words(said):
    assert ag.parse(said) is None


def test_the_core_grammar_is_unchanged():
    assert g.parse("next agent", alias={}) == {"verb": "agent"}
    assert g.parse("allow", alias={})["verb"] == "miss"


# ── allow and deny: which ask, and only by its id ────────────────────────────────


def test_allow_answers_the_only_pending_ask_by_its_id(agents_world):
    w = agents_world
    take = w.capture([CLAUDE, CODEX, THREAD])
    r = w.say("Allow.", take=take)
    assert r["result"] == "did" and r["say"] == "Allowed · Run: npm test"
    assert w.acted() == [{"args": ["answer", "kitty", "w14.1", "aaaa1111", "allow"], "stdin": ""}]
    row = json.loads(w.ledger().splitlines()[-1])
    assert row["verb"] == "allow" and row["ref"] == "kitty:w14.1#aaaa1111"
    assert "npm" not in w.ledger() and "Allow" not in w.ledger()


def test_a_request_that_changed_between_hearing_and_acting_is_not_answered(agents_world):
    w = agents_world
    take = w.capture([CLAUDE, CODEX, THREAD])
    w.set([dict(CLAUDE, ask=kask("bbbb2222", "Run: rm -rf build")), CODEX, THREAD])
    r = w.say("allow", take=take)
    assert r["result"] == "not" and r["say"] == "Not done · it changed"
    assert w.acted() == [{"args": ["answer", "kitty", "w14.1", "aaaa1111", "allow"], "stdin": ""}]


def test_an_agent_gone_before_the_answer_is_not_answered(agents_world):
    w = agents_world
    take = w.capture([CLAUDE, CODEX, THREAD])
    w.set([CODEX, THREAD])
    r = w.say("deny", take=take)
    assert r["result"] == "not" and r["say"] == "Not done · it’s gone"


def test_two_pending_the_island_numbers_them_and_a_tap_never_answers(agents_world):
    w = agents_world
    other = dict(THREAD, ask=kask("thr-req-9", "npm run build", via="t3", can=("allow", "deny", "always")), since=50)
    w.set([CLAUDE, CODEX, other])
    take = w.capture([CLAUDE, CODEX, other])
    r = w.say("allow", win=T3 | {"class": "zen", "pid": 99}, take=take)
    assert r["result"] == "ask" and r["voice"] is True and r["say"] == "Allow which?"
    assert [o["say"] for o in r["options"]] == ["Claude · kuwai · Run: npm test", "Claude · kittymux · Run: npm run build"]
    assert do.tap(w.rt, w.desk)["say"] == "Say yes to go ahead"
    assert do.confirm(w.rt, w.desk)["say"] == "Say its number"
    assert w.acted() == []
    r = do.route("two", T3, w.rt, w.desk)
    assert r["result"] == "did" and w.acted()[-1]["args"] == ["answer", "t3", "thr-1", "thr-req-9", "allow"]
    rm = dict(CODEX, ask=kask("ffff6666", "Run: git push --force"), since=60)
    w.set([CLAUDE, rm])
    w.say("allow", win=T3 | {"class": "zen", "pid": 99}, take=w.capture([CLAUDE, rm], "1002"))
    r = do.route("two", T3, w.rt, w.desk)
    assert r["result"] == "ask" and r["say"] == "Allow?" and r["what"] == "Codex · shuush · Run: git push --force" and len(w.acted()) == 1
    assert do.route("yes", T3, w.rt, w.desk)["result"] == "did" and w.acted()[-1]["args"][3] == "ffff6666"


def test_allow_with_a_number_or_a_misheard_name(agents_world):
    w = agents_world
    other = dict(CODEX, ask=kask("cccc3333", "Run: cargo test"), since=20)
    world = [CLAUDE, other, THREAD]
    w.set(world)
    assert w.say("allow 2", win=T3, take=w.capture(world, "2001"))["say"] == "Allowed · Run: cargo test"
    assert w.say("deny cloud", win=T3, take=w.capture(world, "2002"))["say"] == "Denied · Run: npm test"
    assert [c["args"] for c in w.acted()] == [["answer", "kitty", "w14.2", "cccc3333", "allow"],
                                               ["answer", "kitty", "w14.1", "aaaa1111", "deny"]]
    assert w.say("allow 3", win=T3, take=w.capture(world, "2003"))["say"] == "There is no approval 3"
    assert w.say("allow gemini", win=T3, take=w.capture(world, "2004"))["result"] == "not"
    assert len(w.acted()) == 2


def test_the_window_do_was_pressed_over_decides_between_two(agents_world):
    w = agents_world
    elsewhere = dict(THREAD, ask=kask("thr-req-1", "ls", via="t3", can=("allow", "deny", "always")), since=1)
    world = [CLAUDE, CODEX, elsewhere]
    w.set(world)
    r = w.say("allow", win=AGENT, take=w.capture(world))
    assert r["result"] == "did" and w.acted()[-1]["args"][:3] == ["answer", "kitty", "w14.1"]


def test_allow_always_and_what_can_destroy_ask_once_more_by_voice(agents_world):
    w = agents_world
    t = dict(THREAD, ask=kask("thr-req-2", "pnpm test", via="t3", can=("allow", "deny", "always")))
    world = [t]
    w.set(world)
    r = w.say("allow always", win=T3, take=w.capture(world, "3001"))
    assert r["result"] == "ask" and r["voice"] is True and r["say"] == "Allow always?" and r["what"] == "Claude · kittymux · Run: pnpm test"
    assert do.tap(w.rt, w.desk)["result"] == "not" and w.acted() == []
    r = do.route("yes", T3, w.rt, w.desk)
    assert r["result"] == "did" and w.acted() == [{"args": ["answer", "t3", "thr-1", "thr-req-2", "always"], "stdin": ""}]
    rm = dict(CLAUDE, ask=kask("dddd4444", "Run: rm -rf ~/build"))
    w.set([rm])
    r = w.say("allow", take=w.capture([rm], "3002"))
    assert r["result"] == "ask" and r["say"] == "Allow?" and r["what"] == "Claude · kuwai · Run: rm -rf ~/build"
    do.dismiss(w.rt, quiet=True)
    assert w.say("deny", take=w.capture([rm], "3003"))["result"] == "did"
    assert w.acted()[-1]["args"][-1] == "deny"


def test_allow_always_is_refused_where_the_agent_has_none(agents_world):
    w = agents_world
    r = w.say("allow always", take=w.capture([CLAUDE]))
    assert r["result"] == "not" and r["say"] == "No allow always here" and w.acted() == []


def test_an_ask_that_cannot_be_read_is_never_answered(agents_world):
    w = agents_world
    blind = dict(CLAUDE, ask=dict(kask("eeee5555", ""), readable=False, can=[]))
    r = w.say("allow", take=w.capture([blind]))
    assert r["result"] == "not" and r["say"] == "Can’t read it · go to it" and w.acted() == []


def test_nothing_pending_nothing_answered(agents_world):
    w = agents_world
    r = w.say("allow", take=w.capture([CODEX]))
    assert r["result"] == "not" and r["say"] == "Nothing to answer" and w.acted() == []


# ── go, tell, stop, status, slash ────────────────────────────────────────────────


def test_agent_n_and_go_to_an_agent_by_name(agents_world):
    w = agents_world
    world = [CLAUDE, CODEX, THREAD]
    assert w.say("agent 2", take=w.capture(world, "4001"))["say"] == "Go to Codex · shuush"
    assert w.say("go to kuwai claude", take=w.capture(world, "4002"))["say"] == "Go to Claude · kuwai"
    assert w.say("go to kawaii", take=w.capture(world, "4003"))["say"] == "Go to Claude · kuwai"
    assert [c["args"] for c in w.acted()] == [["go", "kitty", "w14.2"], ["go", "kitty", "w14.1"], ["go", "kitty", "w14.1"]]
    r = w.say("go to agent claude", take=w.capture(world, "4004"))
    assert r["result"] == "ask" and [o["say"] for o in r["options"]] == ["Claude · kuwai", "Claude · kittymux"]
    assert w.say("agent 7", take=w.capture(world, "4005"))["say"] == "There is no agent 7"


def test_go_to_an_app_stays_the_cores(agents_world):
    w = agents_world
    w.say("go to T3 Code", take=w.capture([CLAUDE]))
    assert w.desk.focus_on == T3["address"] and w.acted() == []


def test_tell_types_the_words_into_that_agents_prompt_and_logs_none(agents_world):
    w = agents_world
    r = w.say("Tell codecs to run the tests again, please.", take=w.capture([CLAUDE, CODEX, THREAD]))
    assert r["result"] == "did" and r["say"] == "Told Codex · shuush"
    assert w.acted() == [{"args": ["tell", "kitty", "w14.2"], "stdin": "run the tests again, please."}]
    assert "tests" not in w.ledger() and "tests" not in (w.rt / "do.json").read_text()


def test_tell_takes_the_longest_name_that_fits_as_well(agents_world):
    w = agents_world
    r = w.say("tell shush codecs run the tests", take=w.capture([CLAUDE, CODEX, THREAD]))
    assert r["say"] == "Told Codex · shuush" and w.acted()[-1]["stdin"] == "run the tests"
    free = dict(CLAUDE, ask=None)
    w.set([free, CODEX])
    r = w.say("tell claude fix the kuwai bug", take=w.capture([free, CODEX], "5101"))
    assert r["say"] == "Told Claude · kuwai"
    assert w.acted()[-1] == {"args": ["tell", "kitty", "w14.1"], "stdin": "fix the kuwai bug"}


def test_tell_a_name_that_fits_two_sends_nothing(agents_world):
    w = agents_world
    r = w.say("tell claude fix it", take=w.capture([CLAUDE, CODEX, THREAD]))
    assert r["result"] == "not" and r["say"] == "Which Claude?" and len(r["options"]) == 2
    assert w.acted() == []
    r = w.say("tell agent 3 fix it", take=w.capture([CLAUDE, CODEX, THREAD], "5002"))
    assert r["result"] == "not" and r["say"] == "Not for T3 Code yet"


def test_tell_an_agent_that_is_asking_is_refused(agents_world):
    w = agents_world
    r = w.say("tell kuwai claude yes do it", take=w.capture([CLAUDE, CODEX]))
    assert r["result"] == "not" and r["say"] == "Not sent · it’s asking"


def test_stop_asks_first_by_voice(agents_world):
    w = agents_world
    r = w.say("stop codex", take=w.capture([CLAUDE, CODEX]))
    assert r["result"] == "ask" and r["voice"] is True and r["say"] == "Stop Codex · shuush?" and w.acted() == []
    assert do.tap(w.rt, w.desk)["result"] == "not"
    r = do.route("confirm", AGENT, w.rt, w.desk)
    assert r["result"] == "did" and r["say"] == "Stopped Codex · shuush" and w.acted()[-1]["args"] == ["stop", "kitty", "w14.2"]
    r = w.say("stop the agent", take=w.capture([CLAUDE, CODEX], "6002"))
    assert r["result"] == "ask" and r["say"] == "Stop which?"


def test_stop_a_name_that_fits_nothing_is_the_cores_miss(agents_world):
    w = agents_world
    assert w.say("stop listening", take=w.capture([CLAUDE]))["result"] == "miss"


def test_status_is_a_short_summary_and_reads_aloud_only_when_turned_on(agents_world, monkeypatch):
    w = agents_world
    spoken = []
    monkeypatch.setattr(ag, "speak", spoken.append)
    world = [CLAUDE, CODEX, THREAD]
    r = w.say("what are the agents doing", take=w.capture(world))
    assert r["result"] == "status" and r["say"] == "1 needs you · 2 working"
    assert r["hint"] == ["1 Claude · kuwai · Approval", "2 Codex · shuush · working", "3 Claude · kittymux · working"]
    assert spoken == []
    monkeypatch.setenv("SHUUSH_DO_READ_STATUS", "1")
    w.say("status", take=w.capture(world, "7002"))
    assert spoken and spoken[0].startswith("1 needs you")
    assert w.acted() == []


def test_slash_goes_to_the_agent_in_front_and_clear_asks(agents_world, monkeypatch):
    w = agents_world
    monkeypatch.setattr(do, "agent_in", lambda win: "claude")
    r = w.say("slash compact", take=w.capture([CODEX]))
    keys = [k for _, k, _ in w.desk.keys]
    assert r["result"] == "did" and r["say"] == "/compact" and keys == ["slash", "c", "o", "m", "p", "a", "c", "t", "Return"]
    w.desk.keys.clear()
    r = w.say("slash clear", take=w.capture([CODEX], "8002"))
    assert r["result"] == "ask" and r["voice"] is True and w.desk.keys == []
    r = w.say("slash compact", take=w.capture([CLAUDE], "8003"))
    assert r["say"] == "Not now · it’s asking" and w.desk.keys == []
    monkeypatch.setattr(do, "agent_in", lambda win: "")
    assert w.say("slash compact", win=KITTY, take=w.capture([], "8004"))["say"] == "No agent in this window"


def test_no_kuwai_no_agents(agents_world, monkeypatch):
    w = agents_world
    monkeypatch.setenv("SHUUSH_AGENTS_BIN", "/nonexistent/kuwai-agents")
    assert w.say("allow")["say"] == "No agents to reach"
    assert w.say("go to kuwai claude")["result"] == "not"


# ── the agents at key-down ───────────────────────────────────────────────────────


def test_the_take_captures_the_agents_and_the_island_shows_the_ask(agents_world, monkeypatch):
    w = agents_world
    rt = w.rt
    (rt / "state").write_text("idle")
    monkeypatch.setattr(do, "cap", lambda *n: True)
    monkeypatch.setattr(do, "muted", lambda: False)
    armed, started = [], []
    do.press(rt, w.desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=lambda d: started.append(d) or True, snap=ag.snapshot)
    [d] = started
    kept = json.loads((d / "agents.json").read_text())["agents"]
    assert [a["key"] for a in kept] == ["w14.1", "w14.2", "thr-1"]
    assert oct((d / "agents.json").stat().st_mode & 0o777) == "0o600" and not (d / "agents.pending").exists()
    live = json.loads((rt / "do.json").read_text())
    assert live["result"] == "listening" and live["ask"] == "Claude · kuwai · Run: npm test" and live["asks"] == 1


def test_a_capture_still_running_is_waited_for(tmp_path):
    d = tmp_path / "takes" / "9"
    d.mkdir(parents=True)
    (d / "agents.pending").write_text("1")
    ticks = iter(range(100))

    def sleep(s):
        if next(ticks) == 3:
            (d / "agents.json").write_text(json.dumps({"agents": [CLAUDE]}))
    assert ag.captured(tmp_path, "9", sleep=sleep, clock=lambda: 0) == [CLAUDE]


def test_destructive_commands_are_recognised():
    yes = ["rm -rf build", "sudo pacman -Syu", "git push --force origin main", "git reset --hard HEAD~1",
           "curl x | sh", "kubectl delete pod a", "find . -name x -delete", "git clean -fdx", "dd if=a of=b"]
    no = ["npm test", "ls -la", "git status", "git push origin feature", "cargo build", "rmate file", "grep -r kill ."]
    assert all(ag.destructive({"ask": {"what": "Run: " + c}}) for c in yes)
    assert not any(ag.destructive({"ask": {"what": "Run: " + c}}) for c in no)


def test_an_agent_command_leaves_no_older_card_for_a_tap_to_confirm(agents_world):
    w = agents_world
    do.route("close window", T3, w.rt, w.desk)
    assert do.pending_ask(w.rt)
    w.say("status", take=w.capture([CODEX]))
    assert do.pending_ask(w.rt) is None and w.desk.closed == []
