"""A take is private unless its field is known not to be (audit 2026-11-29, B1-B3, B5, B7).

The AT-SPI trees are recorded fixtures (tests/fixtures/atspi), read through a
stand-in for gi's Atspi; terminals are real ptys in the modes a shell, a full-screen
program and a password prompt leave them in. Nothing here asks the live session.
"""
import json
import os
import subprocess
import sys
import termios
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_dictation_pass import ROOT, LIBEXEC
from test_privacy_delivery import box, cloud, pp_copy, run  # noqa: F401  (fixtures)

sys.path.insert(0, str(LIBEXEC))
import voxtype_screen_ctx as sc  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/atspi"


# ── a stand-in for gi.repository.Atspi over a recorded tree ──────────────────────


class _States:
    def __init__(self, names):
        self.names = set(names)

    def contains(self, st):
        return st in self.names


class _Node:
    def __init__(self, d, pid=0, parent=None):
        self.parent = parent
        self.d, self.pid = d, d.get("pid", pid)
        self.kids = [_Node(c, self.pid, self) for c in d.get("children", [])]

    def get_role(self):
        return self.d["role"]

    def get_role_name(self):
        return self.d["role"]

    def get_name(self):
        return self.d.get("name", "")

    def get_state_set(self):
        return _States(self.d.get("states", []))

    def get_attributes(self):
        return dict(self.d.get("attrs", {}))

    def get_child_count(self):
        return len(self.kids)

    def get_child_at_index(self, i):
        return self.kids[i]

    def get_parent(self):
        return self.parent

    def get_index_in_parent(self):
        return self.parent.kids.index(self) if self.parent else -1

    def get_process_id(self):
        return self.pid

    def get_text_iface(self):
        return self if "text" in self.d else None

    def get_collection_iface(self):
        return None

    def get_extents(self, _coord):
        e = self.d.get("extents")
        if not e:
            raise RuntimeError("no extents")
        return SimpleNamespace(x=e[0], y=e[1], width=e[2], height=e[3])


class FakeAtspi:
    Role = SimpleNamespace(PASSWORD_TEXT="password text")
    StateType = SimpleNamespace(FOCUSED="focused", EDITABLE="editable", SHOWING="showing", VISIBLE="visible",
                                DEFUNCT="defunct", ACTIVE="active")
    CoordType = SimpleNamespace(WINDOW="window")
    Text = SimpleNamespace(
        get_character_count=lambda node: len(node.d["text"]),
        get_caret_offset=lambda node: len(node.d["text"]),
        get_text=lambda node, start, end: node.d["text"][start:end],
    )

    def __init__(self, *names):
        apps = [a for n in names for a in json.loads((FIXTURES / f"{n}.json").read_text())["apps"]]
        self.desktop = _Node({"role": "desktop frame", "children": apps})

    def get_desktop(self, _):
        return self.desktop


def probe(fixture, pid, cls, title="", **kw):
    atspi = FakeAtspi(*([fixture] if fixture else []))
    return sc.collect(pid, cls, title, sensitivity_only=True, atspi=atspi, **kw)


@pytest.mark.parametrize("case", ["exact", "different", "extra_space", "selected", "moved", "new_field",
                                  "password", "no_edit", "failed", "no_change", "missing_caret", "superseded"])
def test_range_edit_is_bound_to_the_original_field_and_verified(tmp_path, case):
    rt = tmp_path / "voxtype"
    folder = rt / "takes/123"
    folder.mkdir(parents=True)
    (rt / "current_capture").write_text("456" if case == "superseded" else "123")
    api = FakeAtspi("firefox-textarea")
    field = api.desktop.kids[0].kids[0].kids[0].kids[1]
    field.path, field.app = "/field", SimpleNamespace(bus_name=":1.90")
    field.d.update(text="draft|tail", caret=5)
    field.get_editable_text_iface = lambda: None if case == "no_edit" else field
    api.Text = SimpleNamespace(**{**vars(api.Text), "get_caret_offset": lambda n: n.d["caret"],
                                  "get_n_selections": lambda n: n.d.get("selections", 0)})
    edits = []

    def remove(node, start, end):
        edits.append((node, start, end))
        if case not in ("failed", "no_change"):
            node.d.update(text=node.d["text"][:start] + node.d["text"][end:], caret=start)
        return case != "failed"

    api.EditableText = SimpleNamespace(delete_text=remove)
    (folder / "target_window").write_text(json.dumps({"pid": 100, "class": "firefox"}))
    stamp = sc.collect(100, "firefox", "", sensitivity_only=True, atspi=api)["field"]
    assert stamp == {"bus": ":1.90", "path": "/field", "caret": 5, "count": 10}
    if case == "missing_caret":
        del stamp["caret"]
    (folder / "target_field").write_text(json.dumps(stamp))
    expected = " e\u0301 \U0001f44b" * 25
    shown = {"different": expected[:-1] + "x", "extra_space": expected + " "}.get(case, expected)
    field.d.update(text="draft" + shown + "|tail", caret=5 + len(shown) - int(case == "moved"),
                   selections=int(case == "selected"))
    if case == "new_field":
        field.path = "/another"
    if case == "password":
        field.d["attrs"] = {"text-input-type": "password"}
    assert sc.check_destination(folder, atspi=api) == (case not in ("new_field", "password"))
    assert sc.check_destination(folder, expected, api) == (case == "exact")
    if case in ("exact", "failed", "no_change"):
        assert edits == [(field, 5, 5 + len(expected))]
    else:
        assert not edits
    if case == "exact":
        assert field.d["text"] == "draft|tail"
        assert not sc.check_destination(folder, expected, api) and len(edits) == 1


# ── B1: the AT-SPI probe ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("fixture,pid,cls,known", [
    ("firefox-textarea", 100, "firefox", "atspi"),
    ("chromium-contenteditable", 200, "chromium", "atspi"),
    ("t3code-no-tree", 2926511, "com.t3tools.T3Code", "app"),     # an editor with no tree to ask
    ("", 0, "code", "app"),                                       # not in the tree at all
])
def test_everyday_fields_are_known_and_not_private(fixture, pid, cls, known, monkeypatch):
    monkeypatch.delenv("PP_TEXT_APPS", raising=False)
    monkeypatch.setattr(sc, "CONF", Path("/nonexistent"))
    r = probe(fixture, pid, cls)
    assert r["private"] is False and r["password"] is False and r["known"] == known, r


@pytest.mark.parametrize("fixture,pid,cls,why", [
    ("chromium-password-entry", 200, "chromium", "password field"),
    ("gtk-password-text", 300, "seahorse-like", "password field"),
])
def test_a_password_field_is_private_by_role_or_by_its_input_type(fixture, pid, cls, why):
    r = probe(fixture, pid, cls)
    assert r["private"] is True and r["password"] is True and r["why"] == why, r
    assert r["draft"] == r["screen"] == ""


@pytest.mark.parametrize("fixture,pid,cls,why", [
    ("firefox-button-focused", 100, "firefox", "unknown: role:push-button"),
    ("firefox-page-focused", 100, "firefox", "unknown: role:document-web"),
    ("t3code-no-tree", 999, "brave-browser", "unknown: app not in the accessibility tree"),
    ("t3code-no-tree", 2926511, "some-app", "unknown: no focused field"),
])
def test_what_nobody_can_tell_is_private(fixture, pid, cls, why, monkeypatch):
    monkeypatch.delenv("PP_TEXT_APPS", raising=False)
    monkeypatch.setattr(sc, "CONF", Path("/nonexistent"))
    r = probe(fixture, pid, cls)
    assert r["private"] is True and r["password"] is False and r["known"] == "" and r["why"] == why, r


def test_the_editor_list_can_be_emptied(monkeypatch):
    monkeypatch.setenv("PP_TEXT_APPS", "")
    r = probe("t3code-no-tree", 2926511, "com.t3tools.T3Code")
    assert r["private"] is True and r["why"] == "unknown: no focused field"


def test_a_password_field_wins_over_the_editor_list(monkeypatch):
    monkeypatch.setenv("PP_TEXT_APPS", "chromium")
    assert probe("chromium-password-entry", 200, "chromium")["password"] is True


def test_no_bus_and_nothing_known_is_no_answer(monkeypatch):
    monkeypatch.setattr(sc, "_load_atspi", lambda: None)
    monkeypatch.setenv("PP_TEXT_APPS", "")
    assert sc.collect(0, "firefox", "x", sensitivity_only=True) is None


# ── B1: terminals, by the mode of their ptys ─────────────────────────────────────


@pytest.fixture
def terminal():
    """A stand-in terminal emulator: a process whose child runs on a pty set to `mode`."""
    made = []

    def make(mode):
        master, slave = os.openpty()
        a = termios.tcgetattr(slave)
        if mode == "password":          # sudo, ssh, passwd, read -s
            a[3] = (a[3] & ~termios.ECHO) | termios.ICANON
        elif mode == "raw":             # a shell at its prompt, vim, an agent's TUI
            a[3] &= ~(termios.ECHO | termios.ICANON)
        else:                           # an ordinary program
            a[3] |= termios.ECHO | termios.ICANON
        termios.tcsetattr(slave, termios.TCSANOW, a)
        emu = subprocess.Popen(["sh", "-c", "exec 3<&0; sleep 30 <&3 3<&- & wait"], stdin=slave if mode != "none" else subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(slave)
        made.append((emu, master))
        end = time.monotonic() + 3
        while time.monotonic() < end and not sc._children(emu.pid, "/proc").get(emu.pid):
            time.sleep(0.01)
        return emu.pid

    yield make
    for emu, master in made:
        emu.kill()
        emu.wait()
        os.close(master)


@pytest.mark.parametrize("mode,private,password", [
    ("cooked", False, False), ("raw", False, False), ("password", True, True), ("none", True, False)])
def test_a_terminal_is_known_by_its_ptys(terminal, mode, private, password):
    pid = terminal(mode)
    r = probe("", pid, "kitty", "zsh")
    assert r["private"] is private and r["password"] is password, r
    if not private:
        assert r["known"] == "terminal"


def test_a_prompt_in_another_tab_of_the_same_terminal_counts(terminal):
    pid = terminal("raw")
    # Its own children: one tab at a prompt, one at a password prompt.
    master, slave = os.openpty()
    a = termios.tcgetattr(slave)
    a[3] = (a[3] & ~termios.ECHO) | termios.ICANON
    termios.tcsetattr(slave, termios.TCSANOW, a)
    tab = subprocess.Popen(["sleep", "30"], stdin=slave)
    os.close(slave)
    try:
        state = sc.tty_state(os.getpid())
        assert state[0] == "password", state
    finally:
        tab.kill()
        tab.wait()
        os.close(master)


def test_a_terminal_without_a_bus_still_answers(terminal, monkeypatch):
    monkeypatch.setattr(sc, "_load_atspi", lambda: None)
    assert sc.collect(terminal("password"), "foot", "", sensitivity_only=True)["password"] is True
    assert sc.collect(terminal("raw"), "foot", "", sensitivity_only=True)["known"] == "terminal"


# ── B2: nothing is read until the field is known ─────────────────────────────────


def _toggle_box(tmp_path, box, answer, delay=0.25):
    scripts = pp_copy(tmp_path)
    log = tmp_path / "home/events.log"
    (scripts / "voxtype_screen_ctx.py").write_text(
        f"import time, json\ntime.sleep({delay})\n"
        f"open({str(log)!r}, 'a').write('%d probe\\n' % time.time_ns())\n"
        f"print(json.dumps({answer!r}))\n")
    (tmp_path / "bin/wl-paste").write_text(
        f'#!/bin/sh\necho "$(date +%s%N) wl-paste $*" >> "{log}"\n'
        'case "$*" in *list-types*) echo text/plain ;; *primary*) printf "selected words" ;; *) printf "copied words" ;; esac\n')
    return scripts, log


def _settled(take_dir, want_file=None):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        v = (take_dir / "privacy").read_text() if (take_dir / "privacy").exists() else "pending"
        if v != "pending" and (want_file is None or (take_dir / want_file).exists()):
            return v
        time.sleep(0.02)
    raise AssertionError("the toggle's probe never answered")


def _published(path, until, timeout=5.0):
    """The terms file once `until(terms)` holds (it is written in the background)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            terms = json.loads(path.read_text())
            if until(terms):
                return terms
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    raise AssertionError(f"{path.name} never reached the expected terms")


TIERS_MARK = "\n# a able about above across act action actions add\n"


@pytest.mark.parametrize("tiers", [False, True])
def test_take_vocabulary_uses_the_field_and_screen_for_an_unclassified_app(tmp_path, box, tiers):
    rt = tmp_path / "rt/voxtype"
    terms_file = rt / "terminal-vocabulary.json"
    terms_file.parent.mkdir(parents=True, exist_ok=True)
    terms_file.write_text('["StaleOtherWindowTerm"]\n')
    if tiers:
        with open(box["SHUUSH_VOXTYPE_BIN"], "a") as fake:
            fake.write(TIERS_MARK)
    conf = tmp_path / "config/voxtype"
    (conf / "config.toml").write_text(f'[profiles.default.vocabulary]\nterms_file = "{terms_file}"\n')
    (conf / "postprocess.env").write_text("PP_SCREEN_CONTEXT=1\nPP_KEEP_ON_CLIPBOARD=0\n")
    (conf / "vocabulary.txt").write_text("OwnerSpelling\n")
    (conf / "corrections.tsv").write_text("pack it\tPacketKit\tuser\t1\n")
    (tmp_path / "home/window").write_text(json.dumps({"address": "0x5", "pid": 10, "class": "writing-app"}))
    scripts, _ = _toggle_box(tmp_path, box, {
        "password": False, "private": False, "known": "atspi", "draft": "Load PacketKitConfig.",
        "screen": "AsterVale @build_team switch-node settings.toml", "before_caret": "HiddenFieldData",
    }, delay=0.03)
    run(box, scripts / "voxtype-toggle.sh", "hold")
    # voxtype records with the default profile, whose terms file this is.
    assert (tmp_path / "home/commands").read_text().splitlines()[-1] == "record start --profile default"
    take = rt / "takes" / (rt / "current_capture").read_text()
    assert _settled(take, "context-vocabulary.json") == "known:atspi"
    context_file = take / "context-vocabulary.json"
    context = json.loads(context_file.read_text())
    assert {"PacketKitConfig", "AsterVale", "@build_team", "switch-node", "settings.toml"} <= set(context)
    assert "HiddenFieldData" not in context
    assert context_file.stat().st_mode & 0o777 == 0o600
    if tiers:
        terms = _published(terms_file, lambda t: any(isinstance(e, dict) and e["tier"] == "screen" for e in t))
        by_tier = {}
        for entry in terms:
            by_tier.setdefault(entry["tier"], []).append(entry["text"])
        assert set(by_tier["owner"]) == {"OwnerSpelling", "PacketKit"}
        assert {"PacketKitConfig", "AsterVale", "switch-node"} <= set(by_tier["screen"])
        assert "project" not in by_tier and "HiddenFieldData" not in str(terms)
        assert [e["tier"] for e in terms] == sorted((e["tier"] for e in terms), key=["owner", "project", "screen"].index)
    else:
        # A daemon without tiers would give screen names the full boost: none go.
        terms = _published(terms_file, lambda t: set(t) == {"OwnerSpelling", "PacketKit"})
    assert "StaleOtherWindowTerm" not in str(terms)
    assert terms_file.stat().st_mode & 0o777 == 0o600

    scripts.joinpath("voxtype_screen_ctx.py").write_text('print(\'{"password":true,"private":true}\')\n')
    run(box, scripts / "voxtype-toggle.sh", "hold")
    private = rt / "takes" / (rt / "current_capture").read_text()
    assert _settled(private) == "private"
    time.sleep(0.3)
    assert not (private / "context-vocabulary.json").exists()
    assert _published(terms_file, lambda t: t == []) == []


def test_terms_for_an_unknown_field_are_the_owners_only(tmp_path, box):
    """An app nobody can read (unknown privacy) still gets the owner's own words."""
    rt = tmp_path / "rt/voxtype"
    terms_file = rt / "terminal-vocabulary.json"
    with open(box["SHUUSH_VOXTYPE_BIN"], "a") as fake:
        fake.write(TIERS_MARK)
    conf = tmp_path / "config/voxtype"
    (conf / "config.toml").write_text(f'[profiles.default.vocabulary]\nterms_file = "{terms_file}"\n')
    (conf / "postprocess.env").write_text("PP_SCREEN_CONTEXT=1\n")
    (conf / "vocabulary.txt").write_text("OwnerSpelling\n")
    (tmp_path / "home/window").write_text(json.dumps({"address": "0x5", "pid": 10, "class": "writing-app"}))
    scripts, _ = _toggle_box(tmp_path, box, {"password": False, "private": True, "why": "no tree",
                                             "screen": "VisibleName"}, delay=0.03)
    run(box, scripts / "voxtype-toggle.sh", "hold")
    take = rt / "takes" / (rt / "current_capture").read_text()
    assert _settled(take).startswith("unknown:")
    assert _published(terms_file, lambda t: t) == [{"text": "OwnerSpelling", "tier": "owner"}]
    time.sleep(0.3)
    assert "VisibleName" not in terms_file.read_text()


def test_a_finished_take_never_writes_over_the_next_ones_terms(tmp_path, monkeypatch):
    sys.path.insert(0, str(LIBEXEC))
    import shuush_take_vocab as tv
    rt = tmp_path / "rt/voxtype"
    old, new = rt / "takes/1", rt / "takes/2"
    for d in (old, new):
        d.mkdir(parents=True)
        (d / "privacy").write_text("known:atspi")
    terms = rt / "terminal-vocabulary.json"
    (rt / "current_capture").write_text("2")
    assert not tv.Publisher(old, terms, True).publish(["Old"], [], ["OldScreen"])
    assert not terms.exists()
    assert tv.Publisher(new, terms, True).publish(["New"], [], [])
    assert json.loads(terms.read_text()) == [{"text": "New", "tier": "owner"}]
    (new / "pp_private").touch()
    assert tv.Publisher(new, terms, True).publish(["New"], [], [])
    assert json.loads(terms.read_text()) == []


def test_tiers_leave_room_for_the_takes_own_names():
    sys.path.insert(0, str(LIBEXEC))
    import shuush_take_vocab as tv
    owner = [f"OwnerTerm{i}" for i in range(80)]
    tiers = tv.tiered_terms(owner, ["shell-name", "ownerterm1"], ["ScreenName", "shell-name"])
    assert len(tiers) == tv.MAX_PROFILE_TERMS
    assert tiers[-2:] == [{"text": "shell-name", "tier": "project"}, {"text": "ScreenName", "tier": "screen"}]
    assert sum(e["tier"] == "owner" for e in tiers) == tv.MAX_PROFILE_TERMS - 2
    assert {"text": "OwnerTerm1", "tier": "owner"} in tiers


def test_take_vocabulary_bounds_and_deduplicates_context_terms(monkeypatch):
    import shuush_take_vocab as vocab

    monkeypatch.setattr(vocab.learn, "_common_words", lambda: {"profile", "rune"})
    names = " ".join(f"AsterVale{i}" for i in range(30))
    terms = vocab.context_terms("AsterVale0 Rune Profile build_cache @devlead Rémi build.py", names)
    assert len(terms) == 24
    assert terms.count("AsterVale0") == 1
    assert {"build_cache", "@devlead", "Rémi", "build.py"} <= set(terms)
    assert not {"Rune", "Profile"}.intersection(terms)
    assert vocab.merge_terms(["PipeWire"], ["pipe-wire"], ["Pipe Wire", "@devlead"]) == ["PipeWire", "@devlead"]


def test_context_vocabulary_spells_only_what_was_said(tmp_path, monkeypatch):
    import voxtype_pp_gate as gate

    context_file = tmp_path / "context-vocabulary.json"
    context_file.write_text(json.dumps(["HiveMind", "AsterVale", "@DevLead", "BuildCache.toml"]))
    heard = "A hive mind, astray, astervale, @devlead, buildcache.toml and `astervale`."
    prepared = gate.prepare_payload({"raw": heard, "app_ctx": True, "screen_ctx": True,
                                     "styles": False, "context_vocab_path": str(context_file)})
    monkeypatch.setenv("PP_NAMES", prepared["names"])
    monkeypatch.delenv("PP_STYLE", raising=False)
    want = "A hive mind, astray, AsterVale, @DevLead, BuildCache.toml and `astervale`."
    # "hive mind" is two ordinary words: a hint for the model, not a rewrite.
    assert prepared["hard"].startswith("A hive mind, astray, AsterVale,")
    assert '"hive mind" -> HiveMind' in prepared["hints"]
    assert gate.last_touch(heard, heard) == want


@pytest.mark.parametrize("verb", ["hold", "command"])
def test_known_field_captures_only_after_the_probe(tmp_path, box, verb):
    scripts, log = _toggle_box(tmp_path, box, {"password": False, "private": False, "known": "atspi"})
    run(box, scripts / "voxtype-toggle.sh", verb)
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / (rt / "current_capture").read_text()
    assert _settled(take, "take_clip_start") == "known:atspi"
    events = [l.split(" ", 1) for l in log.read_text().splitlines()]
    probed = next(int(t) for t, what in events if what == "probe")
    pastes = [int(t) for t, what in events if what.startswith("wl-paste")]
    assert pastes and min(pastes) > probed, "the selection or clipboard was read before the field was known"
    assert (take / "take_selection").read_text() == "selected words"
    if verb == "command":
        assert (take / "command_selection").read_text() == "selected words"


@pytest.mark.parametrize("answer,verdict", [
    ({"password": False, "private": True, "known": "", "why": "unknown: no focused field"}, "unknown:unknown: no focused field"),
    ({"password": True, "private": True, "known": "", "why": "password field"}, "private"),
    ("not json", "unknown:no answer"),
])
def test_an_unknown_or_private_field_reads_nothing(tmp_path, box, answer, verdict):
    scripts, log = _toggle_box(tmp_path, box, answer)
    run(box, scripts / "voxtype-toggle.sh", "command")
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / (rt / "current_capture").read_text()
    assert _settled(take) == verdict
    time.sleep(0.2)
    assert "wl-paste" not in log.read_text()
    for name in ("take_selection", "take_clip", "take_clip_start", "command_selection"):
        assert not (take / name).exists(), name
    assert (take / "pp_private").exists() == (verdict == "private")


def test_the_take_is_pending_before_anything_starts(tmp_path, box):
    scripts, _ = _toggle_box(tmp_path, box, {"password": False, "private": False, "known": "atspi"}, delay=1.0)
    run(box, scripts / "voxtype-toggle.sh", "hold")
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / (rt / "current_capture").read_text()
    assert (take / "privacy").read_text() == "pending"


# ── B1/B2: the cleanup ───────────────────────────────────────────────────────────


def _take(tmp_path, privacy, ctx):
    rt = tmp_path / "rt/voxtype"
    take = "1700000000000000001"
    d = rt / "takes" / take
    d.mkdir(parents=True)
    (d / "target_window").write_text((tmp_path / "home/window").read_text())
    (d / "target_profile").write_text("default")
    (rt / "current_capture").write_text(take)
    if privacy is not None:
        (d / "privacy").write_text(privacy)
    if ctx is not None:
        (d / "take_screen_ctx.json").write_text(json.dumps(ctx))
    return rt, d, take


def _cleanup(tmp_path, box, cloud, privacy, ctx, scripts=None, field=False):
    url, calls = cloud
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f"PP_SCREEN_CONTEXT=0\nPP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\nPP_KEEP_ON_CLIPBOARD=0\n")
    rt, d, take = _take(tmp_path, privacy, ctx)
    if field:
        (rt / "field_text.json").write_text('{"before":"Hello","after":""}')
    r = run(dict(box, VOXTYPE_TAKE_ID=take), (scripts or LIBEXEC) / "voxtype-postprocess.sh",
            text="Please test the cleanup provider now.")
    return r, calls, d


KNOWN = {"password": False, "private": False, "known": "atspi"}
UNKNOWN = {"password": False, "private": True, "known": "", "why": "unknown: no focused field"}


def test_a_known_field_is_cleaned(tmp_path, box, cloud):
    r, calls, d = _cleanup(tmp_path, box, cloud, "known:atspi", KNOWN)
    assert len(calls) == 1 and not (d / "pp_private").exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_last_literal_screen_flag_wins(tmp_path, box, cloud, enabled):
    url, calls = cloud
    config = tmp_path / "config/voxtype/postprocess.env"
    config.write_text(
        f"PP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\nPP_KEEP_ON_CLIPBOARD=0\n"
        f"PP_SCREEN_CONTEXT={int(not enabled)}\nPP_SCREEN_CONTEXT={int(enabled)} # final setting"
    )
    _, _, take = _take(tmp_path, "known:atspi", dict(KNOWN, screen="Synthetic fixture reference"))
    run(dict(box, VOXTYPE_TAKE_ID=take), LIBEXEC / "voxtype-postprocess.sh",
        text="Please test the cleanup provider now.")
    assert len(calls) == 1
    prompt = json.loads(calls[0])["messages"][-1]["content"]
    assert ("Synthetic fixture reference" in prompt) == enabled


@pytest.mark.parametrize("privacy,ctx", [
    ("unknown:no focused field", UNKNOWN),
    ("unknown:no answer", None),               # the probe never answered at the start; nor now (no bus here)
    ("pending", KNOWN),                        # the start's probe never finished
    (None, {"password": False}),               # an answer in the old shape says nothing about the field
])
def test_an_unknown_field_never_reaches_the_cloud_or_history(tmp_path, box, cloud, privacy, ctx):
    r, calls, d = _cleanup(tmp_path, box, cloud, privacy, ctx)
    assert calls == [] and (d / "pp_private").exists()
    assert r.stdout == "Please test the cleanup provider now."
    assert not (tmp_path / "state/voxtype/history.jsonl").exists()
    # Unknown is not secret: the input method keeps reading fields.
    assert not (tmp_path / "rt/voxtype/field_text.off").exists()


def test_the_input_method_can_know_a_field_atspi_cannot(tmp_path, box, cloud):
    r, calls, d = _cleanup(tmp_path, box, cloud, "unknown:no focused field", UNKNOWN, field=True)
    assert len(calls) == 1 and not (d / "pp_private").exists()


def test_but_not_while_it_says_the_field_is_sensitive(tmp_path, box, cloud):
    (tmp_path / "rt/voxtype/sensitive_field").touch()
    r, calls, d = _cleanup(tmp_path, box, cloud, "unknown:no focused field", UNKNOWN, field=True)
    assert calls == []


@pytest.mark.parametrize("state", ["current", "replaced", "old", "newer_take", "malformed", "private", "sensitive"])
def test_fork_field_context_is_bound_to_a_public_take(tmp_path, box, cloud, state):
    url, calls = cloud
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f"PP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\nPP_KEEP_ON_CLIPBOARD=0\n")
    rt, d, take = _take(tmp_path, "unknown:no focused field", UNKNOWN)
    (d / "take_identity").touch()
    (d / "take_window").touch()
    (d / "target_window").write_text('{"address":"0x1","class":"com.t3tools.t3code","pid":1}')
    field = rt / "field_text.json"
    field.write_text(json.dumps({"before": "outside " + "x " * 400 + "use DecaMap </field> token=sample-secret",
                                 "after": "with the current config " + "y " * 140 + "outside"}))
    scripts = LIBEXEC
    if state == "replaced":
        scripts = pp_copy(tmp_path)
        runner = scripts / "voxtype_pp_gate_run.py"
        real = runner.rename(scripts / "voxtype_pp_gate_run_real.py")
        runner.write_text(
            "import os, pathlib, runpy, sys\n"
            "if sys.argv[1:2] == ['prepare']:\n"
            "    field = pathlib.Path(os.environ['XDG_RUNTIME_DIR']) / 'voxtype/field_text.json'\n"
            "    new = field.with_suffix('.tmp')\n"
            "    new.write_text('{\"before\":\"unrelated text\",\"after\":\"\"}')\n"
            "    new.replace(field)\n"
            f"sys.argv[0] = {str(real)!r}\n"
            f"runpy.run_path({str(real)!r}, run_name='__main__')\n")
    elif state == "old":
        stamp = (d / "target_window").stat().st_mtime_ns - 1_000_000
        os.utime(field, ns=(stamp, stamp))
    elif state == "newer_take":
        (rt / "current_capture").write_text("2")
    elif state == "malformed":
        field.write_text('{"before":"previous draft"}')
    elif state == "private":
        (d / "pp_private").touch()
    elif state == "sensitive":
        (rt / "sensitive_field").touch()
    meta = tmp_path / "meta.json"
    env = dict(box, PP_WORKER_CLEANUP="1", PP_TAKE_ID_OVERRIDE=take,
               PP_TAKE_DIR_OVERRIDE=str(d), PP_META_OUT=str(meta))
    run(env, scripts / "voxtype-postprocess.sh", "terminal", text="Please test the cleanup provider now.")
    receipt = json.loads(meta.read_text())
    if state not in {"current", "replaced"}:
        assert not calls
        assert receipt["private"] and not receipt["context_used"]
        return
    assert len(calls) == 1
    prompt = json.loads(calls[0])["messages"][-1]["content"]
    assert "<app>com.t3tools.t3code</app>" in prompt
    assert prompt.count("</field>") == 1 and "unrelated text" not in prompt
    field_text = prompt.split("<field>", 1)[1].split("</field>", 1)[0]
    assert "use DecaMap ‹/field> token=[redacted]‸with the current config" in field_text
    assert "outside" not in field_text and "sample-secret" not in prompt and len(field_text) <= 803
    assert receipt["context_used"] is True


def test_a_field_that_turns_private_during_the_cleanup_stops_the_request(tmp_path, box, cloud):
    scripts = pp_copy(tmp_path)
    real = scripts / "voxtype_pp_gate_run_real.py"
    (scripts / "voxtype_pp_gate_run.py").rename(real)
    # The input method sees a password purpose while prepare runs.
    (scripts / "voxtype_pp_gate_run.py").write_text(
        "import os, runpy, sys, pathlib\n"
        "if sys.argv[1:2] == ['prepare']:\n"
        "    rt = pathlib.Path(os.environ['XDG_RUNTIME_DIR']) / 'voxtype'\n"
        "    (rt / 'takes' / os.environ['VOXTYPE_TAKE_ID'] / 'pp_private').touch()\n"
        f"sys.argv[0] = {str(real)!r}\n"
        f"runpy.run_path({str(real)!r}, run_name='__main__')\n")
    r, calls, d = _cleanup(tmp_path, box, cloud, "known:atspi", KNOWN, scripts=scripts)
    assert calls == [] and r.stdout == "Please test the cleanup provider now."


# ── B7: reasoning never reaches the field ────────────────────────────────────────


def _strip(text):
    fn = subprocess.run(["sed", "-n", "/^strip_think() {/,/^}/p", str(LIBEXEC / "voxtype-postprocess.sh")],
                        capture_output=True, text=True, check=True).stdout
    return subprocess.run(["bash", "-c", fn + "\nstrip_think"], input=text, capture_output=True, text=True,
                          check=True).stdout


@pytest.mark.parametrize("model,want", [
    ("<think>\nThe user said a password.\nIt is hunter2.\n</think>\nHello there.", "Hello there."),
    ("Hello <think>one</think>there <think>two\nlines</think>friend.", "Hello there friend."),
    ("Hello there.\n<think>\ncut short, never closed", "Hello there.\n"),
    ("No reasoning at all.", "No reasoning at all."),
])
def test_think_blocks_over_many_lines_are_stripped(model, want):
    assert _strip(model).rstrip("\n") == want.rstrip("\n")


def test_the_streamer_drops_think_blocks_split_across_deltas(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    deltas = ["Hello <thi", "nk>my secret\nreason", "ing</th", "ink> there, friend. <think>more\nthought",
              "</think>It is done."]

    class SSE(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i, d in enumerate(deltas + [""]):
                fin = "stop" if i == len(deltas) else None
                chunk = {"choices": [{"delta": {"content": d}, "finish_reason": fin}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), SSE)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        (tmp_path / "body").write_text(json.dumps({"model": "m", "messages": []}))
        (tmp_path / "raw").write_text("hello there friend it is done")
        r = subprocess.run([sys.executable, "-I", str(LIBEXEC / "voxtype_pp_stream.py"),
                            f"http://127.0.0.1:{srv.server_port}/v1/chat/completions",
                            str(tmp_path / "body"), str(tmp_path / "raw"), str(tmp_path / "final")],
                           capture_output=True, text=True, timeout=20)
    finally:
        srv.shutdown()
    shown = r.stdout + (tmp_path / "final").read_text()
    assert r.returncode in (0, 11), r.stderr
    for word in ("secret", "reasoning", "more", "thought", "think"):
        assert word not in shown, (word, shown)
    assert "Hello" in r.stdout and "done" in r.stdout


# ── the field's box, for the pill to sit above it ───────────────────────────────


def test_the_focused_fields_box_is_written_the_moment_it_is_found(tmp_path):
    out = tmp_path / "field_box.json"
    r = sc.collect(120, "firefox", "", sensitivity_only=True, atspi=FakeAtspi("firefox-chat-box"), box_out=(str(out), "0xabc"))
    assert r["private"] is False
    assert json.loads(out.read_text()) == {"address": "0xabc", "x": 250, "y": 760, "w": 900, "h": 64, "frame": {"w": 1400, "h": 900}}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("fixture,pid,cls", [
    ("chromium-password-entry", 200, "chromium"),     # a password field: no box
    ("firefox-button-focused", 100, "firefox"),       # not a text field
    ("t3code-no-tree", 2926511, "com.t3tools.T3Code"),  # no tree to ask
    ("firefox-textarea", 100, "firefox"),             # a field with no extents recorded
])
def test_no_box_where_there_is_no_text_field_or_no_extents(fixture, pid, cls, tmp_path):
    out = tmp_path / "field_box.json"
    sc.collect(pid, cls, "", sensitivity_only=True, atspi=FakeAtspi(fixture), box_out=(str(out), "0xabc"))
    assert not out.exists()


def test_the_box_is_only_numbers():
    box = sc.field_box(_Node({"role": "entry", "name": "secret words", "extents": [1, 2, 3, 4]}), [], FakeAtspi())
    assert box == {"x": 1, "y": 2, "w": 3, "h": 4}


def test_the_toggle_clears_the_last_box_and_asks_for_this_one():
    t = (ROOT / "libexec/voxtype-toggle.sh").read_text()
    assert 'rm -f "$rt/field_box.json"' in t
    assert 'args+=(--field-box "$rt/field_box.json" --address "$w_addr")' in t
    assert t.index('rm -f "$rt/field_box.json"') < t.index('ctx=$(timeout 0.45 python3 -I "$SCRIPT_DIR/voxtype_screen_ctx.py"')


@pytest.mark.parametrize("app,role", [
    ("com.t3tools.T3Code", "section"), ("firefox", "entry"), ("chromium", "paragraph"),
])
def test_context_ranks_siblings_of_the_focused_composer(app, role):
    def visible(role, **values):
        return {"role": role, "states": ["showing"], **values}

    composer = {"role": role, "states": ["focused", "editable", "showing"], "text": "Current draft"}
    main = visible("landmark", attrs={"xml-roles": "main"}, children=[
        visible("landmark", attrs={"xml-roles": "navigation"},
                children=[visible("paragraph", text="Navigation decoy")]),
        visible("log", children=[visible("article", children=[visible("paragraph", text="Recent TidalForge reply")])]),
        visible("section", children=[composer]),
        visible("tool bar", children=[visible("paragraph", text="Toolbar decoy")]),
        visible("document web", children=[visible("paragraph", text="Other document decoy")]),
        {"role": "paragraph", "text": "Hidden decoy", "states": ["visible"]},
    ])
    doc = visible("document web", children=[main])
    atspi = FakeAtspi()
    atspi.desktop = _Node({"role": "desktop frame", "children": [
        {"role": "application", "name": app, "pid": 10,
         "children": [visible("frame", name="Fixture", children=[doc])]},
    ]})
    got = sc.collect(10, app, "Fixture", atspi=atspi)
    assert got["draft"] == got["before_caret"] == "Current draft"
    assert got["screen"] == "Recent TidalForge reply"


@pytest.mark.parametrize("toolkit", ["gtk", "qt"])
def test_native_entry_keeps_its_draft_without_other_controls(toolkit):
    atspi = FakeAtspi()
    atspi.desktop = _Node({"role": "desktop frame", "children": [
        {"role": "application", "name": toolkit, "pid": 10, "children": [
            {"role": "frame", "name": "Fixture", "children": [
                {"role": "entry", "states": ["focused", "editable", "showing"], "text": "Native draft"},
                {"role": "label", "states": ["showing"], "text": "Neighbor control"},
            ]},
        ]},
    ]})
    got = sc.collect(10, toolkit, "Fixture", atspi=atspi)
    assert got["draft"] == got["before_caret"] == "Native draft"
    assert got["screen"] == ""


def test_kitty_context_uses_record_start_pane_after_focus_moves(tmp_path, box, monkeypatch):
    import socket

    scripts = pp_copy(tmp_path)
    rt = tmp_path / "rt"
    monkeypatch.chdir(rt)
    target = tmp_path / "target"
    decoy = tmp_path / "decoy"
    target.mkdir()
    decoy.mkdir()
    (target / "focused-kit.txt").touch()
    (decoy / "other-split.txt").touch()
    hist = tmp_path / "fixture-history"
    hist.write_text("testcommand\n")
    other_history = tmp_path / "fixture-other-history"
    other_history.write_text("othercommand\n")

    sockets = [os.openpty(), os.openpty()]
    children = [
        subprocess.Popen(["bash", "-c", "read -r -t 15 line"], stdin=slave, cwd=cwd,
                         env=dict(box, HISTFILE=str(history)))
        for (_, slave), cwd, history in zip(sockets, (target, decoy), (hist, other_history))
    ]
    try:
        pane_query = tmp_path / "home/pane-query"
        (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 4444, "class": "kitty"}))
        (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SCREEN_CONTEXT=1\n")
        shared = rt / "voxtype/terminal-vocabulary.json"
        (tmp_path / "config/voxtype/config.toml").write_text(
            f'[profiles.terminal.vocabulary]\nterms_file = "{shared}"\n')
        fake = tmp_path / "bin/kitten"
        fake.write_text(
            '#!/bin/bash\n'
            'case " $* " in\n'
            f'  *" ls --match state:focused "*) printf "ls\\n" >> "{pane_query}"; '
            f'''printf '%s' '[{{"tabs":[{{"windows":[{{"id":17,"pid":{children[0].pid}}}]}}]}}]' ;;\n'''
            f'  *" get-text --match id:17 "*) printf "id:17\\n" >> "{pane_query}"; printf "Focused fixture history" ;;\n'
            '  *) printf "Other split history" ;;\nesac\n')
        fake.chmod(0o755)
        with socket.socket(socket.AF_UNIX) as kitty:
            kitty.bind("mykitty-4444")
            run(box, scripts / "voxtype-toggle.sh", "hold")
            runtime = rt / "voxtype"
            take = runtime / "takes" / (runtime / "current_capture").read_text()
            assert _settled(take, "take_screen_ctx.json") == "known:terminal"
            assert (take / "kitty_pane").read_text() == "17"
            assert pane_query.read_text().splitlines() == ["ls", "id:17"]
            _settled(take, "terminal-vocabulary.json")
            terms = json.loads((take / "terminal-vocabulary.json").read_text())
            assert {"focused-kit", "testcommand"} <= set(terms)
            assert {"other-split", "othercommand"}.isdisjoint(terms)
            # The recognizer's file gets the same names (plain strings: the
            # fake daemon has no tiers).
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "focused-kit" not in shared.read_text():
                time.sleep(0.02)
            published = json.loads(shared.read_text())
            assert {"focused-kit", "testcommand"} <= set(published)
            assert {"other-split", "othercommand"}.isdisjoint(published)
            screen = json.loads((take / "take_screen_ctx.json").read_text())["screen"]
            assert "Focused fixture history" in screen and "Other split history" not in screen
    finally:
        for child in children:
            child.kill()
            child.wait()
        for pair in sockets:
            for fd in pair:
                os.close(fd)


# ── Multiplexers and editors without a tree (privacy holes, 2026-12-03) ─────────


def _pty(mode):
    master, slave = os.openpty()
    a = termios.tcgetattr(slave)
    if mode == "password":
        a[3] = (a[3] & ~termios.ECHO) | termios.ICANON
    elif mode == "raw":
        a[3] = a[3] & ~(termios.ECHO | termios.ICANON)
    else:
        a[3] = a[3] | termios.ECHO | termios.ICANON
    termios.tcsetattr(slave, termios.TCSANOW, a)
    return master, slave, os.ttyname(slave)


def _fake_proc(root, procs):
    """procs: pid -> (ppid, comm, tty path or "", cmdline list)."""
    for pid, (ppid, comm, tty, cmd) in procs.items():
        d = root / str(pid)
        (d / "fd").mkdir(parents=True)
        number = os.stat(tty).st_rdev if tty else 0
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} {pid} {pid} {number} -1 0 0 0\n")
        (d / "cmdline").write_bytes(b"\0".join(c.encode() for c in cmd) + b"\0")
        if tty:
            os.symlink(tty, d / "fd/0")
    return str(root)


@pytest.mark.parametrize("mux", ["tmux", "zellij"])
@pytest.mark.parametrize("pane,want", [("password", "password"), ("cooked", "text")])
def test_a_password_prompt_in_a_multiplexer_pane_is_private(tmp_path, mux, pane, want):
    ptys = [_pty("raw"), _pty(pane)]
    try:
        client_tty, pane_tty = ptys[0][2], ptys[1][2]
        client = ("tmux: client", ["tmux", "attach"]) if mux == "tmux" else ("zellij", ["zellij", "attach"])
        server = ("tmux: server", ["tmux"]) if mux == "tmux" else ("zellij", ["zellij", "--server", "/run/z"])
        proc = _fake_proc(tmp_path / "proc", {
            100: (1, "kitty", "", ["kitty"]),
            101: (100, client[0], client_tty, client[1]),
            200: (1, server[0], "", server[1]),
            201: (200, "zsh", pane_tty, ["zsh"]),
        })
        assert sc.tty_state(100, proc)[0] == want
        # The pane the take was pressed in (kitty's captured pty) runs the client.
        assert sc.tty_state(100, proc, captured_tty=client_tty)[0] == want
    finally:
        for master, slave, _ in ptys:
            os.close(master)
            os.close(slave)


def test_a_multiplexer_whose_panes_cannot_be_read_is_unknown(tmp_path):
    master, slave, tty = _pty("raw")
    try:
        proc = _fake_proc(tmp_path / "proc", {
            100: (1, "foot", "", ["foot"]),
            101: (100, "tmux: client", tty, ["tmux"]),
        })
        state = sc.tty_state(100, proc)
        assert state[0] == "unknown" and "multiplexer" in state[1]
        assert sc._decide("", False, "foot", state, True)[0] is True
    finally:
        os.close(master)
        os.close(slave)


def test_no_multiplexer_leaves_the_terminal_as_it_was(tmp_path):
    ptys = [_pty("raw"), _pty("password")]
    try:
        proc = _fake_proc(tmp_path / "proc", {
            100: (1, "kitty", "", ["kitty"]),
            101: (100, "zsh", ptys[0][2], ["zsh"]),
            200: (1, "tmux: server", "", ["tmux"]),   # someone else's sessions
            201: (200, "sudo", ptys[1][2], ["sudo"]),
        })
        assert sc.tty_state(100, proc)[0] == "text"
    finally:
        for master, slave, _ in ptys:
            os.close(master)
            os.close(slave)


@pytest.mark.parametrize("title,private", [
    ("Sign in to GitHub - Visual Studio Code", True),
    ("Enter API key", True),
    ("Unlock vault — Obsidian", True),
    ("sudo password for kitsune", True),
    ("Enter your PIN", True),
    ("main.py - shussh - Visual Studio Code", False),
    ("Pinned notes - Obsidian", False),
    ("", False),
])
def test_an_editor_without_a_tree_is_private_when_its_title_asks_for_a_secret(title, private):
    got = sc._decide("", False, "code", None, True, title)
    assert got[0] is private and got[3] is False
    if not private:
        assert got[1] == "app"
