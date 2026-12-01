"""Optional CPU-only intent proposals. The router owns every command and argument.

Asks the Ollama cleanup already uses (PP_LOCAL_URL, loopback only) with num_gpu 0, so the
dGPU is never woken for it; the model unloads 15 s after its last proposal.
"""
import http.client
import json
import os
import re
import subprocess
from urllib.parse import urlsplit

import shuush_command as grammar
import shuush_command_desktop as desktop

MODEL = "qwen3:1.7b"
URL = "http://127.0.0.1:11434"
TIMEOUT = 1.5
APP_VERBS = {"bring", "launch", "open", "start", "switch", "focus", "show", "run"}
SCREEN_NOUNS = {"monitor", "screen", "display"}
NAVIGATION_VERBS = APP_VERBS | {"go", "jump", "take", "move", "send", "put"}
ADJUST_VERBS = {"turn", "make", "raise", "lower", "increase", "decrease"}
MEDIA_WORDS = {"song", "track", "music", "cider", "playback", "playing", "listening"}
REQUEST = re.compile(r"^(?:(?:could|would|can|will) (?:you|we|i) )?([a-z]+)\b")
NEGATED = re.compile(r"\b(?:not|never|no|don't|dont|doesn't|shouldn't|can't|cannot|won't|without)\b")


def endpoint():
    """(host, port) of the local Ollama, or None for anything off this machine."""
    try:
        u = urlsplit(os.environ.get("SHUUSH_DO_MODEL_URL") or os.environ.get("PP_LOCAL_URL") or URL)
        port = u.port or 11434
    except ValueError:
        return None
    if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    return u.hostname, port


def candidates(text: str, apps: list[str]) -> list[str]:
    """Canonical commands with a task and arguments supported by the utterance."""
    if NEGATED.search(text.lower().replace("’", "'")):
        return []
    text = grammar.normalise(text)
    words = set(text.split())
    request = REQUEST.match(text)
    head = request[1] if request else ""
    move = head in {"move", "send", "put"}

    choices = []
    if head in APP_VERBS:
        for name in apps:
            title = grammar.normalise(name)
            if title and len(title) <= 60 and words.intersection(title.split()):
                choices.append(f"open {title}")
            if len(choices) == 8:
                break

    workspace = re.search(r"\b(?:workspace|desktop) (?:number )?([a-z0-9]+)\b", text)
    n = desktop._num(workspace[1], 1, 10) if workspace and workspace[1] not in {"to", "for"} else None
    screens = []
    if words & SCREEN_NOUNS:
        for arg in re.findall(r"\b(?:monitor|screen|display) (?:number )?([a-z0-9]+)\b", text):
            target = desktop._num(arg, 1, 9)
            if target is not None and arg not in {"to", "for"}:
                screens.append(f"monitor {target}")
        for side in ("left", "right", "big", "laptop", "external", "other"):
            if re.search(rf"\b{side} (?:monitor|screen|display)\b", text):
                screens.append(f"the {side} screen")
    if n and head in NAVIGATION_VERBS:
        command = f"workspace {n}"
        if move:
            verb = "send" if head == "send" else "move"
            command = f"{verb} this to {command}"
        if screens:
            choices.extend(f"{command} on {screen}" for screen in screens)
        elif not words & SCREEN_NOUNS:
            choices.append(command)
    elif not workspace and screens and head in NAVIGATION_VERBS:
        prefix = "move this to" if move else "focus"
        choices.extend(f"{prefix} {screen}" for screen in screens)

    if words & MEDIA_WORDS and head in {
        "pause", "hold", "stop", "play", "resume", "continue", "unpause",
        "put", "next", "skip", "previous", "go", "what", "which", "who", "name", "identify", "like",
    }:
        cider = "cider" in words
        if words & {"pause", "hold", "stop"}:
            choices.append("pause on cider" if cider else "pause")
        if words & {"play", "resume", "continue", "unpause"}:
            choices.append("play on cider" if cider else "play")
        if words & {"next", "skip"}:
            choices.append("next on cider" if cider else "next track")
        if words & {"previous", "prior", "last"}:
            choices.append("previous on cider" if cider else "previous track")
        if words & {"what", "which", "who", "name", "identify"}:
            choices.append("what is playing")
        if "like" in words:
            choices.append("like this song")

    for noun in ("volume", "brightness"):
        if noun not in words or head not in ADJUST_VERBS:
            continue
        if words & {"up", "raise", "increase", "louder", "brighter"}:
            choices.append(f"{noun} up")
        if words & {"down", "lower", "decrease", "softer", "dimmer"}:
            choices.append(f"{noun} down")
    return list(dict.fromkeys(choices))


def propose(text, apps, timeout=TIMEOUT):
    where = endpoint()
    if os.environ.get("SHUUSH_DO_MODEL") != MODEL or not where or not 1 < len(text.split()) <= 24:
        return ""
    choices = candidates(text, apps)
    if not choices:
        return ""
    conn = http.client.HTTPConnection(*where, timeout=timeout)
    try:
        if subprocess.run(["pgrep", "-x", "cargo"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=0.3).returncode != 1:
            return ""
        options = ["none", *choices]
        schema = {"type": "object", "properties": {"say": {"type": "string", "enum": options}}, "required": ["say"],
                  "additionalProperties": False}
        system = ("Choose one of the given desktop commands only if the user explicitly wants it now. "
                  "Choose none for chatter, descriptions, unclear or negated requests, and arguments that do not match. "
                  "Return JSON with one say field. Choices: " + json.dumps(options))
        payload = {"model": MODEL, "stream": False, "think": False, "keep_alive": "15s", "format": schema,
                   "options": {"temperature": 0, "num_gpu": 0, "num_thread": 4, "num_ctx": 1024, "num_predict": 32},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": text[:200]}]}
        conn.request("POST", "/api/chat", json.dumps(payload), {"Content-Type": "application/json"})
        res = conn.getresponse()
        if res.status != 200:
            return ""
        obj = json.loads(json.loads(res.read(8192))["message"]["content"])
        if isinstance(obj, dict) and obj.keys() == {"say"} and obj["say"] in choices:
            return obj["say"]
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    finally:
        conn.close()
    return ""
