#!/usr/bin/env python3
"""shuush mic — does the microphone reach dictation?

    shuush mic           one line: ok, or what is wrong and what to do
    shuush mic --json    {"ok", "why", "say", "detail", "source"} (the pill reads this)
    shuush mic --open    open a sound mixer (pwvucontrol, pavucontrol, GNOME's or KDE's)

It reads PipeWire's graph once (`pw-dump`) and follows the default input back
to a microphone. What it can tell:

    none      no input at all
    missing   the default input is named but isn't there
    muted     the default input is muted (or at zero)
    unfed     the default input is a virtual one (an effects chain such as
              Easy Effects) and nothing reaches it: its microphone is gone,
              or was renamed (PipeWire's `….analog-stereo.42`) and the chain
              still looks for the old name
    ok        a microphone is there, or the input is virtual and idle with
              nothing to say it is broken

`say` and `detail` are plain words for a person: never a helper, a node name
or a path. `source` is the input's own description.
"""
from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SAY = {
    "none": "No microphone is connected",
    "missing": "Your microphone isn’t reaching dictation",
    "muted": "Your microphone is muted",
    "unfed": "Your microphone isn’t reaching dictation",
}
EE_NAMES = ("easyeffects_source", "easyeffects_source_", "ee_source")
MIXERS = (["pwvucontrol"], ["pavucontrol"], ["gnome-control-center", "sound"], ["kcmshell6", "kcm_pulseaudio"])


def dump(timeout: float = 3.0) -> list | None:
    try:
        p = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        doc = json.loads(p.stdout or "null")
    except ValueError:
        return None
    return doc if isinstance(doc, list) else None


def ee_input(home: Path | None = None) -> str:
    """The microphone Easy Effects is set to take its input from ("" when it follows the default)."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (home or Path.home()) / ".config")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read(base / "easyeffects" / "db" / "easyeffectsrc", encoding="utf-8")
    except (OSError, configparser.Error):
        return ""
    if not cp.has_section("StreamInputs"):
        return ""
    if cp.get("StreamInputs", "useDefaultInputDevice", fallback="false").strip().lower() == "true":
        return ""
    return cp.get("StreamInputs", "inputDevice", fallback="").strip()


def _props(o: dict) -> dict:
    return ((o.get("info") or {}).get("props") or {}) if isinstance(o, dict) else {}


def _default_source(doc: list) -> str:
    named = {}
    for o in doc:
        if o.get("type") != "PipeWire:Interface:Metadata":
            continue
        for e in o.get("metadata") or []:
            if e.get("key") in ("default.audio.source", "default.configured.audio.source"):
                v = e.get("value")
                name = v.get("name") if isinstance(v, dict) else None
                if isinstance(name, str) and name:
                    named.setdefault(e["key"], name)
    return named.get("default.audio.source") or named.get("default.configured.audio.source") or ""


def _muted(node: dict) -> bool:
    for p in ((node.get("info") or {}).get("params") or {}).get("Props") or []:
        if not isinstance(p, dict):
            continue
        if p.get("mute") is True:
            return True
        vols = p.get("channelVolumes")
        if isinstance(vols, list) and vols and all(isinstance(v, (int, float)) and v <= 0 for v in vols):
            return True
    return False


def _virtual(props: dict) -> bool:
    return "Virtual" in str(props.get("media.class") or "") or (props.get("node.virtual") is True and "device.id" not in props)


def _hardware(props: dict) -> bool:
    return str(props.get("media.class") or "") == "Audio/Source" and not props.get("node.virtual") and "device.id" in props


def check(doc: list | None = None, ee: str | None = None) -> dict:
    doc = dump() if doc is None else doc
    if doc is None:
        return {"ok": True, "why": "unknown", "say": "", "detail": "", "source": ""}
    nodes = {o["id"]: o for o in doc if isinstance(o, dict) and o.get("type") == "PipeWire:Interface:Node" and "id" in o}
    by_name = {str(_props(n).get("node.name") or ""): n for n in nodes.values()}
    mics = [n for n in nodes.values() if _hardware(_props(n))]
    links = [(l.get("info") or {}) for l in doc if isinstance(l, dict) and l.get("type") == "PipeWire:Interface:Link"]
    name = _default_source(doc)
    node = by_name.get(name) if name else None
    if node is None and not name:
        node = mics[0] if mics else None
    if node is None:
        why = "missing" if name else "none"
        detail = "The input it was set to isn’t connected" if name else ""
        if not name and not mics:
            why = "none"
        return verdict(why, detail, "")
    props = _props(node)
    source = str(props.get("node.description") or props.get("node.nick") or props.get("node.name") or "")
    if _muted(node):
        return verdict("muted", "Unmute it in Sound", source)
    if not _virtual(props):
        return verdict("ok", "", source)
    # A virtual input: what feeds it? Walk the links back to a microphone.
    seen, todo, fed, used = set(), [node["id"]], False, False
    while todo:
        nid = todo.pop()
        if nid in seen:
            continue
        seen.add(nid)
        for l in links:
            if l.get("output-node-id") == node["id"]:
                used = True
            if l.get("input-node-id") != nid:
                continue
            src = nodes.get(l.get("output-node-id"))
            if src is None:
                continue
            if _hardware(_props(src)):
                fed = True
            todo.append(src["id"])
    if fed:
        return verdict("ok", "", source)
    ee = ee_input() if ee is None else ee
    is_ee = any(str(props.get("node.name") or "").startswith(x) for x in EE_NAMES) or \
        str(props.get("application.id") or "") == "com.github.wwmm.easyeffects"
    if is_ee and ee and ee not in by_name:
        return verdict("unfed", "Easy Effects is set to a microphone that isn’t there; choose it again in Easy Effects", source)
    if used:
        what = "Easy Effects has no microphone to use" if is_ee else f"Nothing is feeding {source or 'the input'}"
        return verdict("unfed", what, source)
    if is_ee and not mics:
        return verdict("unfed", "Easy Effects has no microphone to use", source)
    return verdict("ok", "", source)


def verdict(why: str, detail: str, source: str) -> dict:
    return {"ok": why == "ok", "why": why, "say": SAY.get(why, ""), "detail": detail, "source": source}


def open_mixer() -> int:
    for cmd in MIXERS:
        if shutil.which(cmd[0]):
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return 0
    print("No sound mixer is installed (pwvucontrol or pavucontrol)", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    if "--open" in argv:
        return open_mixer()
    v = check()
    if "--json" in argv:
        print(json.dumps(v, ensure_ascii=False))
    elif v["ok"]:
        print(f"ok: {v['source']}" if v["source"] else "ok")
    else:
        print(v["say"] + (f" — {v['detail']}" if v["detail"] else ""))
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
