"""Voice first, phase 2: the command take. The grammar (a whole utterance or nothing), the
router (what is done, to which window, and what the island says), the card for what can't be
taken back, and the command take's own life (armed, dropped by a tap, heard, cancelled).
Fakes only: no compositor, no daemon, no key reaches anything."""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_command as g  # noqa: E402
import shuush_do as do  # noqa: E402
import shuush_reliability as rel  # noqa: E402


# ── the grammar ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("said,want", [
    ("Send.", {"verb": "send"}),
    ("send it please", {"verb": "send"}),
    ("Um, send.", {"verb": "send"}),
    ("Scratch that.", {"verb": "scratch"}),
    ("undo that", {"verb": "scratch"}),
    ("Undo.", {"verb": "undo"}),
    ("New line.", {"verb": "newline", "times": 1}),
    ("new paragraph", {"verb": "newline", "times": 2}),
    ("Press Enter.", {"verb": "keys", "chord": {"mods": [], "key": "Return"}, "times": 1}),
    ("press escape", {"verb": "keys", "chord": {"mods": [], "key": "Escape"}, "times": 1}),
    ("Press Shift-Tab.", {"verb": "keys", "chord": {"mods": ["SHIFT"], "key": "Tab"}, "times": 1}),
    ("press control c", {"verb": "keys", "chord": {"mods": ["CTRL"], "key": "c"}, "times": 1}),
    ("Press Ctrl+C.", {"verb": "keys", "chord": {"mods": ["CTRL"], "key": "c"}, "times": 1}),
    ("press control see", {"verb": "keys", "chord": {"mods": ["CTRL"], "key": "c"}, "times": 1}),
    ("press up three times", {"verb": "keys", "chord": {"mods": [], "key": "Up"}, "times": 3}),
    ("press down arrow twice", {"verb": "keys", "chord": {"mods": [], "key": "Down"}, "times": 2}),
    ("press left", {"verb": "keys", "chord": {"mods": [], "key": "Left"}, "times": 1}),
    ("press alt f4", {"verb": "keys", "chord": {"mods": ["ALT"], "key": "F4"}, "times": 1}),
    ("Go to T3 Code.", {"verb": "focus", "name": "t3 code"}),
    ("switch to the zen window", {"verb": "focus", "name": "zen"}),
    ("Workspace 3.", {"verb": "workspace", "n": 3}),
    ("go to workspace three", {"verb": "workspace", "n": 3}),
    ("Next window.", {"verb": "cycle", "step": 1}),
    ("previous window", {"verb": "cycle", "step": -1}),
    ("Scroll down.", {"verb": "scroll", "to": "down"}),
    ("scroll up", {"verb": "scroll", "to": "up"}),
    ("Copy that.", {"verb": "copy"}),
    ("paste", {"verb": "paste"}),
    ("Delete last word.", {"verb": "delete_word", "times": 1}),
    ("delete three words", {"verb": "delete_word", "times": 3}),
    ("delete the last sentence", {"verb": "delete_sentence"}),
    ("Select all.", {"verb": "select_all"}),
    ("close window", {"verb": "close"}),
    ("What can I say?", {"verb": "help"}),
    ("Confirm.", {"verb": "confirm"}),
    ("never mind", {"verb": "cancel"}),
    ("two", {"verb": "pick", "n": 2}),
    ("next agent", {"verb": "agent"}),
    ("", {"verb": "nothing"}),
    ("  .  ", {"verb": "nothing"}),
])
def test_the_grammar(said, want):
    assert g.parse(said, alias={}) == want


@pytest.mark.parametrize("said", [
    "send this to the team tomorrow", "please send me the report", "go", "press", "press the button",
    "press control", "press control control c", "workspace eleven", "workspace", "press up twenty one times",
    "delete words", "I think we should scroll down", "copy that and paste it", "hello there", "send send",
])
def test_anything_else_is_a_miss(said):
    assert g.parse(said, alias={})["verb"] == "miss"


def test_a_miss_names_the_nearest_command_only_when_close():
    assert g.parse("sand", alias={}) == {"verb": "miss", "near": "send"}
    assert g.parse("the weather is lovely today", alias={}) == {"verb": "miss", "near": ""}


def test_the_owners_aliases_map_a_whole_utterance(tmp_path):
    f = tmp_path / "a.tsv"
    f.write_text("# heard\tmeans\nship it\tsend\nfire fox\tgo to firefox\n")
    a = g.aliases(f)
    assert g.parse("Ship it.", alias=a) == {"verb": "send"}
    assert g.parse("fire fox", alias=a) == {"verb": "focus", "name": "firefox"}
    assert g.parse("ship it now please", alias=a) == {"verb": "send"}


def test_the_vocabulary_holds_the_command_words():
    t = g.terms()
    assert "send" in t and "scratch that" in t and "workspace" in t and len(t) == len(set(t))


# ── the router ───────────────────────────────────────────────────────────────────


class Desk:
    """A desktop of windows: what was pressed where, focused, closed."""
    name = "desk"
    needs_focus = False

    def __init__(self, windows, focus):
        self.wins = windows
        self.focus_on = focus
        self.keys, self.closed, self.ws = [], [], []

    def valid(self, a):
        return a.startswith("0x")

    def exists(self, a):
        return any(w["address"] == a for w in self.wins)

    def focused(self):
        return self.focus_on

    def active(self):
        return next((dict(w) for w in self.wins if w["address"] == self.focus_on), {})

    def windows(self):
        return [dict(w, rank=0 if w["address"] == self.focus_on else 1) for w in self.wins]

    def send_keys(self, a, mods, key, times=1):
        self.keys.append((a, "+".join(mods + [key]), times))
        return True, "desk"

    def send_enter(self, a):
        return self.send_keys(a, [], "Return")

    def focus(self, a):
        self.focus_on = a
        return True

    def workspace(self, n):
        self.ws.append(n)
        return True

    def close(self, a):
        self.closed.append(a)
        self.wins = [w for w in self.wins if w["address"] != a]
        return True


T3 = {"address": "0xa1", "class": "com.t3tools.t3code", "title": "T3 Code", "pid": 11, "workspace": "1", "x": 0, "y": 0}
ZEN = {"address": "0xb2", "class": "zen", "title": "GitHub — Zen Browser", "pid": 12, "workspace": "1", "x": 900, "y": 0}
KITTY = {"address": "0xc3", "class": "kitty", "title": "~/Projects", "pid": 13, "workspace": "2", "x": 0, "y": 0}
AGENT = {"address": "0xd4", "class": "kitty", "title": "✳ Claude Code", "pid": 14, "workspace": "2", "x": 900, "y": 0}


@pytest.fixture
def world(tmp_path, monkeypatch):
    rt = tmp_path / "voxtype"
    rt.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(do, "before_caret", lambda w: None)
    desk = Desk([dict(T3), dict(ZEN), dict(KITTY), dict(AGENT)], T3["address"])
    return rt, desk


def said(rt):
    return json.loads((rt / "do.json").read_text())


def test_send_presses_enter_in_the_window_captured_at_key_down(world):
    rt, desk = world
    r = do.route("Send.", T3, rt, desk)
    assert r["result"] == "did" and r["say"] == "Sent · T3 Code" and desk.keys == [("0xa1", "Return", 1)]
    row = json.loads((rt.parent / "state/shuush/do.jsonl").read_text().splitlines()[-1])
    assert row["result"] == "did" and row["verb"] == "send" and "heard" not in row and "Send" not in json.dumps(row)


def test_keys_after_focus_moved_ask_first_and_name_the_window(world):
    rt, desk = world
    desk.focus_on = ZEN["address"]
    for words in ("send", "paste", "delete the line", "press enter"):
        r = do.route(words, T3, rt, desk)
        assert r["result"] == "ask" and r["say"] == "Do it in T3 Code?" and r["voice"] is True and desk.keys == []
        assert r["what"].startswith("T3 Code isn’t in front any more")
        assert do.tap(rt, desk)["result"] == "not" and desk.keys == []
    r = do.route("yes", ZEN, rt, desk)
    assert r["result"] == "did" and desk.keys == [("0xa1", "Return", 1)]
    desk.focus_on = None
    assert do.route("send", T3, rt, desk)["say"] == "Not done · can’t tell what’s in front" and len(desk.keys) == 1


def test_hyprlands_enter_falls_back_to_typing_only_into_focus(monkeypatch):
    h = do.Hyprland()
    monkeypatch.setattr(h, "send_keys", lambda *a, **k: (False, ""))
    typed = []
    monkeypatch.setattr(do.Key, "send_enter", lambda self, a: typed.append(a) or (True, "wtype"))
    monkeypatch.setattr(h, "focused", lambda: "0xother")
    assert h.send_enter("0xa1") == (False, "") and typed == []
    monkeypatch.setattr(h, "focused", lambda: "0xa1")
    assert h.send_enter("0xa1") == (True, "wtype") and typed == ["0xa1"]


@pytest.mark.parametrize("words,keys,say", [
    ("new line", [("0xa1", "SHIFT+Return", 1)], "New line"),
    ("new paragraph", [("0xa1", "SHIFT+Return", 2)], "New paragraph"),
    ("press enter", [("0xa1", "Return", 1)], "Pressed Enter"),
    ("press escape", [("0xa1", "Escape", 1)], "Pressed Escape"),
    ("press tab", [("0xa1", "Tab", 1)], "Pressed Tab"),
    ("press shift tab", [("0xa1", "SHIFT+Tab", 1)], "Pressed Shift+Tab"),
    ("press up three times", [("0xa1", "Up", 3)], "Pressed Up ×3"),
    ("press control c", [("0xa1", "CTRL+c", 1)], "Pressed Ctrl+C"),
    ("copy that", [("0xa1", "CTRL+c", 1)], "Copied"),
    ("paste", [("0xa1", "CTRL+v", 1)], "Pasted"),
    ("undo", [("0xa1", "CTRL+z", 1)], "Undone"),
    ("select all", [("0xa1", "CTRL+a", 1)], "Selected all"),
    ("delete last word", [("0xa1", "CTRL+BackSpace", 1)], "Deleted a word"),
    ("delete two words", [("0xa1", "CTRL+BackSpace", 2)], "Deleted 2 words"),
    ("scroll down", [("0xa1", "Next", 1)], "Scrolled down"),
    ("scroll up", [("0xa1", "Prior", 1)], "Scrolled up"),
])
def test_keys_go_to_the_target_with_terse_words(world, words, keys, say):
    rt, desk = world
    r = do.route(words, T3, rt, desk)
    assert r["result"] == "did" and desk.keys == keys and r["say"] == say


@pytest.mark.parametrize("words,keys", [
    ("copy that", [("0xc3", "CTRL+SHIFT+c", 1)]),
    ("paste", [("0xc3", "CTRL+SHIFT+v", 1)]),
    ("delete last word", [("0xc3", "CTRL+w", 1)]),
    ("scroll down", [("0xc3", "CTRL+SHIFT+Next", 1)]),
    ("delete the line", [("0xc3", "CTRL+u", 1)]),
])
def test_a_terminal_gets_its_own_keys(world, words, keys):
    rt, desk = world
    desk.focus_on = KITTY["address"]
    assert do.route(words, KITTY, rt, desk)["result"] == "did" and desk.keys == keys


@pytest.mark.parametrize("words", ["select all", "undo", "cut that"])
def test_what_a_terminal_would_misread_is_refused(world, words):
    rt, desk = world
    r = do.route(words, KITTY, rt, desk)
    assert r["result"] == "not" and r["say"] == "Not in a terminal" and desk.keys == []


def test_go_to_an_app_by_name_focuses_its_window(world):
    rt, desk = world
    r = do.route("Go to T3 Code.", KITTY, rt, desk)
    assert r["result"] == "did" and r["say"] == "Go to T3 Code" and desk.focus_on == "0xa1" and desk.keys == []
    assert do.route("switch to zen", KITTY, rt, desk)["say"] == "Go to Zen" and desk.focus_on == "0xb2"


def test_go_to_by_a_title_word(world):
    rt, desk = world
    r = do.route("go to github", KITTY, rt, desk)
    assert r["result"] == "did" and desk.focus_on == "0xb2" and r["say"].startswith("Go to Zen · GitHub")


def test_go_to_a_name_two_windows_fit_asks_with_numbers(world):
    rt, desk = world
    r = do.route("go to kitty", T3, rt, desk)
    assert r["result"] == "did" and desk.focus_on in ("0xc3", "0xd4")
    desk.wins.append({"address": "0xe5", "class": "firefox", "title": "Docs", "pid": 15, "workspace": "3", "x": 0, "y": 0})
    before = desk.focus_on
    r = do.route("go to the browser", T3, rt, desk)
    assert r["result"] == "ask" and [o["n"] for o in r["options"]] == [1, 2] and desk.focus_on == before
    assert do.route("two", T3, rt, desk)["result"] == "did" and desk.focus_on in ("0xb2", "0xe5")


def test_go_to_a_name_nothing_fits_does_nothing(world):
    rt, desk = world
    r = do.route("go to spreadsheet", T3, rt, desk)
    assert r["result"] == "not" and r["say"] == "No window called spreadsheet" and desk.focus_on == "0xa1"


def test_workspace_and_the_next_window(world):
    rt, desk = world
    r = do.route("workspace 3", T3, rt, desk)
    assert r["result"] == "did" and r["say"] == "Workspace 3" and desk.ws == [3]
    r = do.route("next window", T3, rt, desk)
    assert r["say"] == "Next window · Zen" and desk.focus_on == "0xb2"
    r = do.route("previous window", ZEN, rt, desk)
    assert r["say"] == "Previous window · T3 Code" and desk.focus_on == "0xa1"
    desk.wins = [dict(T3)]
    assert do.route("next window", T3, rt, desk)["say"] == "Only one window here"


def test_a_miss_does_nothing_and_says_what_was_heard(world):
    rt, desk = world
    r = do.route("send this to the team tomorrow", T3, rt, desk)
    assert r["result"] == "miss" and r["heard"] == "send this to the team tomorrow" and desk.keys == []
    assert said(rt)["result"] == "miss"
    [m] = rel._rows(rt.parent / "state/shuush/do-misses.jsonl")
    assert m["heard"] == "send this to the team tomorrow" and m["app_class"] == "com.t3tools.t3code"


def test_a_private_miss_keeps_no_words_anywhere(world):
    rt, desk = world
    r = do.route("my password is hunter two", T3, rt, desk, private=True)
    assert r["result"] == "miss" and "heard" not in r
    assert not (rt.parent / "state/shuush/do-misses.jsonl").exists()
    assert "hunter" not in (rt / "do.json").read_text()


def test_nothing_heard_shows_what_can_be_said(world):
    rt, desk = world
    r = do.route("", T3, rt, desk)
    assert r["result"] == "nothing" and "send" in r["hint"] and desk.keys == []


def test_a_window_gone_since_key_down_gets_nothing(world):
    rt, desk = world
    gone = dict(T3, address="0xdead")
    for words in ("send", "press escape", "paste", "scroll down"):
        r = do.route(words, gone, rt, desk)
        assert r["result"] == "not" and r["say"] == "Not done · window closed"
    assert desk.keys == []


def test_with_no_window_at_key_down_nothing_is_pressed(world):
    rt, desk = world
    assert do.route("send", {}, rt, desk)["result"] == "not" and desk.keys == []


def test_close_asks_first_and_only_a_voice_confirms(world):
    rt, desk = world
    r = do.route("close window", ZEN, rt, desk)
    assert r["result"] == "ask" and r["say"] == "Close Zen?" and r["voice"] is True and desk.closed == []
    assert r["until_ms"] > do.now_ms()
    r = do.tap(rt, desk)
    assert r["result"] == "not" and r["say"] == "Say yes to go ahead" and desk.closed == []
    r = do.route("yes", T3, rt, desk)
    assert r["result"] == "did" and r["say"] == "Closed Zen" and desk.closed == ["0xb2"]


def test_a_spoken_confirm_and_a_spoken_no(world):
    rt, desk = world
    do.route("close this", ZEN, rt, desk)
    assert do.route("confirm", T3, rt, desk)["result"] == "did" and desk.closed == ["0xb2"]
    do.route("close this", T3, rt, desk)
    assert do.route("no", T3, rt, desk)["result"] == "cancelled" and desk.closed == ["0xb2"]
    assert do.route("confirm", T3, rt, desk)["say"] == "Nothing to confirm"


def test_an_ask_expires(world, monkeypatch):
    rt, desk = world
    monkeypatch.setenv("SHUUSH_DO_ASK_MS", "1")
    do.route("close window", ZEN, rt, desk)
    time.sleep(0.01)
    assert do.route("confirm", T3, rt, desk)["say"] == "Nothing to confirm" and desk.closed == []


def test_any_other_command_drops_the_card(world):
    rt, desk = world
    do.route("close window", ZEN, rt, desk)
    do.route("scroll down", T3, rt, desk)
    assert do.pending_ask(rt) is None and desk.closed == []


def test_escape_dismisses_the_card(world):
    rt, desk = world
    do.route("close window", ZEN, rt, desk)
    assert do.dismiss(rt)["result"] == "cancelled" and do.pending_ask(rt) is None
    assert do.confirm(rt, desk)["result"] == "not" and desk.closed == []


def test_control_c_into_an_agents_terminal_asks_first(world):
    rt, desk = world
    desk.focus_on = AGENT["address"]
    r = do.route("press control c", AGENT, rt, desk)
    assert r["result"] == "ask" and r["say"] == "Interrupt Claude in kitty?" and r["voice"] is True and desk.keys == []
    assert do.tap(rt, desk)["result"] == "not" and desk.keys == []
    assert do.route("yes", AGENT, rt, desk)["result"] == "did" and desk.keys == [("0xd4", "CTRL+c", 1)]


def test_control_c_into_a_terminal_that_cannot_be_read_asks_too(world, monkeypatch):
    rt, desk = world
    desk.focus_on = KITTY["address"]
    r = do.route("press control c", KITTY, rt, desk)
    assert r["result"] == "ask" and r["say"] == "Press Ctrl+C in kitty?" and desk.keys == []
    monkeypatch.setattr(do, "agent_in", lambda w: "")
    assert do.route("press control c", KITTY, rt, desk)["result"] == "did" and desk.keys == [("0xc3", "CTRL+c", 1)]


def test_alt_f4_asks_first(world):
    rt, desk = world
    r = do.route("press alt f4", ZEN, rt, desk)
    assert r["result"] == "ask" and desk.keys == []


def test_keys_on_a_compositor_that_types_only_into_focus(world):
    rt, desk = world
    desk.needs_focus = True
    desk.focus_on = ZEN["address"]
    r = do.route("press escape", T3, rt, desk)
    assert r["result"] == "not" and r["say"] == "Not done · focus moved" and desk.keys == []


def last_take(rt, chars=24, text="So we ship it on Friday.", addr="0xa1"):
    t = str(int((time.time() - 5) * 1e9))
    d = rt / "takes" / t
    d.mkdir(parents=True)
    (d / "target_window").write_text(json.dumps(dict(T3, address=addr)))
    (d / "target_field").write_text("{}")
    (d / "disposition").write_text("delivered")
    (rt / "current_capture").write_text(t)
    h = rel.default_history()
    h.parent.mkdir(parents=True, exist_ok=True)
    h.write_text(json.dumps({"ts": rel._iso(time.time()), "take_id": t, "clean": text, "chars": chars}) + "\n")
    return t, d


def test_scratch_that_removes_the_last_take_from_its_own_window(world, monkeypatch):
    rt, desk = world
    text = "  Long take " * 25
    t, d = last_take(rt, text=text, chars=len(text))
    calls = []
    monkeypatch.setattr(do.rel, "check_field", lambda folder, scratch: calls.append((folder, scratch)) or True)
    r = do.route("scratch that", T3, rt, desk)
    assert r["result"] == "did" and r["say"] == "Removed the last take" and desk.keys == []
    assert (d / "scratched").exists()
    assert do.route("scratch that", T3, rt, desk)["say"] == "Nothing to remove here"
    assert do.send(t, rt, desk)["result"] == "unsent"
    assert calls == [(d, text)] and not desk.keys


def test_scratch_that_in_another_window_does_nothing(world):
    rt, desk = world
    last_take(rt)
    r = do.route("scratch that", ZEN, rt, desk)
    assert r["result"] == "not" and desk.keys == []


@pytest.mark.parametrize("receipt", ["delivered", "recovered", ""])
def test_command_outcome_cannot_stand_in_for_a_dictation_receipt(world, monkeypatch, receipt):
    rt, desk = world
    t, d = last_take(rt)
    (d / "disposition").unlink()
    (rt / "outcome.json").write_text(json.dumps({"take_id": "456", "outcome": "ok"}))
    h = rel.default_history()
    h.write_text(json.dumps(dict(json.loads(h.read_text()), outcome=receipt)))
    edits = []
    monkeypatch.setattr(do.rel, "check_field", lambda folder, scratch: edits.append(folder) or True)
    do.route("scratch that", T3, rt, desk, take="456")
    assert edits == ([d] if receipt == "delivered" else []) and not desk.keys


@pytest.mark.parametrize("case", ["sent", "pp_private", "private", "moved", "missing", "panel", "pid",
                                  "unreadable", "untyped", "mismatch", "no_history", "secret"])
def test_scratch_that_never_falls_back_to_keystrokes(world, monkeypatch, case):
    rt, desk = world
    t, d = last_take(rt, chars=2 if case == "mismatch" else 24)
    if case in ("sent", "pp_private"):
        (d / case).touch()
    elif case == "moved":
        desk.focus_on = ZEN["address"]
    elif case == "missing":
        (d / "target_field").unlink()
    elif case == "panel":
        monkeypatch.setattr(do, "panel_has_keys", lambda: True)
    elif case == "pid":
        desk.wins[0]["pid"] = 22
    elif case == "untyped":
        (d / "disposition").write_text("recovered")
    elif case == "no_history":
        rel.default_history().unlink()
    elif case == "secret":
        (rt / "sensitive_field").touch()
    calls = []
    monkeypatch.setattr(do.rel, "check_field", lambda folder, scratch: calls.append(folder) or False)
    r = do.route("scratch that", T3, rt, desk, private=case == "private")
    assert r["result"] == "not" and not desk.keys and not (d / "scratched").exists()
    assert calls == ([d] if case == "unreadable" else [])


def test_scratch_that_in_a_terminal_needs_the_take_seen_at_the_caret(world, monkeypatch):
    rt, desk = world
    desk.focus_on = AGENT["address"]
    last_take(rt, chars=20, text="fix the build please", addr=AGENT["address"])
    r = do.route("scratch that", AGENT, rt, desk)
    assert r["result"] == "not" and r["say"] == "Can’t undo here" and desk.keys == []
    monkeypatch.setattr(do, "before_caret", lambda w: "> fix the build please")
    assert do.route("scratch that", AGENT, rt, desk)["result"] == "not" and desk.keys == []


def test_delete_the_last_sentence_in_a_terminal_never_guesses(world):
    rt, desk = world
    last_take(rt, chars=20, text="One. Fix the build.", addr=AGENT["address"])
    r = do.route("delete the last sentence", AGENT, rt, desk)
    assert r["result"] == "not" and r["say"] == "Can’t see the text here" and desk.keys == []


def test_delete_the_last_sentence_where_the_field_can_be_read(world, monkeypatch):
    rt, desk = world
    monkeypatch.setattr(do, "before_caret", lambda w: "First one. Second one here.")
    r = do.route("delete the last sentence", T3, rt, desk)
    assert r["result"] == "did" and desk.keys == [("0xa1", "BackSpace", len(" Second one here."))]
    monkeypatch.setattr(do, "before_caret", lambda w: None)
    r = do.route("delete the last sentence", ZEN, rt, desk)
    assert r["result"] == "not" and r["say"] == "Can’t see the text here"


def test_send_waits_for_a_take_still_being_written_into_that_window(world, monkeypatch):
    rt, desk = world
    t, d = last_take(rt)
    (d / "disposition").unlink()
    (rt / "state").write_text("transcribing")
    polls = []

    def sleep(_s):
        polls.append(1)
        if len(polls) == 3:
            (d / "disposition").write_text("delivered")

    r = do.route("send", T3, rt, desk, sleep=sleep)
    assert r["result"] == "did" and len(polls) >= 3 and desk.keys == [("0xa1", "Return", 1)]


def test_hyprland_builds_dispatchers_from_checked_values_only(monkeypatch):
    calls = []
    monkeypatch.setattr(do, "_run", lambda cmd, timeout=2.0: (calls.append(cmd), (0, "ok"))[1])
    h = do.Hyprland()
    assert h.send_keys("0xabc", ["CTRL", "SHIFT"], "c") == (True, "send_shortcut")
    assert calls[-1] == ["hyprctl", "dispatch", 'hl.dsp.send_shortcut({ mods = "CTRL SHIFT", key = "c", window = "address:0xabc" })']
    assert h.send_keys("0xabc", [], "BackSpace", 3)[0]
    assert calls[-1][:2] == ["hyprctl", "--batch"] and calls[-1][2].count("send_shortcut") == 3
    n = len(calls)
    assert h.send_keys('0xabc" }) os.execute("x', [], "c") == (False, "")
    assert h.send_keys("0xabc", ["SUPER"], "q") == (False, "")
    assert h.send_keys("0xabc", [], 'c" }) x') == (False, "")
    assert len(calls) == n
    assert h.workspace(3) and calls[-1] == ["hyprctl", "dispatch", "hl.dsp.focus({ workspace = 3 })"]
    assert not h.workspace(11)
    assert h.close("0xabc") and calls[-1] == ["hyprctl", "dispatch", 'hl.dsp.window.close({ window = "address:0xabc" })']


def test_sway_types_keys_only_while_the_target_has_focus(monkeypatch):
    s = do.Sway()
    monkeypatch.setattr(s, "focused", lambda: "7")
    typed = []
    monkeypatch.setattr(do.Key, "keys", lambda self, mods, key, times=1: (typed.append((mods, key, times)), (True, "wtype"))[1])
    assert s.send_keys("8", [], "Return") == (False, "") and typed == []
    assert s.send_keys("7", ["CTRL"], "v") == (True, "wtype") and typed == [(["CTRL"], "v", 1)]


def test_wtype_gets_a_chord_as_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(do.shutil, "which", lambda b: "/usr/bin/" + b)
    monkeypatch.setattr(do, "_run", lambda cmd, timeout=2.0: (calls.append(cmd), (0, ""))[1])
    assert do.Key().keys(["CTRL", "SHIFT"], "c", 2) == (True, "wtype")
    assert calls == [["wtype", "-M", "ctrl", "-M", "shift", "-k", "c", "-m", "shift", "-m", "ctrl"] * 1
                     + ["-M", "ctrl", "-M", "shift", "-k", "c", "-m", "shift", "-m", "ctrl"]]


# ── the command take ─────────────────────────────────────────────────────────────


@pytest.fixture
def take_world(world, monkeypatch):
    rt, desk = world
    (rt / "state").write_text("idle")
    monkeypatch.setattr(do, "cap", lambda *n: True)
    monkeypatch.setattr(do, "muted", lambda: False)
    return rt, desk


def held(rt, ms):
    (rt / "do_down").write_text(str(do.now_ms() - ms))


def test_a_hold_records_a_command_take_that_cannot_type(take_world):
    rt, desk = take_world
    armed, started = [], []
    do.press(rt, desk, arm=armed.append)
    stamp = armed[0]
    assert json.loads((rt / "do_target.json").read_text())["window"]["address"] == "0xa1"
    do.arm(stamp, rt, sleep=lambda s: None, start=lambda d: started.append(d) or True)
    [d] = started
    assert (d / "command").exists() and json.loads((d / "target_window").read_text())["address"] == "0xa1"
    assert (rt / "take_id").read_text() == d.name
    assert said(rt)["result"] == "listening"
    assert not (rt / "current_capture").exists()


@pytest.mark.parametrize("superseded", [False, True])
def test_a_command_take_is_seated_on_its_own_field_like_dictation(take_world, monkeypatch, superseded):
    rt, desk = take_world
    (rt / "target_window").write_text(json.dumps({"address": "0xc3", "class": "kitty"}))
    shared_box = rt / "field_box.json"
    shared_box.write_text('{"address":"0xa1","x":90}')
    box = {"address": "0xa1", "x": 120, "y": 140, "w": 300, "h": 40}
    next_box = dict(box, y=160)
    armed, started = [], []

    def start(d):
        started.append(d)
        assert not shared_box.exists()
        return True

    def probe(argv, **kwargs):
        assert "--sensitivity-only" in argv and argv[argv.index("--address") + 1] == "0xa1"
        Path(argv[argv.index("--field-box") + 1]).write_text(json.dumps(box))
        if superseded:
            target = rt / "target_window"
            new_target = rt / "another_take"
            new_target.write_text(json.dumps({"address": "0xa1"}))
            target.unlink()
            target.symlink_to(new_target)
            shared_box.write_text(json.dumps(next_box))
        return do.subprocess.CompletedProcess(argv, 0, '{"private":false,"password":false}')

    monkeypatch.setattr(do.subprocess, "run", probe)
    do.press(rt, desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=start, ask_field=do.field_known)
    [d] = started
    assert (rt / "target_window").is_symlink() and (rt / "target_window").resolve() == (
        rt / "another_take" if superseded else d / "target_window"
    )
    assert json.loads((rt / "target_window").read_text())["address"] == "0xa1"
    assert json.loads(shared_box.read_text()) == (next_box if superseded else box)
    assert not (d / "window.link").exists()


def test_the_take_starts_with_file_output_and_no_cleanup(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(do, "_run", lambda cmd, timeout=2.0: (calls.append(cmd), (0, ""))[1])
    monkeypatch.setattr(do, "has_do_profile", lambda: True)
    monkeypatch.delenv("SHUUSH_VOXTYPE_BIN", raising=False)
    assert do.start_take(tmp_path)
    assert calls == [["voxtype", "record", "start", f"--file={tmp_path / 'heard.txt'}", "--no-osd", "--no-post-process",
                      "--profile", "do"]]


def test_a_released_key_before_the_arm_starts_nothing(take_world):
    rt, desk = take_world
    armed, started = [], []
    do.press(rt, desk, arm=armed.append)
    (rt / "do_down").unlink()
    do.arm(armed[0], rt, sleep=lambda s: None, start=started.append)
    assert started == []


def test_a_tap_that_outlived_the_arm_drops_the_take_and_sends(take_world, monkeypatch):
    rt, desk = take_world
    t, d = last_take(rt)
    (d / "target_field").unlink()
    armed, started, dropped = [], [], []
    do.press(rt, desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=lambda d: started.append(d) or True)
    monkeypatch.setattr(do, "drop_take", lambda r, c: dropped.append(c["take"]))
    monkeypatch.setattr(do.Desk if hasattr(do, "Desk") else Desk, "focused", lambda self: "0xa1", raising=False)
    r = do.release(rt, desk)
    assert dropped == [started[0].name] and r["result"] == "sent" and desk.keys == [("0xa1", "Return", 1)]


def test_a_hold_hears_the_take_and_does_it(take_world):
    rt, desk = take_world
    armed, started = [], []
    do.press(rt, desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=lambda d: started.append(d) or True)
    d = started[0]
    held(rt, 900)
    (rt / "do_down").write_text(armed[0])
    stops = []

    def stop():
        stops.append(1)
        (d / "heard.txt").write_text("Go to Zen.")
        (d / "heard.txt.done").write_text('{"status":"ok"}')

    import shuush_do
    orig = shuush_do.now_ms
    shuush_do.now_ms = lambda: int(armed[0]) + 900
    try:
        r = do.release(rt, desk, stop=stop, sleep=lambda s: None)
    finally:
        shuush_do.now_ms = orig
    assert stops == [1] and r["result"] == "did" and r["say"] == "Go to Zen" and desk.focus_on == "0xb2"
    assert not (rt / "do_take").exists() and desk.keys == []


def test_a_take_with_no_words_back_says_so(take_world):
    rt, desk = take_world
    d = rt / "takes" / "77"
    d.mkdir(parents=True)
    (d / "target_window").write_text(json.dumps(T3))
    clock = iter(range(0, 100, 5))
    r = do.hear(rt, {"take": "77"}, desk, stop=lambda: None, clock=lambda: next(clock), sleep=lambda s: None)
    assert r["result"] == "failed" and r["say"] == "Couldn’t hear that" and desk.keys == []


def test_escape_cancels_the_command_take(take_world):
    rt, desk = take_world
    armed, started = [], []
    do.press(rt, desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=lambda d: started.append(d) or True)
    assert do.cancel_take(rt)["result"] == "cancelled"
    import shuush_do
    orig = shuush_do.now_ms
    shuush_do.now_ms = lambda: int(armed[0]) + 900
    try:
        r = do.release(rt, desk, stop=lambda: (_ for _ in ()).throw(AssertionError("heard a cancelled take")))
    finally:
        shuush_do.now_ms = orig
    assert r["result"] == "cancelled" and desk.keys == [] and not (rt / "do_take").exists()


def test_no_command_take_while_a_dictation_take_runs(take_world):
    rt, desk = take_world
    (rt / "state").write_text("recording")
    armed = []
    do.press(rt, desk, arm=armed.append)
    assert armed == []


def test_without_the_forks_no_cleanup_switch_no_command_take_starts(take_world, monkeypatch):
    rt, desk = take_world
    monkeypatch.setattr(do, "cap", lambda *n: False)
    armed, started = [], []
    do.press(rt, desk, arm=armed.append)
    do.arm(armed[0], rt, sleep=lambda s: None, start=lambda d: started.append(d) or True)
    assert started == [] and said(rt)["say"] == "Commands need the newer voxtype"


def test_the_journal_leaves_command_takes_out(tmp_path):
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "5"
    d.mkdir(parents=True)
    (d / "command").write_text("1")
    (d / "target_window").write_text("{}")
    (rt / "outcome.json").write_text(json.dumps({"take_id": "5", "outcome": "delivered", "at_ms": 1}))
    o = tmp_path / "o.jsonl"
    rel.record(runtime=rt, outcomes=o, history=tmp_path / "h.jsonl", now=time.time() + 10_000)
    assert not o.exists() or o.read_text() == ""


def test_the_cli_says_a_command_without_a_desktop(tmp_path):
    import subprocess
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path),
           "XDG_STATE_HOME": str(tmp_path / "state"), "SHUUSH_DO_ADAPTER": "key"}
    p = subprocess.run([str(ROOT / "bin/shuush"), "do", "say", "send"], env=env, capture_output=True, text=True)
    assert p.returncode == 1
    assert json.loads((tmp_path / "voxtype" / "do.json").read_text())["result"] == "not"


def test_a_terminal_other_than_kitty_scrolls_with_shift(world):
    rt, desk = world
    foot = dict(KITTY, address="0xf6", **{"class": "foot"})
    desk.wins.append(foot)
    desk.focus_on = foot["address"]
    assert do.route("scroll up", foot, rt, desk)["result"] == "did" and desk.keys == [("0xf6", "SHIFT+Prior", 1)]


def test_a_take_the_daemon_heard_nothing_in_ends_at_its_outcome(tmp_path):
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "42"
    d.mkdir(parents=True)
    (rt / "outcome.json").write_text(json.dumps({"take_id": "42", "outcome": "no_speech", "at_ms": 1}))
    assert do.heard_text(d, sleep=lambda s: None) == ""
    (rt / "outcome.json").write_text(json.dumps({"take_id": "42", "outcome": "error", "at_ms": 1}))
    assert do.heard_text(d, sleep=lambda s: None) is None


def test_a_terminal_and_an_app_are_known_by_a_part_of_their_class(world):
    rt, desk = world
    probe = dict(KITTY, address="0xf7", title="ENTER 4", **{"class": "probe-kitty"})
    desk.wins = [dict(T3), probe]
    assert do.is_terminal("probe-kitty") and do.is_terminal("org.wezfurlong.wezterm") and not do.is_terminal("zen")
    assert do.route("go to kitty", T3, rt, desk)["result"] == "did" and desk.focus_on == "0xf7"
    assert do.route("press control c", probe, rt, desk)["result"] == "ask"
    assert do.route("scroll up", probe, rt, desk)["result"] == "did" and desk.keys == [("0xf7", "CTRL+SHIFT+Prior", 1)]


def test_new_line_in_a_terminal_only_where_an_agent_reads_shift_enter(world, monkeypatch):
    rt, desk = world
    r = do.route("new line", KITTY, rt, desk)
    assert r["result"] == "not" and r["say"] == "Not in this terminal" and desk.keys == []
    desk.focus_on = AGENT["address"]
    assert do.route("new line", AGENT, rt, desk)["result"] == "did" and desk.keys == [("0xd4", "SHIFT+Return", 1)]


def test_no_key_is_pressed_while_a_kuwai_panel_has_the_keyboard(world, monkeypatch):
    rt, desk = world
    keys = rt.parent / "kuwai" / "keys"
    keys.parent.mkdir()
    keys.write_text("panel\n")
    for words in ("send", "press escape", "paste"):
        r = do.route(words, T3, rt, desk)
        assert r["result"] == "not" and r["say"] == "Not done · a panel has the keyboard" and desk.keys == []
    h = do.Hyprland()
    monkeypatch.setattr(h, "send_keys", lambda *a, **k: (False, ""))
    monkeypatch.setattr(h, "focused", lambda: "0xa1")
    typed = []
    monkeypatch.setattr(do.Key, "send_enter", lambda self, a: typed.append(a) or (True, "wtype"))
    assert h.send_enter("0xa1") == (False, "") and typed == []
    keys.write_text("\n")
    assert do.route("send", T3, rt, desk)["result"] == "did"
