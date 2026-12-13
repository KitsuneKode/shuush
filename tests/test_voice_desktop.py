"""The Do key across the desktop: screens, workspaces, windows, apps, the shell's
panels, media, any key bind by its description; near misses offered and taught; the
command profile's vocabulary. A fake desk (tests/commands/desk.py) records what would
be done: no compositor, shell, player or app is ever reached."""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests" / "commands"))
import desk as fake  # noqa: E402
import shuush_command as g  # noqa: E402
import shuush_do as do  # noqa: E402
import shuush_do_desktop as dd  # noqa: E402
import shuush_wake as wake  # noqa: E402

LISTS = ROOT / "tests" / "commands"


def table(name):
    rows = []
    for ln in (LISTS / name).read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.startswith("#") and "\t" in ln:
            rows.append(tuple(x.strip() for x in ln.split("\t", 1)))
    return rows


def lines(name):
    return [x.strip() for x in (LISTS / name).read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(do, "before_caret", lambda w: None)


@pytest.fixture
def world(tmp_path):
    rt = tmp_path / "voxtype"
    rt.mkdir()
    return rt, fake.Desk()


@pytest.fixture
def wake_world(world, monkeypatch):
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "fake")
    return world


def test_wake_cannot_answer_or_supersede_an_existing_card(world, monkeypatch):
    rt, desk = world
    (rt / "state").write_text("idle")
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    for words in ("yes", "send", "allow", "tell codex run it", "open settings then reboot"):
        assert wake.propose(rt, words) is None
        assert wake.navigate(rt, words, desk) is None
    assert not do.pending_ask(rt)
    original = do.ask(rt, "", "", "Allow?", [{"do": "agent_answer"}], voice=True)
    assert wake.propose(rt, "open settings") is None
    assert wake.navigate(rt, "open settings", desk) is None
    assert do.card_id(rt) == original["ask_id"] and not desk.done and not desk.kuwai.done


def test_wake_only_proposes_and_rechecks_lock_on_confirm(world, monkeypatch):
    rt, desk = world
    (rt / "state").write_text("idle")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "test")
    monkeypatch.setattr(do, "_run", lambda *a, **kw: (0, "unlocked"))
    card = wake.propose(rt, "show displays")
    assert card["voice"] and do.tap(rt, desk)["result"] == "not"
    assert not desk.done and not desk.kuwai.done
    flag = rt.parent / "kuwai" / "locked-test"
    flag.parent.mkdir()
    flag.touch()
    assert do.confirm(rt, desk, ask_id=card["ask_id"])["result"] == "not"
    assert not desk.done and not desk.kuwai.done
    flag.unlink()
    card = wake.propose(rt, "show displays")
    assert do.confirm(rt, desk, ask_id=card["ask_id"])["result"] == "did"
    assert desk.kuwai.done == ["ipc:island settings displays"]


@pytest.mark.parametrize("marker", ["sensitive_field", "do_take", "do_down", "start_requested"])
def test_wake_yields_to_dictation_and_private_fields(world, marker, monkeypatch):
    rt, _ = world
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    (rt / "state").write_text("idle")
    (rt / marker).touch()
    assert wake.propose(rt, "open launcher") is None and not do.pending_ask(rt)
    assert wake.navigate(rt, "open launcher", world[1]) is None


def test_hands_free_only_routes_fixed_island_destinations(wake_world, monkeypatch):
    rt, desk = wake_world
    (rt / "state").write_text("idle")
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    for phrase in wake.COMMANDS:
        assert wake.navigate(rt, phrase, desk)["result"] == "did"
    assert desk.kuwai.done == [
        "ipc:island open launcher", "ipc:island settings", "ipc:island open keys",
        "ipc:island open system", "ipc:island open calendar", "ipc:island settings displays",
        "ipc:island open controls", "ipc:island open sound"]
    assert not desk.done and not do.pending_ask(rt)


def test_hands_free_rechecks_after_unlock_probe(wake_world, monkeypatch):
    rt, desk = wake_world
    (rt / "state").write_text("idle")
    turn = ("123", time.clock_gettime(time.CLOCK_BOOTTIME) + 5)
    monkeypatch.setattr(wake, "unlocked", lambda rt: False)
    assert wake.navigate(rt, "show sound", desk, turn) is None
    for marker in ("wake.cancel", "start_requested", "do_down", "sensitive_field"):
        def probe(rt):
            (rt / marker).write_text("123")
            return True
        monkeypatch.setattr(wake, "unlocked", probe)
        assert wake.navigate(rt, "show sound", desk, turn) is None
        (rt / marker).unlink()
    assert wake.navigate(rt, "show sound", desk, ("123", 0)) is None
    assert not desk.done and not desk.kuwai.done


def test_repeat_plays_fixed_reply_only_after_mic_closes_and_stops_on_card(world, monkeypatch):
    rt, desk = world
    (rt / "state").write_text("idle")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "fake")
    monkeypatch.setenv("XDG_CACHE_HOME", str(rt.parent))
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    monkeypatch.setattr(do, "adapter", lambda: desk)
    events = []
    class Mic:
        stdout = None

        def __enter__(self):
            events.append("open")
            self.stdout = (rt / "state").open("rb")
            return self

        def terminate(self):
            self.stdout.close()

        def wait(self, timeout):
            pass

        def __exit__(self, *args):
            events.append("close")

    class Detector:
        phrase = wake.CUSTOM
        frame_bytes = 1

        def reset(self):
            self.vad = self
            self.actions = iter(("wake", "show displays"))

        def feed(self, frame):
            if events.count("open") == 2:
                do.ask(rt, "", "", "Allow?", [{"do": "agent_answer"}], voice=True)
            return next(self.actions)

    class Player:
        def __enter__(self):
            return self

        def poll(self):
            return 0

        def __exit__(self, *args):
            pass

    def spawn(argv, **kw):
        if "pw-record" in argv:
            return Mic()
        events.append(argv[-2:])
        return Player()

    monkeypatch.setattr(wake.subprocess, "Popen", spawn)
    wake.listen(Detector(), rt, hands_free=True, speak=True, repeat=True)
    assert events == ["open", "close", ["pw-play", str(rt.parent / "shuush/voice/show-displays.wav")], "open", "close"]
    assert do.pending_ask(rt)["say"] == "Allow?"
    assert desk.kuwai.done == ["ipc:island settings displays"] and not desk.done


def test_voice_reply_stops_as_soon_as_dictation_starts(wake_world, monkeypatch):
    rt, _ = wake_world
    (rt / "state").write_text("idle")
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    stopped = []

    class Player:
        def __enter__(self):
            return self

        def poll(self):
            (rt / "start_requested").touch()

        def kill(self):
            stopped.append(True)

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: Player())
    wake.play_reply(rt, "open settings")
    assert stopped == [True]
    assert not (rt / wake.SPEAKING).exists()


def test_play_reply_writes_atomic_speaking_marker_only_during_pw_play(wake_world, monkeypatch):
    rt, _ = wake_world
    (rt / "state").write_text("idle")
    marker = rt / wake.SPEAKING
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    monkeypatch.setattr(do, "now_ms", lambda: 1700000123456)
    replaces = []
    real_replace = Path.replace

    def track_replace(self, target):
        replaces.append((self.parent, self.name, Path(target)))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", track_replace)
    seen = {}

    class Player:
        def __enter__(self):
            assert not marker.exists()
            return self

        def poll(self):
            seen["exists"] = marker.exists()
            seen["mode"] = marker.stat().st_mode & 0o777
            seen["data"] = json.loads(marker.read_text(encoding="utf-8"))
            seen["temps"] = [p.name for p in rt.iterdir() if p.name.endswith(".tmp")]
            return 0

        def __exit__(self, *args):
            pass

    def spawn(argv, **kw):
        assert "pw-play" in argv
        assert not marker.exists()
        return Player()

    monkeypatch.setattr(wake.subprocess, "Popen", spawn)
    assert wake.play_reply(rt, "show calendar") is True
    assert seen == {
        "exists": True,
        "mode": 0o600,
        "data": {"at_ms": 1700000123456, "command": "show calendar"},
        "temps": [],
    }
    assert len(replaces) == 1
    assert replaces[0][0] == rt and replaces[0][1].startswith(f".{wake.SPEAKING}.") and replaces[0][2] == marker
    assert not marker.exists()


def test_play_reply_rejects_free_text_and_clears_stale_marker(wake_world, monkeypatch):
    rt, _ = wake_world
    (rt / "state").write_text("idle")
    marker = rt / wake.SPEAKING
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    spawned = []
    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    for bad in ("Open settings", "say hello world", "open launcher; rm -rf /", ""):
        marker.write_text('{"at_ms": 1, "command": "open settings"}')
        assert wake.play_reply(rt, bad) is False
        assert not marker.exists()
    assert spawned == []


def test_play_reply_removes_marker_on_privacy_cancel_error_and_interrupt(wake_world, monkeypatch):
    rt, _ = wake_world
    (rt / "state").write_text("idle")
    marker = rt / wake.SPEAKING
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)

    def run_interrupt(trigger):
        killed = []
        seen = []

        class Player:
            def __enter__(self):
                return self

            def poll(self):
                seen.append(json.loads(marker.read_text(encoding="utf-8")))
                trigger(seen[-1])
                return None

            def kill(self):
                killed.append(True)

            def __exit__(self, *args):
                pass

        monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: Player())
        res = wake.play_reply(rt, "show system")
        assert res is False and killed == [True]
        assert seen == [{"at_ms": seen[0]["at_ms"], "command": "show system"}]
        assert not marker.exists()

    run_interrupt(lambda _: (rt / "sensitive_field").touch())
    (rt / "sensitive_field").unlink()

    lock_flag = rt.parent / "kuwai" / "locked-fake"
    lock_flag.parent.mkdir(exist_ok=True)
    run_interrupt(lambda _: lock_flag.touch())
    lock_flag.unlink()

    run_interrupt(lambda doc: (rt / "wake.cancel").write_text(str(doc["at_ms"])))
    (rt / "wake.cancel").unlink()

    spawned = []
    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    (rt / "wake.cancel").write_text("777")
    marker.write_text('{"at_ms": 1, "command": "open settings"}')
    assert wake.play_reply(rt, "open settings", turn=("777", 999999)) is False
    assert spawned == [] and not marker.exists()
    (rt / "wake.cancel").unlink()

    marker.write_text('{"at_ms": 1, "command": "open settings"}')
    def boom(*a, **kw):
        raise OSError("no pw-play")
    monkeypatch.setattr(wake.subprocess, "Popen", boom)
    wake.play_reply(rt, "open settings")
    assert not marker.exists()

    killed = []
    class SlowPlayer:
        def __enter__(self):
            return self

        def poll(self):
            assert marker.exists()
            return None

        def kill(self):
            killed.append(True)

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: SlowPlayer())
    monkeypatch.setattr(wake.time, "sleep", lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        wake.play_reply(rt, "open controls")
    assert killed == [True] and not marker.exists()


def test_listen_clears_stale_speaking_marker_and_stops_repeat_on_reply_cancel(wake_world, monkeypatch):
    rt, desk = wake_world
    (rt / "state").write_text("idle")
    marker = rt / wake.SPEAKING
    marker.write_text('{"at_ms": 1, "command": "open launcher"}')
    monkeypatch.setenv("XDG_CACHE_HOME", str(rt.parent))
    monkeypatch.setattr(wake, "unlocked", lambda rt: True)
    monkeypatch.setattr(do, "adapter", lambda: desk)
    events = []
    seen_doc = {}

    class Mic:
        stdout = None

        def __enter__(self):
            assert not marker.exists()
            events.append("open")
            self.stdout = (rt / "state").open("rb")
            return self

        def terminate(self):
            self.stdout.close()

        def wait(self, timeout):
            pass

        def __exit__(self, *args):
            events.append("close")

    class Detector:
        phrase = wake.CUSTOM
        frame_bytes = 1

        def reset(self):
            self.vad = self
            self.actions = iter(("wake", "show displays"))

        def feed(self, frame):
            return next(self.actions)

    class Player:
        def __enter__(self):
            return self

        def poll(self):
            seen_doc.update(json.loads(marker.read_text(encoding="utf-8")))
            (rt / "wake.cancel").write_text(str(seen_doc["at_ms"]))
            return None

        def kill(self):
            events.append("kill")

        def __exit__(self, *args):
            pass

    def spawn(argv, **kw):
        if "pw-record" in argv:
            return Mic()
        events.append("play")
        return Player()

    monkeypatch.setattr(wake.subprocess, "Popen", spawn)
    wake.listen(Detector(), rt, hands_free=True, speak=True, repeat=True)
    assert events == ["open", "close", "play", "kill"]
    assert seen_doc["command"] == "show displays" and isinstance(seen_doc["at_ms"], int)
    assert not marker.exists()

    (rt / "wake.cancel").unlink()
    events.clear()
    wake.listen(Detector(), rt, hands_free=True, speak=False, repeat=False)
    assert events == ["open", "close"]
    assert not marker.exists()


def test_wake_confirmation_cannot_interrupt_a_new_take(wake_world, monkeypatch):
    rt, desk = wake_world
    monkeypatch.setattr(do, "_run", lambda *a, **kw: (0, "unlocked"))
    (rt / "state").write_text("idle")
    card = wake.propose(rt, "open settings")
    (rt / "state").write_text("recording")
    assert do.confirm(rt, desk, ask_id=card["ask_id"])["result"] == "not"
    assert not desk.done and not desk.kuwai.done


def test_custom_model_rejects_silence_and_unbounded_speech():
    pytest.importorskip("numpy")
    import shuush_wake_model as acoustic
    assert acoustic.LABELS == (wake.CUSTOM, *wake.COMMANDS)
    classifier = acoustic.Classifier()
    assert not classifier.predict(bytes(32000))
    assert not classifier.predict(b"\x12\x34" * 48000)


CONFUSION = table("confusion.tsv")


@pytest.mark.parametrize("said,want", CONFUSION, ids=[s for s, _ in CONFUSION])
def test_every_command_does_what_it_says(said, want):
    assert fake.outcome(said) == want


@pytest.mark.parametrize("said", lines("unsaid.txt"))
def test_nothing_out_of_the_grammar_is_ever_done(said):
    assert fake.outcome(said) in ("miss", "not", "nothing", "ask:teach")


MISHEARD = table("misheard.tsv")


@pytest.mark.parametrize("heard,meant", MISHEARD, ids=[h for h, _ in MISHEARD])
def test_a_mishearing_does_the_command_or_nothing(heard, meant):
    want = dict(CONFUSION)[meant]
    got = fake.outcome(heard)
    assert got in (want, "miss", "not", "ask:teach"), got


def test_most_mishearings_are_still_done_right():
    right = sum(fake.outcome(h) == dict(CONFUSION)[m] for h, m in MISHEARD)
    assert right / len(MISHEARD) >= 0.9, right


@pytest.mark.parametrize("said,want", [
    ("next monitor", {"verb": "monitor", "to": "next"}),
    ("focus the left screen", {"verb": "monitor", "to": "left"}),
    ("monitor two", {"verb": "monitor", "to": 2}),
    ("the second screen", {"verb": "monitor", "to": 2}),
    ("move this to the other screen", {"verb": "move_monitor", "to": "other"}),
    ("move this to workspace four", {"verb": "move_workspace", "n": 4, "stay": False}),
    ("move it to workspace for", {"verb": "move_workspace", "n": 4, "stay": False}),
    ("send this to workspace 5", {"verb": "move_workspace", "n": 5, "stay": True}),
    ("move this window to the 3rd workspace", {"verb": "move_workspace", "n": 3, "stay": False}),
    ("next workspace", {"verb": "workspace_step", "step": 1}),
    ("an empty workspace", {"verb": "workspace_empty"}),
    ("go back", {"verb": "back"}),
    ("make it full screen", {"verb": "window", "op": "fullscreen"}),
    ("float this", {"verb": "window", "op": "float"}),
    ("focus up", {"verb": "focus_dir", "dir": "up"}),
    ("move this left", {"verb": "swap", "dir": "left"}),
    ("open firefox", {"verb": "open", "name": "firefox"}),
    ("launch the calculator app", {"verb": "open", "name": "calculator"}),
    ("new zen window", {"verb": "new", "name": "zen"}),
    ("new terminal", {"verb": "new", "name": "terminal"}),
    ("close spotify", {"verb": "close_app", "name": "spotify"}),
    ("keyboard settings", {"verb": "settings", "page": "keyboard"}),
    ("search for weather in paris", {"verb": "search", "text": "weather in paris"}),
    ("volume up three times", {"verb": "volume", "op": "up", "times": 3}),
    ("turn the volume down", {"verb": "volume", "op": "down", "times": 1}),
    ("mute the mic", {"verb": "mic", "op": "mute"}),
    ("turn off do not disturb", {"verb": "dnd", "on": False}),
    ("open agents", {"verb": "panel", "name": "agents"}),
    ("run next wallpaper", {"verb": "run", "name": "next wallpaper"}),
])
def test_the_desktop_grammar(said, want):
    assert dd.parse_said(said, alias={}) == want


def test_phase_two_still_parses_the_same():
    assert g.parse("workspace three", alias={}) == {"verb": "workspace", "n": 3}
    assert g.parse("go to zen", alias={}) == {"verb": "focus", "name": "zen"}
    assert g.parse("close this window", alias={}) == {"verb": "close"}
    assert g.parse("new line", alias={}) == {"verb": "newline", "times": 1}


def test_one_word_alone_is_never_guessed_but_offered():
    assert g.parse("sand", alias={}) == {"verb": "miss", "near": "send"}
    assert g.repair("sand") == ""


def test_a_repair_swaps_at_most_one_word_in_three_and_must_still_parse():
    assert g.parse("scroll town", alias={})["verb"] == "scroll"
    assert g.parse("scroll town", alias={})["heard_as"] == "scroll down"
    assert g.repair("the cat sat on the mat") == ""
    assert g.parse("float like a butterfly", alias={})["verb"] == "miss"


def test_sound_keys_fold_what_a_recogniser_confuses():
    assert g.phonetic("send") == g.phonetic("sand") == g.phonetic("scent")
    assert g.phonetic("window") != g.phonetic("workspace")


def test_a_grammar_module_plugs_into_the_router_as_one_entry(monkeypatch, world):
    rt, d = world

    class Probe:
        @staticmethod
        def route(text, ctx):
            if g.normalise(text) != "ping the probe":
                return None
            return ctx["do"].act({"do": "probe", "say": "Pinged"}, ctx["rt"], ctx["ad"], ctx["take"])

        @staticmethod
        def act(plan, rt, ad, take="", do=None):
            return do.emit("did", take, "", rt=rt, verb="probe", say=plan["say"]) if plan.get("do") == "probe" else None

        @staticmethod
        def terms():
            return ["ping the probe"]

        @staticmethod
        def groups():
            return [("Probe", [("ping the probe", "Pings it")])]

    monkeypatch.setattr(do, "MODULES", do.MODULES + [Probe])
    assert do.route("Ping the probe.", fake.WINDOWS[0], rt, d)["say"] == "Pinged"
    assert "ping the probe" in do.command_terms() and any(x["area"] == "Probe" for x in do.command_groups())
    assert do.route("fullscreen", fake.WINDOWS[0], rt, d)["result"] == "did"


def test_the_list_has_every_area_once():
    areas = [x["area"] for x in do.command_groups()]
    assert len(areas) == len(set(areas))
    assert {"Writing", "Agents", "Screens", "Windows", "Apps", "Media and hardware", "Any shortcut"} <= set(areas)


def test_the_vocabulary_puts_the_command_words_first_and_stops_at_the_forks_limit():
    t = do.command_terms(dd.vocabulary_context(fake.Desk()))
    assert len(t) == g.MAX_TERMS and t[: len(g.CORE_TERMS)] == list(g.CORE_TERMS)
    assert "allow always" in t and "fullscreen" in t
    assert t.index("T3 Code") < t.index("Firefox") < t.index("mission control")
    assert len({x.lower() for x in t}) == len(t)


def test_the_terms_file_is_written_only_when_it_changes(tmp_path):
    p = tmp_path / "do-vocabulary.json"
    d = fake.Desk()
    assert dd.write_vocabulary(d, p) is True
    words = json.loads(p.read_text())
    assert "send" not in words and "Firefox" in words and len(words) <= g.MAX_TERMS - len(g.CORE_TERMS)
    assert dd.write_vocabulary(d, p) is False
    d.wins.append({"address": "0xe6", "class": "steam", "title": "Steam", "pid": 16, "workspace": "4", "x": 0, "y": 0})
    assert dd.write_vocabulary(d, p) is True


def test_a_window_bind_whose_window_lost_focus_asks_by_voice_and_goes_back_first(world):
    rt, d = world
    d.focus_on = "0xb2"
    r = do.route("fullscreen", fake.WINDOWS[0], rt, d)
    assert r["result"] == "ask" and r["voice"] is True and r["say"] == "Do it in T3 Code?" and d.kuwai.done == []
    assert do.tap(rt, d)["say"] == "Say yes to go ahead" and d.kuwai.done == []
    r = do.route("yes", fake.WINDOWS[0], rt, d)
    assert r["result"] == "did" and d.focus_on == "0xa1" and d.kuwai.done == ["bind:Fullscreen"]


def test_nothing_runs_on_a_window_while_a_kuwai_panel_has_the_keyboard(world, tmp_path):
    rt, d = world
    (tmp_path / "kuwai").mkdir()
    (tmp_path / "kuwai" / "keys").write_text("panel")
    r = do.route("fullscreen", fake.WINDOWS[0], rt, d)
    assert r["result"] == "not" and r["say"] == "Not done · a panel has the keyboard" and d.kuwai.done == []
    assert do.route("next wallpaper", fake.WINDOWS[0], rt, d)["result"] == "did"


def test_what_cant_be_taken_back_asks_first(world):
    rt, d = world
    r = do.route("run quit hyprland", fake.WINDOWS[0], rt, d)
    assert r["result"] == "ask" and r["voice"] is True and d.kuwai.done == []
    assert do.tap(rt, d)["result"] == "not" and d.kuwai.done == []
    assert do.route("confirm", fake.WINDOWS[0], rt, d)["result"] == "did" and d.kuwai.done == ["bind:Quit Hyprland"]
    r = do.route("close zen", fake.WINDOWS[0], rt, d)
    assert r["result"] == "ask" and r["voice"] is True and r["say"].startswith("Close Zen")
    assert do.tap(rt, d)["result"] == "not" and "close:0xb2" not in d.done


def test_a_near_miss_is_offered_and_a_tap_teaches_it(world, tmp_path):
    rt, d = world
    r = do.route("sand", fake.WINDOWS[0], rt, d)
    assert r["result"] == "ask" and r["verb"] == "teach" and "“send”" in r["say"] and d.done == []
    assert do.confirm(rt, d)["result"] == "did" and d.done == ["keys:Return"]
    assert g.aliases(tmp_path / "config/shuush/command-aliases.tsv") == {"sand": "send"}
    assert do.route("Sand.", fake.WINDOWS[0], rt, d)["result"] == "did" and d.done == ["keys:Return", "keys:Return"]


def test_a_private_miss_is_never_offered(world):
    rt, d = world
    r = do.route("sand", fake.WINDOWS[0], rt, d, private=True)
    assert r["result"] == "miss" and "heard" not in r


def test_open_goes_to_the_open_window_and_starts_what_isnt_open(world):
    rt, d = world
    assert do.route("open obsidian", fake.WINDOWS[0], rt, d)["say"] == "Go to Obsidian" and d.focus_on == "0xd5"
    assert do.route("open the calculator", fake.WINDOWS[0], rt, d)["result"] == "did"
    assert d.done[-1] == "launch:org.gnome.Calculator.desktop"
    assert do.route("open the pod bay doors", fake.WINDOWS[0], rt, d)["result"] == "not"


def test_go_to_starts_an_app_that_has_no_window(world):
    rt, d = world
    assert do.route("go to spotify", fake.WINDOWS[0], rt, d)["result"] == "did"
    assert d.done[-1] == "launch:spotify.desktop"


def test_without_kuwai_the_compositor_and_the_usual_tools_do_it(world):
    rt, _ = world
    d = fake.Desk(kuwai=False)
    w = fake.WINDOWS[0]
    assert do.route("fullscreen", w, rt, d)["result"] == "did" and d.done[-1] == "op:fullscreen"
    assert do.route("move this to workspace four", w, rt, d)["result"] == "did" and d.done[-1] == "op:move_workspace:4"
    assert do.route("focus the left screen", w, rt, d)["result"] == "did" and d.done[-1] == "op:focus_monitor:eDP-1"
    assert do.route("volume up", w, rt, d)["result"] == "did" and d.done[-1].startswith("cmd:wpctl set-volume")
    assert do.route("next track", w, rt, d)["result"] == "did" and d.done[-1] == "cmd:playerctl next"
    assert do.route("open settings", w, rt, d)["result"] == "not"


def test_a_fake_adapter_never_reaches_real_apps_or_commands(world):
    rt, _ = world

    class Bare(fake.Desk):
        apps = None
        launch = None
        run_cmd = None
        probe = None
        kuwai = None

    d = Bare(kuwai=False)
    d.kuwai = None
    assert dd._apps(d) == [] and dd.launch({"id": "firefox.desktop"}, d) is False and dd._exec(d, ["wpctl"]) is False
    assert dd.kuwai(d).available() is False


def test_the_hyprland_adapter_builds_lua_only_from_checked_values(monkeypatch):
    sent = []
    h = do.Hyprland()
    monkeypatch.setattr(h, "_dispatch", lambda lua, legacy=None: sent.append(lua) or True)
    assert h.op("fullscreen", {"address": "0xabc"}) and sent[-1] == 'hl.dsp.window.fullscreen({ mode = "fullscreen", window = "address:0xabc" })'
    assert h.op("move_workspace", {"address": "0xabc", "n": 4, "follow": False})
    assert sent[-1] == "hl.dsp.window.move({ window = \"address:0xabc\", workspace = 4, follow = false })"
    n = len(sent)
    assert not h.op("fullscreen", {"address": '0xabc" }) hl.dsp.exit() --'})
    assert not h.op("focus_monitor", {"name": 'DP-1" }) os.execute("x") --'})
    assert not h.op("move_workspace", {"address": "0xabc", "n": 11})
    assert not h.op("focus_dir", {"dir": "sideways"})
    assert len(sent) == n


def test_kuwai_binds_run_by_their_own_id_and_nothing_else(monkeypatch):
    calls = []
    monkeypatch.setattr(dd, "_run", lambda cmd, timeout=3.0: calls.append(cmd) or (0, "ok"))
    k = dd.Kuwai()
    k._palette = [{"id": "b12", "kind": "bind", "group": "Shell", "text": "Emoji"}]
    assert k.run(k.find("Emoji")) and calls[-1] == ["hyprctl", "dispatch", "kuwai.run('b12')"]
    assert not k.run({"id": "b1'); os.exit('"}) and len(calls) == 1
    assert not k.ipc("island", "open; rm", "x") and len(calls) == 1


def test_bind_descriptions_are_said_many_ways():
    v = [x for x, _ in dd.variants("Caffeine: keep awake (no dim, lock or sleep)")]
    assert "caffeine" in v and "caffeine keep awake" in v
    assert "float or tile" in [x for x, _ in dd.variants("Float / tile")]
    hits, score = dd.match_bind("next wallpaper", json.loads((LISTS / "palette.json").read_text()), loose=False)
    assert [h["text"] for h in hits] == ["Next wallpaper"] and score == 1.0
    assert dd.match_bind("next wall", json.loads((LISTS / "palette.json").read_text()), loose=False)[0] == []


def test_an_app_name_must_fit_well_to_start_anything():
    apps = fake.Desk().apps()
    assert [a["id"] for a in dd.match_app("firefox", apps)[0]] == ["firefox.desktop"]
    assert dd.match_app("money", apps) == ([], "")
    assert dd.match_app("at noon", apps) == ([], "")


def test_desktop_entries_are_read_from_the_xdg_dirs(tmp_path, monkeypatch):
    a = tmp_path / "data/applications"
    a.mkdir(parents=True)
    (a / "probe.desktop").write_text("[Desktop Entry]\nType=Application\nName=Probe\nExec=probe %U\nKeywords=test;x;\n")
    (a / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\nExec=h\n")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    got = dd.apps()
    assert [x["name"] for x in got] == ["Probe"] and got[0]["keywords"] == ["test", "x"]


def test_teach_keeps_one_line_a_phrase(tmp_path):
    p = tmp_path / "a.tsv"
    assert dd.teach("Nest window.", "next window", p) and dd.teach("nest window", "next window", p)
    assert p.read_text().count("nest window\tnext window") == 1
    assert not dd.teach("x\ty", "send", p) and not dd.teach("send", "send", p)


def test_the_cli_lists_and_teaches(tmp_path, monkeypatch, capsys):
    assert do.main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["area"] == "Writing"
    assert do.main(["teach", "nest window", "next window"]) == 0
    assert g.aliases()["nest window"] == "next window"


def test_wire_keeps_the_command_words_inline_and_names_the_terms_file_when_the_fork_reloads_it():
    import shuush_wire as w
    items = {i["key"]: i["value"] for i in w.plan("pp", commands=True, vocab_file="/state/shuush/do-vocabulary.json")}
    assert items["profiles.do.vocabulary.terms"] == list(g.CORE_TERMS)
    assert items["profiles.do.vocabulary.terms_file"] == "/state/shuush/do-vocabulary.json"
    items = {i["key"]: i["value"] for i in w.plan("pp", commands=True)}
    assert "profiles.do.vocabulary.terms_file" not in items and "fullscreen" in items["profiles.do.vocabulary.terms"]


def test_the_reload_capability_is_the_forks_own_log_line():
    import shuush_caps
    assert shuush_caps.CAPS["profile_vocab_reload"][0] == "mark:Profile vocabulary reloaded"


def test_a_window_that_fills_the_screen_is_not_resized_pinned_or_centred(world):
    rt, d = world
    d.wins[0]["fullscreen"] = 1
    for said in ("make it bigger", "pin this", "centre this"):
        r = do.route(said, fake.WINDOWS[0], rt, d)
        assert r["result"] == "not" and r["say"] == "Not while it fills the screen" and d.kuwai.done == []


def test_the_vocabulary_leaves_out_bind_phrases_that_differ_only_by_a_side():
    t = do.command_terms(dd.vocabulary_context(fake.Desk()))
    assert "focus left" not in t and "move window left" not in t and "next screen" not in t
    assert "do not disturb" not in t[len(g.CORE_TERMS):] and "mission control" in t


def test_what_the_recogniser_doubles_or_leads_with_is_still_the_command():
    assert dd.parse_said("Turn off do do not disturb.", alias={}) == {"verb": "dnd", "on": False}
    assert g.parse("Or redo.", alias={}) == {"verb": "redo"}
    assert dd.parse_said("Show me the agents's panel", alias={}) == {"verb": "panel", "name": "agents"}
    assert g.parse("workspace free", alias={}) == {"verb": "workspace", "n": 3}


def test_a_plural_s_the_recogniser_added_still_finds_the_bind():
    pal = json.loads((LISTS / "palette.json").read_text())
    assert [h["text"] for h in dd.match_bind("next wallpapers", pal, loose=False)[0]] == ["Next wallpaper"]
    assert [h["text"] for h in dd.match_bind("wallpapers", pal, loose=False)[0]] == ["Wallpapers"]


def test_a_near_miss_is_offered_only_when_every_word_that_differs_sounds_alike(world):
    rt, d = world
    assert do.teachable("stop listening", {}, d) == ("", do.teachable("stop listening", {}, d)[1])
    assert do.teachable("sand", {}, d)[0] == "send"
    assert do.teachable("next windoe", {}, d)[0] in ("", "next window")


def test_a_grammar_word_alone_never_runs_a_bind_by_the_head_of_its_description():
    pal = json.loads((LISTS / "palette.json").read_text())
    assert dd.match_bind("brightness", pal, loose=False)[0] == []


def test_short_app_fragment_teaches_only_the_chosen_app(world):
    rt, ad = world
    entries = ad.apps() + [dict(fake.APPS[0], id="zed.desktop", name="Zed")]
    ad.apps = lambda: entries
    card = do.route("open z", ad.active(), rt, ad)
    assert card["result"] == "ask" and card["voice"] and not ad.done
    options = [o["say"] for o in card["options"]]
    choice = options.index("open Zed") + 1
    assert do.confirm(rt, ad, pick=choice, chosen=True, ask_id=card["ask_id"])["result"] == "did"
    assert ad.kuwai.done == ["bind:Zed"] and not ad.done
    assert do.route("open z", ad.active(), rt, ad)["result"] == "did"
    assert ad.kuwai.done == ["bind:Zed", "bind:Zed"]


def test_private_app_miss_never_writes_alias_or_heard_words(world):
    rt, ad = world
    r = do.route("open z", ad.active(), rt, ad, private=True)
    assert r["result"] == "not" and "heard" not in r
    assert not do.misses_log().exists() and not (rt / "do_ask.json").exists()


def test_matching_app_uses_kuwai_bridge_and_an_old_kuwai_uses_original_path(world):
    rt, ad = world
    ad.kuwai.has_app_launcher = lambda: True
    r = do.route("focus Discord", ad.active(), rt, ad)
    assert r["result"] == "did" and ad.kuwai.done == ["ipc:apps open discord"] and not ad.done
    ad.kuwai.has_app_launcher = lambda: False
    assert do.route("focus Discord", ad.active(), rt, ad)["result"] == "did"
    assert ad.kuwai.done[-1] == "bind:Discord" and not ad.done


def test_ipc_discovery_requires_open_on_the_apps_target(monkeypatch):
    kuwai = dd.Kuwai()
    monkeypatch.setattr(kuwai, "available", lambda: True)
    monkeypatch.setattr(dd.shutil, "which", lambda _: "/fake/qs")
    for listing, expected in (("target apps\n  function open(desktopId: string): bool", True),
                              ("target apps\n  function ping(): void\ntarget island\n  function open(x: string): void", False)):
        def probe(argv):
            assert argv == ["qs", "ipc", "-p", kuwai.shell(), "show"]
            return 0, listing
        monkeypatch.setattr(dd, "_run", probe)
        assert kuwai.has_app_launcher() == expected


def test_monitor_workspace_uses_kuwai_physical_monitor_base(monkeypatch):
    calls = []
    monkeypatch.setattr(do, "_run", lambda argv: (calls.append(argv) or (0, "true")))
    h = do.Hyprland()
    assert h.op("workspace_monitor", {"name": "DP-3", "n": 3})
    [argv] = calls
    assert argv[:2] == ["hyprctl", "repl"] and 'm.name == "DP-3"' in argv[2]
    assert "kuwai.go_ws(m.name, kuwai.workspaces.base(m) + 3)" in argv[2]
    assert not h.op("workspace_monitor", {"name": 'x")', "n": 3})
    assert not h.op("workspace_monitor", {"name": "DP-3", "n": 11})
    assert len(calls) == 1


def test_cider_catalog_ambiguity_and_failure_do_not_control_other_players(world):
    rt, ad = world
    calls = []
    class Cider:
        def request(self, method, path, body=None):
            calls.append((method, path, body))
            if method == "GET":
                return {"results": {"albums": {"data": [{"type": "albums", "id": "1", "attributes": {"name": "River"}}]},
                                    "songs": {"data": [{"type": "songs", "id": "2", "attributes": {"name": "River"}}]}}}
            raise OSError("offline")
    ad.cider = Cider()
    r = do.route("play River on Cider", ad.active(), rt, ad)
    assert r["result"] == "ask" and len(r["options"]) == 2 and calls[0][0] == "GET"
    p = do.confirm(rt, ad, pick=2, chosen=True, ask_id=r["ask_id"])
    assert calls[-1] == ("POST", "playback/play-item", {"type": "albums", "id": "1"})
    assert p["result"] == "failed" and not ad.done and not ad.kuwai.done


def test_f10_vocabulary_keeps_title_words_only_in_private_runtime(world):
    rt, ad = world
    ad.wins[0]["title"] = "Juniper review"
    ad.wins[2]["title"] = "Hiddenword terminal"
    assert dd.write_vocabulary(ad)
    file = dd.vocab_path()
    assert file.parent == rt and file.stat().st_mode & 0o777 == 0o600
    terms = json.loads(file.read_text())
    assert {"Cider", "Juniper"} <= set(terms) and not {"DP-3", "eDP-1"} & set(terms)
    assert "Hiddenword" not in terms and not do.ledger().exists()


def test_model_only_proposes_and_private_commands_skip_it(world, monkeypatch):
    import shuush_do_model as model
    rt, ad = world
    proposals = []
    monkeypatch.setenv("SHUUSH_DO_MODEL", model.MODEL)
    monkeypatch.setattr(model, "propose", lambda text, apps: proposals.append(text) or "open Discord")
    r = do.route("could I have my chat back", ad.active(), rt, ad)
    assert r["result"] == "ask" and not ad.done and not ad.kuwai.done
    do.dismiss(rt, ask_id=r["ask_id"])
    do.route("could I have my chat back", ad.active(), rt, ad, private=True)
    assert proposals == ["could I have my chat back"]


@pytest.mark.parametrize("text,entry", [
    ("bring Firefox back to me", "open firefox"),
    ("take me to desktop three", "workspace 3"),
    ("bring up workspace 3 on the laptop display", "workspace 3 on the laptop screen"),
    ("focus monitor number 2 again", "focus monitor 2"),
    ("put the music on hold", "pause"),
    ("put the music on hold in Cider", "pause on cider"),
    ("move my window to workspace two on monitor 1", "move this to workspace 2 on monitor 1"),
    ("send my window to workspace 2", "send this to workspace 2"),
    ("could you send my window to workspace 2", "send this to workspace 2"),
    ("could we raise the volume a little", "volume up"),
])
def test_model_candidates_are_grounded_in_the_requested_task(text, entry):
    import shuush_do_model as model

    assert model.candidates(text, ["Firefox", "Cider"]) == [entry]


@pytest.mark.parametrize("text", [
    "I have two apples", "thank you", "this screen is too bright", "don't pause the music",
    "how many workspaces do I have", "workspace two was busy all day", "I was listening to music",
])
def test_unrelated_or_negated_text_never_reaches_the_model(text, monkeypatch):
    import shuush_do_model as model
    monkeypatch.setenv("SHUUSH_DO_MODEL", model.MODEL)

    def unexpected(*args, **kwargs):
        pytest.fail("opened a model connection for an utterance with no command candidates")

    monkeypatch.setattr(model.http.client, "HTTPConnection", unexpected)
    assert model.propose(text, ["Firefox"]) == ""


def test_model_rejects_output_outside_schema_and_skips_builds(monkeypatch):
    import shuush_do_model as model
    from types import SimpleNamespace
    monkeypatch.setenv("SHUUSH_DO_MODEL", model.MODEL)
    monkeypatch.setattr(model.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    calls = []
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 11434)
        def request(self, method, path, raw, headers):
            body = json.loads(raw)
            assert body["options"]["num_gpu"] == 0 and body["keep_alive"] == "15s"
            assert "format" in body and not body["think"]
            calls.append(path)
        def getresponse(self):
            msg = {"say": "open invented"}
            return SimpleNamespace(status=200, read=lambda size: json.dumps({"message": {"content": json.dumps(msg)}}))
        def close(self):
            pass
    monkeypatch.setattr(model.http.client, "HTTPConnection", Connection)
    assert model.propose("bring firefox back", ["Firefox"]) == ""
    monkeypatch.setattr(model.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    assert model.propose("bring firefox back", ["Firefox"]) == ""
    assert calls == ["/api/chat"]


def test_model_suggestion_waits_then_uses_the_named_workspace_handler(world, monkeypatch):
    import shuush_do_model as model
    from types import SimpleNamespace

    rt, ad = world
    monkeypatch.setenv("SHUUSH_DO_MODEL", model.MODEL)
    monkeypatch.setattr(model.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    phrase = "workspace 3 on the laptop screen"

    class Connection:
        def __init__(self, host, port, timeout):
            assert timeout == model.TIMEOUT

        def request(self, method, path, raw, headers):
            assert (method, path) == ("POST", "/api/chat")
            assert json.loads(raw)["format"]["properties"]["say"]["enum"] == ["none", phrase]

        def getresponse(self):
            reply = {"message": {"content": json.dumps({"say": phrase})}}
            return SimpleNamespace(status=200, read=lambda size: json.dumps(reply))

        def close(self):
            pass

    monkeypatch.setattr(model.http.client, "HTTPConnection", Connection)
    r = do.route("could you show me workspace 3 on the laptop display again", ad.active(), rt, ad)
    assert r["result"] == "ask" and not ad.done and not ad.kuwai.done
    assert do.confirm(rt, ad, ask_id=r["ask_id"])["result"] == "did"
    assert ad.done == ["op:workspace_monitor:eDP-1:3"]


def test_model_asks_only_an_ollama_on_this_machine(monkeypatch):
    import shuush_do_model as model
    monkeypatch.delenv("PP_LOCAL_URL", raising=False)
    monkeypatch.delenv("SHUUSH_DO_MODEL_URL", raising=False)
    assert model.endpoint() == ("127.0.0.1", 11434)
    monkeypatch.setenv("PP_LOCAL_URL", "http://localhost:11500")
    assert model.endpoint() == ("localhost", 11500)
    for url in ("http://10.0.0.2:11434", "https://127.0.0.1:11434", "http://example.com", "http://127.0.0.1:x"):
        monkeypatch.setenv("SHUUSH_DO_MODEL_URL", url)
        assert model.endpoint() is None
    monkeypatch.setenv("SHUUSH_DO_MODEL", model.MODEL)
    assert model.propose("bring firefox back", ["Firefox"]) == ""


def test_vocabulary_puts_the_apps_opened_most_lately_first(world):
    rt, ad = world
    entries = ad.apps()
    last = entries[-1]["id"].removesuffix(".desktop")
    ad.launch_counts = lambda: {last: {"n": 3, "t": 0}, "nothing-installed": {"n": 99, "t": 0}}
    names = dd.vocabulary_context(ad)["apps"]
    assert names[0] == entries[-1]["name"] and sorted(names) == sorted(dd.app_names(entries))
    ad.launch_counts = lambda: {last: "junk"}
    assert dd.vocabulary_context(ad)["apps"] == dd.app_names(entries)


def test_a_repeated_command_counts_once_and_a_misheard_app_is_offered_by_sound(world):
    rt, ad = world
    assert g.normalise("Open Discord. Open Discord.") == "open discord"
    assert g.normalise("go go") == "go go"
    entries = ad.apps() + [dict(fake.APPS[0], id="com.mitchellh.ghostty.desktop", name="Ghostty")]
    ad.apps = lambda: entries
    for heard in ("Open Ghost Teep.", "Open go state."):
        card = do.route(heard, ad.active(), rt, ad)
        assert card["result"] == "ask" and card["options"][0]["say"] == "open Ghostty", heard
        do.dismiss(rt, ask_id=card["ask_id"])
    assert not ad.done and not ad.kuwai.done


def test_cider_hears_place_on_as_play_song():
    assert dd.words.parse("place on river on cider") == {"verb": "cider", "op": "search", "kind": "songs", "query": "river"}


def test_cider_token_is_read_from_its_config_and_sent_only_as_a_header(tmp_path, monkeypatch):
    import shuush_cider
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg = tmp_path / "sh.cider.genten" / "spa-config.yml"
    cfg.parent.mkdir()
    client = shuush_cider.Cider()
    assert client.token() == ""
    cfg.write_text("connectivity:\n  apiTokens:\n    - {name: Other, token: aaa}\n    - {name: Shuush, token: bbb}\n")
    assert client.token() == "bbb"
    cfg.write_text("connectivity:\n  apiTokens:\n    - {name: Other, token: aaa}\n    - {name: More, token: ccc}\n")
    assert client.token() == ""
    cfg.write_text("connectivity: [unclosed")
    assert client.token() == ""
    cfg.write_text("connectivity:\n  apiTokens:\n    - {name: Other, token: aaa}\n")
    sent = []

    class Conn:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 10767)

        def request(self, method, path, body, headers):
            sent.append((method, path, body, headers))

        def getresponse(self):
            from types import SimpleNamespace
            return SimpleNamespace(status=200, read=lambda n: b'{"data": {"name": "River"}}')

        def close(self):
            pass

    monkeypatch.setattr(shuush_cider.http.client, "HTTPConnection", Conn)
    assert client.request("GET", "playback/now-playing") == {"name": "River"}
    [(method, path, body, headers)] = sent
    assert headers["apptoken"] == "aaa" and "aaa" not in path and body is None


def test_a_bare_next_is_the_player_and_goes_to_cider_only_when_cider_is_set_up(world, tmp_path, monkeypatch):
    assert dd.words.parse("next") == {"verb": "media", "op": "next"}
    assert dd.words.parse("next on cider") == {"verb": "cider", "op": "next"}
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    import shuush_cider
    assert not shuush_cider.Cider().config.is_file()


def test_workspace_goes_through_kuwai_and_falls_back_when_it_has_no_desktops(monkeypatch):
    calls = []
    answers = {}
    monkeypatch.setattr(do, "_run", lambda argv: (calls.append(argv[2]) or answers.get(argv[2], (0, "ok"))))
    monkeypatch.setattr(dd, "kuwai", lambda ad=None: type("K", (), {"available": lambda self: True})())
    h = do.Hyprland()
    assert h.workspace(3) and calls == ["kuwai.desktop(3)"]
    answers["kuwai.desktop(3)"] = (1, "error: attempt to call a nil value")
    calls.clear()
    assert h.workspace(3) and calls == ["kuwai.desktop(3)", "hl.dsp.focus({ workspace = 3 })"]
    assert not h.workspace(11)


SCREENS = [
    {"name": "DP-3", "x": 1920, "y": 0, "focused": True, "make": "Acer Technologies", "model": "XV272U X1", "area": 9},
    {"name": "eDP-1", "x": 0, "y": 360, "focused": False, "make": "California Institute of Technology", "area": 4},
]


@pytest.mark.parametrize("said,want", [
    ("monitor 2 workspace 2", (2, 2)), ("workspace 2 monitor 2", (2, 2)), ("monitor two workspace two", (2, 2)),
    ("second monitor workspace three", (3, 2)), ("workspace 3 on the laptop screen", (3, "laptop")),
    ("the second monitor's workspace 3", (3, 2)), ("workspace three of the second screen", (3, 2)),
    ("go to monitor one workspace 2", (2, 1)), ("workspace 4 on the acer monitor", (4, "named:acer")),
    ("pointer one workspace two", (2, 1)),
    ("workspace two on the laptop screen screen", (2, "laptop")),
])
def test_a_screen_and_its_workspace_are_heard_in_either_order(said, want):
    p = dd.words.parse(g.normalise(said))
    assert p == {"verb": "workspace_monitor", "n": want[0], "to": want[1]}


@pytest.mark.parametrize("said,want", [
    ("laptop screen", "laptop"), ("the laptop", "laptop"), ("main screen", "main"), ("the other monitor", "other"),
    ("next monitor", "next"), ("the acer screen", "named:acer"), ("pointer one", 1), ("monitor number two", 2),
    ("show me monitor two", 2), ("take me to the laptop screen", "laptop"),
    ("go to monitor one one", 1),
])
def test_a_screen_is_heard_by_number_side_kind_or_maker(said, want):
    assert dd.words.parse(g.normalise(said)) == {"verb": "monitor", "to": want}


@pytest.mark.parametrize("said", ["monday workspace one", "monitor workspace two", "this screen", "the monitor is new",
                                  "my laptop screen is cracked", "pointer", "the other one", "monitor one two"])
def test_a_screen_without_its_number_or_name_is_not_guessed(said):
    p = dd.words.parse(g.normalise(said))
    assert p is None or p["verb"] not in ("monitor", "workspace_monitor", "move_workspace", "move_monitor")


def test_move_to_a_screens_workspace_keeps_send_and_move_apart():
    assert dd.words.parse("move this to workspace 4 on the laptop screen") == {
        "verb": "move_workspace", "n": 4, "stay": False, "to": "laptop"}
    assert dd.words.parse("send this to monitor one workspace five") == {
        "verb": "move_workspace", "n": 5, "stay": True, "to": 1}


def test_screens_are_numbered_left_to_right_as_the_island_shows_them():
    assert dd.screen_for(1, SCREENS)["name"] == "eDP-1" and dd.screen_for(2, SCREENS)["name"] == "DP-3"
    assert dd.screen_for(3, SCREENS) is None
    assert dd.screen_for("left", SCREENS)["name"] == "eDP-1" and dd.screen_for("right", SCREENS)["name"] == "DP-3"
    assert dd.screen_for("other", SCREENS)["name"] == "eDP-1" and dd.screen_for("laptop", SCREENS)["name"] == "eDP-1"
    assert dd.screen_for("main", SCREENS)["name"] == "DP-3" and dd.screen_for("named:acer", SCREENS)["name"] == "DP-3"
    assert dd.screen_for("named:dell", SCREENS) is None and dd.screen_for("left", SCREENS[:1]) is None
    stacked = [dict(SCREENS[0], x=0, y=1440), dict(SCREENS[1], x=0, y=0)]
    assert dd.screen_for(1, stacked)["name"] == "eDP-1"
    assert [dd.screen_label(m) for m in SCREENS] == ["Acer", "Laptop"]


def test_a_window_goes_to_another_screens_workspace_by_kuwai(world):
    rt, ad = world
    r = do.route("move this to workspace 4 on the laptop screen", ad.active(), rt, ad)
    assert r["result"] == "did" and ad.done == ["op:move_workspace_monitor:eDP-1:4"]
    assert r["say"] == "Moved to workspace 4 · Laptop"
    ad.done.clear()
    assert do.route("move this to workspace 4 on monitor two", ad.active(), rt, ad)["result"] == "did"
    assert ad.done == ["op:move_workspace_monitor:DP-3:4"] and not ad.kuwai.done
    assert do.route("workspace 3 on monitor 7", ad.active(), rt, ad)["say"] == "Which screen?"


def test_relative_screen_uses_the_monitor_at_key_down_when_focus_changes(world):
    rt, ad = world
    win = dict(ad.active(), monitor_id=2)
    ad.focus_on = "0xc3"
    screens = [dict(SCREENS[0], id=2, focused=False), dict(SCREENS[1], id=1, focused=True)]
    ad.monitors = lambda: screens
    assert do.route("next monitor", win, rt, ad)["result"] == "did"
    assert ad.done == ["op:focus_monitor:eDP-1"]
    ad.done.clear()
    assert do.route("move this to the other screen", win, rt, ad)["result"] == "did"
    assert ad.done == ["op:move_monitor:eDP-1"]


def test_moving_a_window_to_a_screens_workspace_is_one_checked_lua_call(monkeypatch):
    calls = []
    monkeypatch.setattr(do, "_run", lambda argv: (calls.append(argv) or (0, "true")))
    h = do.Hyprland()
    assert h.op("move_workspace_monitor", {"name": "eDP-1", "n": 4, "address": "0xabc", "follow": True})
    [argv] = calls
    assert argv[:2] == ["hyprctl", "repl"] and 'm.name == "eDP-1"' in argv[2]
    assert "kuwai.workspaces.base(m) + 4" in argv[2] and 'window = "address:0xabc"' in argv[2]
    assert "if true then kuwai.go_ws(m.name, id) end" in argv[2]
    assert not h.op("move_workspace_monitor", {"name": 'x")', "n": 4, "address": "0xabc"})
    assert not h.op("move_workspace_monitor", {"name": "eDP-1", "n": 0, "address": "0xabc"})
    assert not h.op("move_workspace_monitor", {"name": "eDP-1", "n": 4, "address": "nope"})
    assert len(calls) == 1


def test_the_vocabulary_names_the_screens_by_their_makers(world):
    rt, ad = world
    ctx = dd.vocabulary_context(ad)
    assert ctx["screens"] == ["Laptop", "Acer"]
    terms = dd.terms(ctx)
    assert "Acer screen" in terms and "monitor two" in terms and "laptop screen" in terms
