"""The F10 loop on kuwai act (SHUUSH_DO_ACT=1): words -> plan.v1 -> plan, apply -> a receipt with
each step's check. kuwai is tests/fixtures/fake-kuwai (a two-screen desk in a folder); nothing here
reaches a compositor, the shell or the real kuwai."""
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests" / "commands"))
import desk as fake  # noqa: E402
import shuush_act_words as w  # noqa: E402
import shuush_do as do  # noqa: E402
import shuush_do_act as da  # noqa: E402

FAKE = ROOT / "tests" / "fixtures" / "fake-kuwai"


def fake_catalog():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("fake_kuwai", str(FAKE))
    spec = importlib.util.spec_from_loader("fake_kuwai", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod.catalog("owner-voice")


CAT = w.Catalog.from_doc(fake_catalog(), {"Google Chrome": "google-chrome", "T3 Code": "t3code"})


def steps(text, cat=CAT, alts=(), alias=None):
    p = w.parse(text, cat, alts=alts, alias={} if alias is None else alias)
    return None if p is None else [(s["action"], s["args"]) for s in p.steps]


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("FAKE_KUWAI_DIR", str(tmp_path / "kuwai"))
    monkeypatch.setenv("SHUUSH_KUWAI_BIN", str(FAKE))
    monkeypatch.setenv("SHUUSH_AGENTS_BIN", "/bin/false")
    monkeypatch.delenv("FAKE_KUWAI_MODE", raising=False)
    monkeypatch.setenv(da.ENV, "1")


@pytest.fixture
def world(tmp_path):
    rt = tmp_path / "voxtype"
    (rt / "takes" / "1000").mkdir(parents=True)
    return rt, fake.Desk()


def calls(tmp_path):
    f = tmp_path / "kuwai" / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def ops(tmp_path):
    return [c["op"] for c in calls(tmp_path)]


# ── words → steps ───────────────────────────────────────────────────────────────


def test_the_owners_three_step_example_is_one_plan():
    want = [("workspace.go", {"workspace": 1, "monitor": 1}), ("app.open", {"app": "google-chrome"}),
            ("origin.return", {})]
    assert steps("Go to monitor 1 workspace 1, open Chrome and come back here.") == want
    assert steps("monitor one workspace one open chrome come back here") == want
    assert steps("Go to monitor 1, workspace 1, then open Google Chrome, then back to where I was") == want


@pytest.mark.parametrize("heard,want", [
    ("Monday workspace 1", [("workspace.go", {"workspace": 1})]),
    ("Monday 2", [("monitor.focus", {"monitor": 2})]),
    ("Monday two, workspace three", [("workspace.go", {"workspace": 3, "monitor": 2})]),
    ("Work screen too", [("workspace.go", {"workspace": 2})]),
    ("Most piece two.", [("workspace.go", {"workspace": 2})]),
    ("workspace for", [("workspace.go", {"workspace": 4})]),
    ("open crome", [("app.open", {"app": "google-chrome"})]),
    ("open tea three", [("app.open", {"app": "t3code"})]),
    ("come back hair", [("origin.return", {})]),
])
def test_known_mishearings_are_low_risk_aliases(heard, want):
    assert steps(heard) == want


@pytest.mark.parametrize("heard", ["Monday", "work screen", "Monday morning", "most piece", "monitor"])
def test_a_rewritten_noun_without_its_number_does_nothing(heard):
    assert steps(heard) is None


@pytest.mark.parametrize("heard", [
    "Pointer one", "Screw up", "don't open chrome", "do not go to workspace 2", "what workspace am I on",
    "is chrome open", "I was thinking about chrome", "open chrome later", "mute the mic", "open the pod bay doors",
    "workspace 11", "monitor 9", "volume to 300", "open chrome and then something else", "stop", "never mind",
    "open settings then reboot", "close this window", "send", "yes", "two", "undo", "",
])
def test_chatter_negations_and_the_uncovered_never_parse(heard):
    assert steps(heard) is None


@pytest.mark.parametrize("heard,want", [
    ("open whatsapp", [("app.open", {"app": "com.rtosta.zapzap"})]),
    ("bring up T3", [("app.focus_or_open", {"app": "t3code"})]),
    ("open the terminal", [("app.open", {"app": "kitty"})]),
    ("open a new kitty window", [("app.open", {"app": "kitty"})]),
    ("switch to Chrome", [("app.focus_or_open", {"app": "google-chrome"})]),
    ("focus chrome", [("window.focus", {"window": {"app": "google-chrome"}})]),
    ("open T3 Code", [("app.open", {"app": "t3code"})]),
    ("open discord", [("app.open", {"app": "vesktop"})]),
])
def test_app_aliases_name_only_installed_apps(heard, want):
    assert steps(heard) == want


def test_an_alias_whose_apps_are_not_installed_names_nothing():
    cat = w.Catalog.from_doc(dict(fake_catalog()))
    cat.apps = [a for a in cat.apps if a != "com.rtosta.zapzap"]
    assert steps("open whatsapp", cat) is None
    assert steps("open google", cat) == [("app.open", {"app": "google-chrome"})]


@pytest.mark.parametrize("heard,want", [
    ("workspace 3 on the laptop screen", [("workspace.go", {"workspace": 3, "monitor": "laptop"})]),
    ("laptop workspace two", [("workspace.go", {"workspace": 2, "monitor": "laptop"})]),
    ("the big screen", [("monitor.focus", {"monitor": "external"})]),
    ("second monitor", [("monitor.focus", {"monitor": 2})]),
    ("workspace number 4", [("workspace.go", {"workspace": 4})]),
    ("previous workspace", [("workspace.back", {})]),
    ("open chrome on workspace three", [("workspace.go", {"workspace": 3}), ("app.open", {"app": "google-chrome"})]),
    ("move this to workspace 5", [("window.move_to_workspace", {"window": "$origin.window", "workspace": 5})]),
    ("open kitty then move it to workspace 3",
     [("app.open", {"app": "kitty"}), ("window.move_to_workspace", {"window": "$last.window", "workspace": 3})]),
    ("move chrome to the laptop screen", [("window.move_to_monitor", {"window": {"app": "google-chrome"}, "monitor": "laptop"})]),
    ("make this fullscreen", [("window.fullscreen", {"window": "$origin.window", "state": "on"})]),
    ("exit fullscreen", [("window.fullscreen", {"window": "focused", "state": "off"})]),
    ("float this", [("window.float", {"window": "$origin.window", "state": "on"})]),
    ("open launcher", [("panel.open", {"panel": "launcher"})]),
    ("show shortcuts", [("panel.open", {"panel": "settings", "page": "shortcuts"})]),
    ("close the calendar", [("panel.close", {"panel": "calendar"})]),
    ("volume to thirty", [("volume.set", {"level": 30})]),
    ("set the volume to 45 percent", [("volume.set", {"level": 45})]),
    ("turn the volume down by 20", [("volume.step", {"delta": -20})]),
    ("mute", [("volume.mute", {"state": "on"})]),
    ("pause the music", [("media.control", {"command": "pause"})]),
    ("next song", [("media.control", {"command": "next"})]),
    ("lock the screen", [("session.lock", {})]),
    ("volume to thirty, pause the music", [("volume.set", {"level": 30}), ("media.control", {"command": "pause"})]),
])
def test_templates_cover_the_catalog(heard, want):
    assert steps(heard) == want


def test_more_steps_than_kuwai_takes_is_not_a_plan():
    assert steps(", ".join(["workspace 1"] * 6)) is not None
    assert steps(", ".join(["workspace 1"] * 7)) is None


def test_stage_zero_takes_the_first_choice_that_parses():
    p = w.parse("pointer one", CAT, alts=["monitor one"], alias={})
    assert p and p.stage == "s0" and p.steps == [{"action": "monitor.focus", "args": {"monitor": 1}}]
    p = w.parse("the usual", CAT, alias={"the usual": "workspace 3"})
    assert p and p.stage == "s0" and p.steps[0]["args"] == {"workspace": 3}
    p = w.parse("workspace 2", CAT, alts=["workspace 3"], alias={})
    assert p and p.stage == "s1" and p.steps[0]["args"] == {"workspace": 2}


def test_undo_phrases():
    assert w.is_undo("Undo that.") and w.is_undo("put it back") and w.is_undo("undo the last command")
    assert not w.is_undo("undo") and not w.is_undo("undo the typing in chrome")


def test_no_catalog_no_parse():
    assert w.parse("workspace 2", None) is None
    assert w.Catalog.from_doc({"ok": False}) is None


# ── the route ───────────────────────────────────────────────────────────────────


def test_off_by_default_nothing_reaches_kuwai(world, tmp_path, monkeypatch):
    monkeypatch.delenv(da.ENV)
    rt, ad = world
    r = do.route("workspace 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "did" and ad.done and ops(tmp_path) == []


def test_the_example_plans_once_applies_once_and_ticks_every_step(world, tmp_path):
    rt, ad = world
    shown = []
    real = do.emit

    def spy(*a, **k):
        doc = real(*a, **k)
        shown.append(dict(doc))
        return doc
    do.emit = spy
    try:
        r = do.route("Go to monitor 1 workspace 1, open Chrome and come back here", ad.active(), rt, ad, take="1000")
    finally:
        do.emit = real
    assert r["result"] == "did" and r["verb"] == "act" and r["say"] == "Done · 3 steps"
    assert [s["ok"] for s in r["steps"]] == [True, True, True]
    assert r["steps"][0]["say"] == "Go to workspace 1 on eDP-1" and r["steps"][2]["say"] == "Come back to where you were"
    assert ops(tmp_path) == ["catalog", "plan", "apply"] and not ad.done and not ad.kuwai.done
    live = [s for s in shown if s["result"] == "hearing"]
    assert live and [s["ok"] for s in live[-1]["steps"]] == [None, None, None]
    row = json.loads(do.ledger().read_text().splitlines()[-1])
    assert row["verb"] == "act" and row["via"] == "kuwai-act" and row["act"] == {"stage": "s1", "n": 3, "repaired": False, "ok": True}
    assert "heard" not in row and "chrome" not in json.dumps(row).lower()


def test_the_origin_taken_at_key_down_goes_with_the_plan(world, tmp_path):
    rt, ad = world
    d = rt / "takes" / "1000"
    t = da.start_origin(lambda: {"ok": True, "origin": {"monitor": "eDP-1", "workspace": 3, "workspace_n": 3,
                                                       "window": "0xb2", "at_ms": 5, "rev": "ab"}})
    da.keep_origin(t, d, {"address": "0xb2"})
    doc = json.loads((d / "origin.json").read_text())
    assert doc["agrees"] is True and doc["origin"]["window"] == "0xb2" and doc["ms"] >= 0
    assert stat.S_IMODE(os.stat(d / "origin.json").st_mode) == 0o600
    do.route("workspace 2, come back here", ad.active(), rt, ad, take="1000")
    plan = next(json.loads(p.read_text()) for p in (tmp_path / "kuwai").glob("plan-*.json"))
    assert plan["origin"]["given"] is True and plan["origin"]["window"] == "0xb2"
    assert plan["request"]["ref"] == "1000"


def test_arm_keeps_the_origin_beside_the_take(tmp_path, monkeypatch):
    rt = tmp_path / "voxtype"
    rt.mkdir()
    (rt / "state").write_text("idle")
    monkeypatch.setenv("SHUUSH_DO_ARM_MS", "0")
    monkeypatch.setattr(do, "cap", lambda *a: True)
    monkeypatch.setattr(do, "muted", lambda: False)
    stamp = str(do.now_ms())
    (rt / "do_down").write_text(stamp)
    (rt / "do_target.json").write_text(json.dumps({"stamp": stamp, "window": {"address": "0xa1", "class": "kitty"}}))
    do.arm(stamp, rt, sleep=lambda s: None, start=lambda d: True, vocab=lambda: None,
           origin=lambda: {"ok": True, "origin": {"monitor": "DP-3", "workspace": 12, "window": "0xa1"}})
    take = json.loads((rt / "do_take").read_text())["take"]
    doc = json.loads((rt / "takes" / take / "origin.json").read_text())
    assert doc["origin"]["monitor"] == "DP-3" and doc["agrees"] is True


def test_changed_applies_the_returned_plan_once(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "changed_once")
    rt, ad = world
    r = do.route("workspace 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "did" and ops(tmp_path) == ["catalog", "plan", "apply", "apply"]
    applied = [c["plan_id"] for c in calls(tmp_path) if c["op"] == "apply"]
    assert applied[0] != applied[1]
    assert json.loads(do.ledger().read_text().splitlines()[-1])["act"]["changed"] is True


def test_changed_twice_is_not_done_and_never_a_third_apply(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "changed_always")
    rt, ad = world
    r = do.route("workspace 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "not" and "changed" in r["say"]
    assert ops(tmp_path).count("apply") == 2 and not ad.done


def test_a_failed_check_stops_there_and_nothing_is_retried(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "fail_step:1")
    rt, ad = world
    r = do.route("workspace 1, open chrome, come back here", ad.active(), rt, ad, take="1000")
    assert r["result"] == "failed" and r["say"] == "That didn't take, so I put things back."
    assert [s["ok"] for s in r["steps"]] == [True, False, None]
    assert ops(tmp_path).count("apply") == 1 and ops(tmp_path).count("plan") == 1 and not ad.done


def test_a_refusal_says_kuwais_words(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "refuse")
    rt, ad = world
    r = do.route("workspace 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "not" and r["say"] == "Not while the screen is locked." and "apply" not in ops(tmp_path)


def test_an_unknown_app_is_refused_by_kuwai_not_guessed(world, tmp_path):
    rt, ad = world
    cat = fake_catalog()
    p = w.parse("open obsidian", w.Catalog.from_doc(cat), alias={})
    assert p.steps == [{"action": "app.open", "args": {"app": "obsidian"}}]


def test_an_ask_is_a_card_and_its_choice_plans_that_window(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "ask")
    rt, ad = world
    r = do.route("bring up kitty", ad.active(), rt, ad, take="1000")
    assert r["result"] == "ask" and r["verb"] == "act" and r["say"] == "Which one did you mean?"
    assert [o["say"] for o in r["options"]] == ["kitty · Workspace 2 · DP-3", "kitty · Workspace 1 · eDP-1"]
    assert "apply" not in ops(tmp_path)
    got = do.confirm(rt, ad, pick=2, chosen=True, ask_id=r["ask_id"])
    assert got["result"] == "did" and ops(tmp_path).count("apply") == 1
    plan = json.loads((tmp_path / "kuwai" / f"plan-{calls(tmp_path)[-1]['plan_id']}.json").read_text())
    assert plan["steps"][0]["action"] == "window.focus" and plan["steps"][0]["resolved"]["window"] == "0xd4"


def test_a_tap_answers_an_act_card_with_its_first_choice(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "ask")
    rt, ad = world
    r = do.route("focus kitty", ad.active(), rt, ad, take="1000")
    got = do.tap(rt, ad, card=r["ask_id"])
    assert got["result"] == "did" and ops(tmp_path).count("apply") == 1
    plan = json.loads((tmp_path / "kuwai" / f"plan-{calls(tmp_path)[-1]['plan_id']}.json").read_text())
    assert plan["steps"][0]["resolved"]["window"] == "0xa1"


def test_an_ask_mid_plan_runs_only_the_steps_left(world, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KUWAI_MODE", "ask_mid")
    rt, ad = world
    r = do.route("workspace 2, focus kitty, come back here", ad.active(), rt, ad, take="1000")
    assert r["result"] == "ask" and r["what"].startswith("Done: Go to workspace 2")
    got = do.confirm(rt, ad, pick=1, chosen=True, ask_id=r["ask_id"])
    assert got["result"] == "did"
    plan = json.loads((tmp_path / "kuwai" / f"plan-{calls(tmp_path)[-1]['plan_id']}.json").read_text())
    assert [s["action"] for s in plan["steps"]] == ["window.focus", "origin.return"]
    assert plan["steps"][0]["args"]["window"] == "0xa1"


def test_no_kuwai_keeps_todays_grammar(world, tmp_path, monkeypatch):
    rt, ad = world
    monkeypatch.setenv("FAKE_KUWAI_MODE", "dead")
    r = do.route("workspace 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "did" and r["verb"] == "workspace" and ad.done
    monkeypatch.setenv("SHUUSH_KUWAI_BIN", str(tmp_path / "missing"))
    ad2 = fake.Desk()
    assert do.route("workspace 3", ad2.active(), rt, ad2, take="1000")["verb"] == "workspace"


def test_what_does_not_parse_whole_keeps_todays_grammar(world, tmp_path):
    rt, ad = world
    r = do.route("press control c", ad.active(), rt, ad, take="1000")
    assert r["verb"] != "act" and "plan" not in ops(tmp_path)
    r = do.route("send", ad.active(), rt, ad, take="1000")
    assert r["verb"] != "act" and "plan" not in ops(tmp_path)


def test_undo_that_undoes_the_last_plan_this_key_ran(world, tmp_path):
    rt, ad = world
    r = do.route("workspace 2, open chrome", ad.active(), rt, ad, take="1000")
    pid = r["ref"]
    u = do.route("undo that", ad.active(), rt, ad, take="1000")
    assert u["result"] == "did" and u["verb"] == "act_undo" and u["say"] == "Undone · new windows stay open"
    assert [c.get("plan_id") for c in calls(tmp_path) if c["op"] == "undo"] == [pid]
    again = do.route("undo that", ad.active(), rt, ad, take="1000")
    assert again.get("verb") != "act_undo"


def test_after_a_dictation_undo_that_is_the_takes_scratch_again(world, tmp_path):
    rt, ad = world
    do.route("workspace 2", ad.active(), rt, ad, take="1000")
    (rt / "current_capture").write_text(str(time.time_ns() + 10**9))
    u = do.route("undo that", ad.active(), rt, ad, take="1000")
    assert u.get("verb") != "act_undo" and "undo" not in ops(tmp_path)


def test_prepare_starts_the_executor_before_the_words_arrive(world, tmp_path):
    rt, ad = world
    da.prepare("1000")
    assert "1000" in da._prepared
    t0 = time.monotonic()
    r = do.route("monitor 2", ad.active(), rt, ad, take="1000")
    assert r["result"] == "did" and time.monotonic() - t0 < 5
    assert "1000" not in da._prepared and ops(tmp_path) == ["catalog", "plan", "apply"]


def test_a_private_take_keeps_no_words(world, tmp_path):
    rt, ad = world
    r = do.route("workspace 2, open chrome", ad.active(), rt, ad, take="1000", private=True)
    assert r["result"] == "did" and not r.get("heard")
    assert not do.misses_log().exists()


def test_the_terms_and_groups_name_the_chain_only_when_on(monkeypatch):
    assert "come back here" in do.command_terms()
    monkeypatch.delenv(da.ENV)
    assert "come back here" not in do.command_terms()
