"""The Do key across the desktop: screens, workspaces, windows, apps, the shell's
panels, media, any key bind by its description; near misses offered and taught; the
command profile's vocabulary. A fake desk (tests/commands/desk.py) records what would
be done: no compositor, shell, player or app is ever reached."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests" / "commands"))
import desk as fake  # noqa: E402
import shuush_command as g  # noqa: E402
import shuush_do as do  # noqa: E402
import shuush_do_desktop as dd  # noqa: E402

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
