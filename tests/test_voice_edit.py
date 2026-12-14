"""Edit the selection by voice from the Do key: the grammar, the refusals (no selection,
a terminal, a private field, focus moved), and the edit itself through the same command
mode as the Super+Ctrl+E take, against a fake local model. Nothing reads the real
selection or types: the desk and the typing are fakes."""
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests" / "commands"))
import desk as fake  # noqa: E402
import shuush_do as do  # noqa: E402
import shuush_do_edit as ed  # noqa: E402

ASKED = ["make this more formal", "shorter", "fix the grammar", "translate this to Hindi", "turn this into bullets"]
ALSO = ["make it a bit more casual", "make it shorter", "please fix the spelling in this", "translate to English",
        "rephrase this so it sounds friendlier", "summarize this", "proofread this", "make this a numbered list",
        "convert this into a table", "tone it down", "say it more politely", "more concise", "clean this up",
        "fix the typos", "turn it into a list", "put this in Spanish"]
NOT_EDITS = ["make it bigger", "make it full screen", "turn it down", "turn up the volume", "close this window",
             "go to firefox", "clean up", "make the window shorter", "fix the build", "translate", "more volume",
             "make this smaller", "workspace two", "next agent", "allow", "scroll down", "select all", "copy",
             "make a new file", "turn off the mic", "put it in the scratchpad"]


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(do, "before_caret", lambda w: None)


class Desk(fake.Desk):
    def __init__(self, selection="", **kw):
        super().__init__(**kw)
        self.sel = selection
        self.reads = 0

    def selection(self):
        self.reads += 1
        return self.sel


@pytest.fixture
def edits(monkeypatch):
    calls = {"edit": [], "typed": []}

    def run_edit(instruction, selection, d, take):
        calls["edit"].append((instruction, selection))
        return calls.get("answer", "Dear team, the report is ready.")

    def type_over(text, rt):
        calls["typed"].append(text)
        return True

    monkeypatch.setattr(ed, "run_edit", run_edit)
    monkeypatch.setattr(ed, "type_over", type_over)
    return calls


def say(text, desk, rt, private=False, win=None):
    return do.route(text, win or desk.active(), rt, desk, take="17", private=private)


@pytest.mark.parametrize("text", ASKED + ALSO)
def test_every_edit_phrase_is_an_edit(text):
    p = ed.parse(text)
    assert p and p["verb"] == "edit", text


@pytest.mark.parametrize("text", NOT_EDITS)
def test_window_media_and_other_commands_are_not_edits(text):
    assert ed.parse(text) is None, text


def test_the_instruction_is_what_was_said_as_a_request():
    assert ed.parse("translate this to hindi")["instruction"] == "Translate this to Hindi"
    assert ed.parse("shorter")["instruction"] == "Make this shorter"
    assert ed.parse("more formal")["instruction"] == "Make this more formal"


@pytest.mark.parametrize("text", ASKED)
def test_with_a_selection_the_edit_runs_and_is_typed_over_it(tmp_path, edits, text):
    desk = Desk(selection="hey guys report done")
    r = say(text, desk, tmp_path)
    assert r["result"] == "did" and r["verb"] == "edit"
    assert edits["edit"] == [(ed.parse(text)["instruction"], "hey guys report done")]
    assert edits["typed"] == ["Dear team, the report is ready."]
    assert json.loads((tmp_path / "do.json").read_text())["say"] in ("Edited", "Translated")


@pytest.mark.parametrize("text", [t for t in ASKED if t != "shorter"])
def test_without_a_selection_nothing_is_done_and_it_says_so(tmp_path, edits, text):
    r = say(text, Desk(selection="  \n"), tmp_path)
    assert r["result"] == "not" and r["say"] == "Select something first"
    assert edits["edit"] == [] and edits["typed"] == []


def test_shorter_without_a_selection_is_still_the_window(tmp_path, edits):
    desk = Desk(selection="")
    say("shorter", desk, tmp_path)
    assert edits["edit"] == []
    assert any("Shorter" in a for a in desk.kuwai.done)


def test_never_in_a_terminal(tmp_path, edits):
    desk = Desk(selection="ls -la", focus="0xc3")
    r = say("make this more formal", desk, tmp_path)
    assert r["result"] == "not" and r["say"] == "Not in a terminal"
    assert edits["edit"] == [] and desk.reads == 0


def test_never_over_a_private_field_and_the_selection_is_not_read(tmp_path, edits):
    desk = Desk(selection="hunter2 is my password")
    r = say("fix the grammar", desk, tmp_path, private=True)
    assert r["result"] == "not" and desk.reads == 0 and edits["edit"] == []


def test_not_typed_when_focus_moved_while_editing(tmp_path, edits, monkeypatch):
    desk = Desk(selection="hey guys report done")
    monkeypatch.setattr(desk, "focused", lambda: "0xb2")
    r = say("make this more formal", desk, tmp_path)
    assert r["result"] == "not" and "focus moved" in r["say"]
    assert edits["typed"] == []


def test_no_answer_leaves_the_text_alone(tmp_path, edits):
    edits["answer"] = "  "
    r = say("make this more formal", Desk(selection="hey guys report done"), tmp_path)
    assert r["result"] == "failed" and edits["typed"] == []


def test_the_list_and_the_vocabulary_name_the_edits():
    areas = {g["area"]: g for g in do.command_groups()}
    assert "Edit the selection" in areas
    assert "translate this to Hindi" in do.command_terms()


# ── The edit itself: the command mode the Super+Ctrl+E take uses ─────────────────


class Model(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Model.seen.append(body)
        out = json.dumps({"message": {"content": "Dear team,\n\nThe report is ready."}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_the_edit_goes_through_the_command_mode_with_the_selection(tmp_path, monkeypatch):
    srv = http.server.HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    shim = tmp_path / "shim"
    shim.mkdir()
    for c in ("wl-paste", "wl-copy", "hyprctl", "notify-send", "kitten"):
        (shim / c).write_text("#!/bin/sh\nexit 1\n")
        (shim / c).chmod(0o755)
    conf = tmp_path / "config" / "voxtype"
    conf.mkdir(parents=True)
    (conf / "postprocess.env").write_text(
        f'PP_ORDER="local"\nPP_LOCAL_URL="http://127.0.0.1:{srv.server_port}"\nPP_SCREEN_CONTEXT=1\nPP_APP_CONTEXT=1\n'
        'PP_LOCAL_COMMAND_MODEL="edit-model:test"\n')
    monkeypatch.setenv("PATH", f"{shim}:/usr/bin:/bin")
    monkeypatch.setenv("SHUUSH_VOXTYPE_BIN", str(ROOT / "tests/fixtures/fake-voxtype"))
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "1700000000000000000"
    d.mkdir(parents=True)
    (d / "command").write_text("1")
    (d / "target_window").write_text(json.dumps({"address": "0xa1", "class": "zen", "title": "Inbox - Gmail", "pid": 0}))
    (d / "take_screen_ctx.json").write_text(json.dumps({"password": False, "private": False, "known": "atspi"}))
    try:
        out = ed.run_edit("Make this more formal", "hey guys report done", d, d.name)
    finally:
        srv.shutdown()
    assert out.strip() == "Dear team,\n\nThe report is ready."
    asked = Model.seen[-1]["messages"][-1]["content"]
    assert "<instruction>Make this more formal</instruction>" in asked
    assert "<selection>hey guys report done</selection>" in asked
    assert not (d / "command_selection").exists()
