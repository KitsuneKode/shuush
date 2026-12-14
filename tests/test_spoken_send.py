"""A spoken "send" at the end of a dictation: typed without it, then Enter, by the Do key's rules.
Fakes only: a loopback model, a fake window, a stand-in for shuush_do; no key reaches anything."""
import json
import os
import shutil
import tempfile
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from test_dictation_pass import LIBEXEC
from test_privacy_delivery import box, pp_copy, run  # noqa: F401
from test_voice_do import Fake, idle_world

sys.path.insert(0, str(LIBEXEC))
import shuush_do as do  # noqa: E402
import shuush_spoken_send as spoken  # noqa: E402


SHORT = Path(tempfile.mkdtemp(prefix="sh-", dir="/tmp"))


@pytest.fixture(scope="module", autouse=True)
def _short_root():
    yield
    shutil.rmtree(SHORT, ignore_errors=True)


@pytest.fixture
def tmp_path():
    """A short folder: a unix socket path must stay under 108 bytes, and
    pytest's own tmp_path under a long TMPDIR goes past it."""
    d = Path(tempfile.mkdtemp(dir=SHORT))
    yield d
    shutil.rmtree(d, ignore_errors=True)

SENDS = [
    ("Hey, I'm not thinking about this right. Send.", "Hey, I'm not thinking about this right."),
    ("Ship the fix today! Send it.", "Ship the fix today!"),
    ("Can you check the logs? send that", "Can you check the logs?"),
    ("Line one.\nPress enter.", "Line one."),
    ("Done… Hit enter.", "Done…"),
    ('He said "stop." Send.', 'He said "stop."'),
]
WORDS = [
    "Please send.",                     # part of the sentence
    "I will send it.",
    "Did you send?",                    # a question
    "Send?",
    "Click send.",
    "Send the report.",
    "Send. Then wait.",                 # not the end
    'The button says "send."',          # quoted
    "Send.",                            # nothing before it: a tap of the Do key sends
    "Thanks, send.",                    # no sentence break
    "Then send it to Bob.",
    "We should send it.",
    "Press enter to continue.",
    "the send button",
]


@pytest.mark.parametrize("said,typed", SENDS)
def test_the_last_sentence_alone_is_the_trigger(said, typed):
    assert spoken.split(said) == (typed, True)


@pytest.mark.parametrize("said", WORDS)
def test_send_inside_the_sentence_is_words(said):
    assert spoken.split(said) == (said, False)


def take(tmp_path, cls="com.t3tools.T3Code", privacy="known:atspi", pane=""):
    d = tmp_path / "takes" / "1"
    d.mkdir(parents=True)
    (d / "target_window").write_text(json.dumps({"class": cls, "address": "0xa", "pid": 7}))
    if privacy:
        (d / "privacy").write_text(privacy)
    if pane:
        (d / "kitty_pane").write_text(pane)
    return d


def test_decide_sends_in_an_app_field_known_not_to_be_private(tmp_path, monkeypatch):
    monkeypatch.setenv("PP_SPOKEN_SEND", "1")
    assert spoken.decide("Looks good. Send.", take(tmp_path)) == ("send", "Looks good.")


@pytest.mark.parametrize("privacy", ["", "pending", "unknown:no tree", "private"])
def test_decide_never_in_a_field_that_may_be_private(tmp_path, monkeypatch, privacy):
    monkeypatch.setenv("PP_SPOKEN_SEND", "1")
    assert spoken.decide("hunter2. Send.", take(tmp_path, privacy=privacy)) == ("keep", "hunter2. Send.")


def test_decide_never_after_the_take_was_marked_private(tmp_path, monkeypatch):
    monkeypatch.setenv("PP_SPOKEN_SEND", "1")
    d = take(tmp_path)
    (d / "pp_private").touch()
    assert spoken.decide("Looks good. Send.", d)[0] == "keep"


def test_the_setting_off_types_the_word(tmp_path, monkeypatch):
    monkeypatch.setenv("PP_SPOKEN_SEND", "0")
    assert spoken.decide("Looks good. Send.", take(tmp_path)) == ("keep", "Looks good. Send.")


@pytest.mark.parametrize("front,verdict", [("claude", "send"), ("kiro-cli", "send"), ("", "keep"), (None, "keep")])
def test_in_a_terminal_only_into_an_agents_prompt(tmp_path, monkeypatch, front, verdict):
    monkeypatch.setenv("PP_SPOKEN_SEND", "1")
    asked = []
    monkeypatch.setattr(do, "agent_in", lambda w, pane=None: asked.append(pane) or front)
    assert spoken.decide("Run the tests. Send.", take(tmp_path, cls="kitty", pane="3"))[0] == verdict
    assert asked == ["3"]


def test_agent_in_reads_the_takes_own_pane_before_the_title(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    sock = tmp_path / "mykitty-7"
    import socket
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(sock))
    monkeypatch.setattr(do.shutil, "which", lambda name: "/usr/bin/" + name)
    ls = [{"tabs": [{"windows": [
        {"id": 3, "is_focused": False, "foreground_processes": [{"cmdline": ["/bin/zsh"]}]},
        {"id": 4, "is_focused": True, "foreground_processes": [{"cmdline": ["node", "/usr/bin/claude"]}]},
    ]}]}]
    monkeypatch.setattr(do, "_json", lambda cmd: ls)
    win = {"class": "kitty", "pid": 7, "title": "~/Projects/claude-notes"}
    try:
        assert do.agent_in(win, "3") == ""          # a shell at its prompt, whatever the title says
        assert do.agent_in(win, "4") == "claude"
        assert do.agent_in(win) == "claude"         # without a pane: the title, as before
    finally:
        s.close()


def test_a_spoken_send_presses_enter_once_like_a_tap(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    monkeypatch.setenv("SHUUSH_DO_SETTLE_MS", "0")
    ad = Fake()
    r = do.send_after(t, rt, sleep=lambda s: None, ad=ad, spoken=True)
    assert r["result"] == "sent" and ad.sent == ["0xabc"]
    assert json.loads((rt / "do.json").read_text())["result"] == "sent"
    assert do.tap(rt, ad)["result"] == "none" and ad.sent == ["0xabc"]


def test_a_spoken_send_waits_and_says_nothing_for_a_take_that_was_not_typed(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "takes" / t / "disposition").write_text("recovered\n")
    ad = Fake()
    r = do.send_after(t, rt, sleep=lambda s: None, ad=ad, spoken=True)
    assert r["result"] == "unsent" and ad.sent == [] and not (rt / "do.json").exists()


def test_a_spoken_send_is_not_sent_when_focus_moved_before_the_text_landed(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    monkeypatch.setenv("SHUUSH_DO_SETTLE_MS", "0")
    ad = Fake(focus="0xdef")
    assert do.send_after(t, rt, sleep=lambda s: None, ad=ad, spoken=True)["result"] == "moved" and ad.sent == []


def test_a_spoken_send_into_a_terminal_whose_agent_left_says_so(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    monkeypatch.setenv("SHUUSH_DO_SETTLE_MS", "0")
    d = rt / "takes" / t
    (d / "target_window").write_text(json.dumps({"class": "kitty", "address": "0xabc", "pid": 7}))
    monkeypatch.setattr(do, "agent_in", lambda w, pane=None: "")
    ad = Fake()
    r = do.send_after(t, rt, sleep=lambda s: None, ad=ad, spoken=True)
    assert r["result"] == "prompt" and ad.sent == []
    # A tap of the Do key is the owner's own key: it still sends there.
    assert do.tap(rt, ad)["result"] == "sent"


@pytest.fixture
def model():
    said = {"text": ""}

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": said["text"]}}]}).encode())

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", said
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def dictate(tmp_path, box, model, heard, cleaned, cls="com.t3tools.T3Code", setting="1"):  # noqa: F811
    scripts = pp_copy(tmp_path)
    calls = tmp_path / "do-calls"
    shim = tmp_path / "bin/setsid"
    shim.write_text(f'#!/bin/sh\n[ "$1" = -f ] && shift\nshift 2\nprintf "%s\\n" "$*" >> {str(calls)!r}\n')
    shim.chmod(0o755)
    url, said = model
    said["text"] = cleaned
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f"PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\nPP_SPOKEN_SEND={setting}\n")
    (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": cls}))
    rt = tmp_path / "rt/voxtype"
    run(box, scripts / "voxtype-toggle.sh", "hold")
    t = (rt / "take_id").read_text()
    (rt / "takes" / t / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    (rt / "takes" / t / "privacy").write_text("known:atspi")
    out = run(dict(box, VOXTYPE_TAKE_ID=t), scripts / "voxtype-postprocess.sh", text=heard).stdout
    end = time.monotonic() + 3
    while not calls.exists() and time.monotonic() < end:
        time.sleep(0.02)
    return out, t, calls.read_text().split("\n")[0].replace(str(scripts) + "/", "") if calls.exists() else ""


def test_the_owners_take_is_typed_without_send_and_enter_is_asked_for(tmp_path, box, model):  # noqa: F811
    out, t, call = dictate(tmp_path, box, model, "Hey I'm not thinking about this right send.",
                           "Hey, I'm not thinking about this right. Send.")
    assert out == "Hey, I'm not thinking about this right."
    assert call == f"shuush_do.py send-after {t} --spoken"
    assert "spoken send" in (tmp_path / "rt/voxtype/pp.log").read_text()


@pytest.mark.parametrize("cleaned", ["Can you send the report?", "Please send.", "Then send it to Bob."])
def test_send_in_the_sentence_is_typed_and_nothing_is_pressed(tmp_path, box, model, cleaned):  # noqa: F811
    out, _, call = dictate(tmp_path, box, model, cleaned.lower().rstrip(".?"), cleaned)
    assert "send" in out and call == ""


def test_the_setting_off_types_send_as_said(tmp_path, box, model):  # noqa: F811
    out, _, call = dictate(tmp_path, box, model, "looks good send", "Looks good. Send.", setting="0")
    assert out == "Looks good. Send." and call == ""


def test_a_shell_prompt_in_kitty_gets_the_word_not_an_enter(tmp_path, box, model):  # noqa: F811
    out, _, call = dictate(tmp_path, box, model, "git push send", "Git push. Send.", cls="kitty")
    assert out.lower().rstrip(".").endswith("send") and call == ""
