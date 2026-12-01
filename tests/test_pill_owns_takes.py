"""The pill owns every take: commands run with the OSD on when the pill is KitsuneHud,
the pill reads the Do key's receipts and answers cards by their ids, and the microphone
check says in plain words why a take hears nothing."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_do as do  # noqa: E402
import shuush_mic as mic  # noqa: E402

HUD = (ROOT / "osd/kitsune-hud/KitsuneHud.qml").read_text()


# ── the command take and the OSD ────────────────────────────────────────────────

def _start(monkeypatch, tmp_path, style):
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "123"
    d.mkdir(parents=True)
    if style is not None:
        (rt / "quickshell-style.json").write_text(json.dumps({"custom_qml": style}))
    calls = []
    monkeypatch.setattr(do, "_run", lambda cmd, timeout=2.0: (calls.append(cmd), (0, ""))[1])
    monkeypatch.setattr(do, "has_do_profile", lambda: False)
    monkeypatch.delenv("SHUUSH_VOXTYPE_BIN", raising=False)
    monkeypatch.delenv("SHUUSH_DO_OSD", raising=False)
    assert do.start_take(d)
    return calls[0]


def test_with_the_kitsune_pill_a_command_take_shows_on_it(monkeypatch, tmp_path):
    cmd = _start(monkeypatch, tmp_path, "file:///home/u/.config/voxtype/osd/kitsune-hud/KitsuneHud.qml?v=2")
    assert "--no-osd" not in cmd and "--no-post-process" in cmd


def test_any_other_osd_keeps_a_command_take_hidden(monkeypatch, tmp_path):
    assert "--no-osd" in _start(monkeypatch, tmp_path, "file:///somewhere/else/Orb.qml")
    assert "--no-osd" in _start(monkeypatch, tmp_path / "b", None)


def test_the_choice_can_be_forced(monkeypatch, tmp_path):
    rt = tmp_path / "voxtype"
    rt.mkdir()
    monkeypatch.setenv("SHUUSH_DO_OSD", "0")
    (rt / "quickshell-style.json").write_text(json.dumps({"custom_qml": "/x/kitsune-hud/KitsuneHud.qml"}))
    assert do.pill_shows_commands(rt) is False
    monkeypatch.setenv("SHUUSH_DO_OSD", "1")
    (rt / "quickshell-style.json").unlink()
    assert do.pill_shows_commands(rt) is True


# ── what the pill reads and how it answers ──────────────────────────────────────

def test_the_pill_reads_the_do_receipts_and_the_key_before_the_daemon():
    assert '"/voxtype/do.json"' in HUD and "onLoaded: root._settleDo(text())" in HUD
    assert '"/kuwai/vox-press"' in HUD and "root._pressed(P.press(text()))" in HUD
    assert 'import "pill.mjs" as P' in HUD


def test_a_card_is_answered_by_its_ids_as_arguments_never_pasted():
    press = HUD[HUD.index("function _press(b)"):]
    press = press[: press.index("\n    }\n")]
    assert "P.leave(note)" in press and "P.answer(note, b.n)" in press
    assert """['sh', '-c', 'command -v shuush >/dev/null 2>&1 && exec shuush do "$@"', "sh"]""".replace("'", '"') in press.replace("'", '"')


def test_buttons_take_the_pointer_only_while_they_show():
    assert "readonly property bool wantsPointer: bodyOn && buttons.length > 0" in HUD
    sync = HUD[HUD.index("function _syncPointer()"):]
    sync = sync[: sync.index("\n    }\n")]
    assert "w.mask = want" in sync and "w.mask = _maskWas" in sync
    # Buttons first; while a take sits on its window the card takes the pointer to be dragged.
    assert "readonly property var pointerRegion: wantsPointer ? buttonsHit : dragReady || dragging ? cardHit : null" in HUD


def test_hidden_cards_are_redacted_and_text_is_plain():
    assert "readonly property var seen: noteOn ? (hidden ? P.redact(note) : note) : null" in HUD
    assert "readonly property bool hidden: privateNow || hostHide" in HUD
    for name in ("bodyWords", "btnLabel"):
        block = HUD[HUD.index("id: " + name):]
        assert "textFormat: Text.PlainText" in block[: block.index("}")]


def test_files_read_right_after_a_reload_are_read_in_full():
    # reload() alone is asynchronous: text() returned the previous take's id.
    for ident in ("takeFile", "outcomeFile", "sensitiveFile", "privateFile"):
        block = HUD[HUD.index("id: " + ident):]
        assert "blockAllReads: true" in block[: block.index("}")]


def test_a_command_waits_for_its_result_instead_of_reading_the_outcome():
    apply = HUD[HUD.index("function _applyState(next)"):]
    apply = apply[: apply.index("\n    }\n")]
    assert "else if (wasActive && cmdTake)" in apply and "resultWait.restart()" in apply


@pytest.mark.skipif(not shutil.which("bun"), reason="bun is not installed")
def test_the_pill_logic():
    p = subprocess.run(["bun", "test", "tests/hud"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr


# ── the microphone ──────────────────────────────────────────────────────────────

def node(i, name, cls, desc="", virtual=False, device=True, mute=False, vols=(1.0, 1.0), app=""):
    props = {"node.name": name, "media.class": cls, "node.description": desc or name}
    if virtual:
        props["node.virtual"] = True
    if device and not virtual:
        props["device.id"] = 100 + i
    if app:
        props["application.id"] = app
    return {"id": i, "type": "PipeWire:Interface:Node",
            "info": {"props": props, "params": {"Props": [{"mute": mute, "channelVolumes": list(vols)}]}}}


def link(a, b):
    return {"id": 1000 + a * 10 + b, "type": "PipeWire:Interface:Link", "info": {"output-node-id": a, "input-node-id": b}}


def default(name):
    return {"id": 1, "type": "PipeWire:Interface:Metadata",
            "metadata": [{"key": "default.audio.source", "value": {"name": name}}]}


MIC = "alsa_input.pci-0000_00_1f.3.analog-stereo"
EE = node(95, "easyeffects_source", "Audio/Source/Virtual", "Easy Effects Source", virtual=True,
          app="com.github.wwmm.easyeffects")
VOX = node(300, "voxtype", "Stream/Input/Audio", device=False)


def test_a_microphone_is_fine():
    v = mic.check([default(MIC), node(154, MIC, "Audio/Source", "Built-in Audio")], ee="")
    assert v == {"ok": True, "why": "ok", "say": "", "detail": "", "source": "Built-in Audio"}


def test_the_incident_a_renamed_microphone_behind_easy_effects():
    # PipeWire renamed the mic (….42); Easy Effects still looked for the old name.
    doc = [default("easyeffects_source"), EE, node(154, MIC + ".42", "Audio/Source")]
    v = mic.check(doc, ee=MIC)
    assert v["ok"] is False and v["why"] == "unfed"
    assert v["say"] == "Your microphone isn’t reaching dictation"


def test_a_take_listening_to_an_input_nothing_feeds():
    doc = [default("easyeffects_source"), EE, node(154, MIC, "Audio/Source"), VOX, link(95, 300)]
    v = mic.check(doc, ee=MIC)
    assert v["why"] == "unfed" and "Easy Effects" in v["detail"]


def test_an_effects_chain_fed_by_the_microphone_is_fine():
    chain = node(200, "ee_soe_filter", "Audio/Sink", device=False)
    doc = [default("easyeffects_source"), EE, node(154, MIC, "Audio/Source"), chain, VOX,
           link(154, 200), link(200, 95), link(95, 300)]
    assert mic.check(doc, ee=MIC)["ok"] is True


def test_muted_missing_and_none():
    assert mic.check([default(MIC), node(154, MIC, "Audio/Source", mute=True)], ee="")["why"] == "muted"
    assert mic.check([default(MIC), node(154, MIC, "Audio/Source", vols=(0.0, 0.0))], ee="")["why"] == "muted"
    assert mic.check([default("gone"), node(154, MIC, "Audio/Source")], ee="")["why"] == "missing"
    assert mic.check([], ee="")["why"] == "none"


def test_no_graph_says_nothing(monkeypatch):
    monkeypatch.setattr(mic, "dump", lambda timeout=3.0: None)
    assert mic.check(ee="") == {"ok": True, "why": "unknown", "say": "", "detail": "", "source": ""}


def test_the_words_never_name_a_helper_or_a_path():
    for why in ("none", "missing", "muted", "unfed"):
        assert not any(x in mic.SAY[why].lower() for x in ("/", "pipewire", "shuush", "voxtype", "pw-", "node"))


def test_easy_effects_input_device_from_its_settings(tmp_path, monkeypatch):
    db = tmp_path / "easyeffects" / "db"
    db.mkdir(parents=True)
    (db / "easyeffectsrc").write_text(f"[StreamInputs]\nblocklist=songrec\ninputDevice={MIC}\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert mic.ee_input() == MIC
    (db / "easyeffectsrc").write_text(f"[StreamInputs]\nuseDefaultInputDevice=true\ninputDevice={MIC}\n")
    assert mic.ee_input() == ""


def test_doctor_runs_the_check():
    src = (ROOT / "bin/shuush").read_text()
    assert '"$LIBEXEC/shuush_mic.py" --json' in src and 'check "mic"' in src
    assert 'mic)         exec python3 -I "$LIBEXEC/shuush_mic.py" "$@" ;;' in src
