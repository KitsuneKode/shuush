"""Optional CPU-only intent proposals. The router owns every command and argument.

Asks the Ollama cleanup already uses (PP_LOCAL_URL, loopback only) with num_gpu 0, so the
dGPU is never woken for it; the model unloads 15 s after its last proposal.
"""
import http.client
import json
import os
import subprocess
from urllib.parse import urlsplit

import shuush_command as grammar

MODEL = "qwen3:1.7b"
URL = "http://127.0.0.1:11434"


def endpoint():
    """(host, port) of the local Ollama, or None for anything off this machine."""
    u = urlsplit(os.environ.get("SHUUSH_DO_MODEL_URL") or os.environ.get("PP_LOCAL_URL") or URL)
    try:
        port = u.port or 11434
    except ValueError:
        return None
    if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    return u.hostname, port


def candidates(text, apps):
    words = set(grammar.normalise(text).split())
    choices = {("none", ""): ""}
    for name in apps:
        title = grammar.normalise(name)
        if title and len(title) <= 60 and words.intersection(title.split()):
            choices["open", title] = "open " + title
    for word in words:
        n = grammar.number(word, 1, 10)
        if n:
            choices["workspace", str(n)] = f"workspace {n}"
            choices["agent", str(n)] = f"agent {n}"
    choices.update({(op, ""): phrase for op, phrase in (
        ("next_track", "next on cider"), ("previous_track", "previous on cider"), ("favorite_track", "like this song"),
        ("identify_track", "what is playing"), ("pause_music", "pause on cider"), ("resume_music", "play on cider"))})
    for side in ("left", "right", "big", "laptop", "external"):
        if side in words:
            choices["monitor", side] = f"focus the {side} screen"
    return choices


def propose(text, apps, timeout=4.0):
    where = endpoint()
    if os.environ.get("SHUUSH_DO_MODEL") != MODEL or not where or not 1 < len(text.split()) <= 24:
        return ""
    conn = http.client.HTTPConnection(*where, timeout=timeout)
    try:
        if subprocess.run(["pgrep", "-x", "cargo"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=0.3).returncode != 1:
            return ""
        pairs = candidates(text, apps)
        schema = {"oneOf": [
            {"type": "object", "properties": {cmd: {"type": "string", "const": arg}},
             "required": [cmd], "additionalProperties": False} for cmd, arg in pairs]}
        options = [json.dumps({cmd: arg}, separators=(",", ":")) for cmd, arg in pairs]
        system = ("Choose the JSON object that means what the speaker requested. Choose none for unrelated, "
                  "negated or unclear speech. Identify_track names the song or singer. Pause_music puts playback "
                  "on hold. Bring an app back means open it. A desktop number is a workspace. Options: " + " ".join(options))
        payload = {"model": MODEL, "stream": False, "think": False, "keep_alive": "15s", "format": schema,
                   "options": {"temperature": 0, "num_gpu": 0, "num_thread": 4, "num_ctx": 1024, "num_predict": 48},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": text[:200]}]}
        conn.request("POST", "/api/chat", json.dumps(payload), {"Content-Type": "application/json"})
        res = conn.getresponse()
        if res.status != 200:
            return ""
        obj = json.loads(json.loads(res.read(8192))["message"]["content"])
        if isinstance(obj, dict) and len(obj) == 1:
            return pairs.get(next(iter(obj.items())), "")
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    finally:
        conn.close()
    return ""
