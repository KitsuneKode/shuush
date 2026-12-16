"""The local model as a hedge beside a cloud call, or as a long take's fallback.

usage: shuush_local_hedge.py DIR URL MODEL DEADLINE_MS [--delay-ms N] [--max-words N]

DIR holds ``messages`` (the local request, JSON), ``raw`` (the transcript the
request frames) and, written by the caller, ``go`` (start now: the cloud call
already failed) or ``cancel`` (the cloud answer was taken). The answer goes to
``DIR/local``; exit 0 when it holds one, 2 when cancelled, 3 when the model is
not loaded (a cold load takes seconds: the take never waits for it), 4 when
nothing came back in time.

A take longer than ``--max-words`` is cleaned in chunks of whole sentences, so
a CPU model reads each in time; a chunk the model misses or the gate refuses
stays as heard, and ``DIR/partial`` says so. Nothing here leaves this computer, and nothing is logged but
counts.

``DIR/started`` holds the wall-clock ms of the first request and ``DIR/local.json`` the counts
(chunks, cleaned, asked, timeouts, load_ms), written however the run ends. With ``PP_SPAN_DIR`` (the
take's directory) each request is also a span in its timing.jsonl: chunk, outcome, Ollama's load time.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))

LOCAL_URL = re.compile(r"http://(?:127\.0\.0\.1|\[::1\]|localhost)(?::[0-9]+)?")
# Context a chunk does not need: the prompt stays short, so each chunk is read in time.
CHUNK_DROP = re.compile(
    r"<(screen|field|draft|selection|clipboard|clipboard_terms|memory|previous)>.*?</\1>\n?", re.S)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def corrects_back(before: str, sep: str, sent: str) -> bool:
    """`sent` opens with a self-correction that reaches into `before`."""
    import shuush_format as fmt
    text = before + sep + sent
    return any(c0 >= len(before) and start < len(before) for c0, _c1, start, _end, _m in fmt.correction_cues(text))


def chunks(text: str, max_words: int) -> list[tuple[str, str]]:
    """(chunk, separator after it): whole sentences, at most max_words each."""
    pieces: list[tuple[str, str]] = []
    pos = 0
    for m in SENTENCE.finditer(text):
        pieces.append((text[pos:m.start()], m.group()))
        pos = m.end()
    pieces.append((text[pos:], ""))
    out: list[tuple[str, str]] = []
    cur, cur_sep, cur_n = "", "", 0
    for sent, sep in pieces:
        words = sent.split()
        if not words:
            if out or cur:
                cur_sep += sep
            continue
        # A sentence longer than the limit is cut at the limit.
        while len(words) > max_words:
            if cur:
                out.append((cur, cur_sep))
                cur, cur_sep, cur_n = "", "", 0
            out.append((" ".join(words[:max_words]), " "))
            words = words[max_words:]
        sent = " ".join(words)
        # "... on Tuesday. No wait, I meant Wednesday.": a sentence that takes
        # back the one before stays in its chunk, or the model never sees what it corrects.
        if cur and cur_n + len(words) > max_words and not (
                cur_n + len(words) <= 2 * max_words and corrects_back(cur, cur_sep, sent)):
            out.append((cur, cur_sep))
            cur, cur_sep, cur_n = "", "", 0
        cur = cur + cur_sep + sent if cur else sent
        cur_sep, cur_n = sep, cur_n + len(words)
    if cur:
        out.append((cur, cur_sep))
    return out


def loaded(url: str, model: str) -> bool:
    """False only when the server lists what it has loaded and the model is not
    there. A server that cannot say is asked anyway: the call has its deadline."""
    try:
        with urllib.request.urlopen(url + "/api/ps", timeout=0.3) as reply:
            models = json.load(reply)["models"]
        names = {m.get("name") for m in models} | {m.get("model") for m in models}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True
    return model in names or (":" not in model and f"{model}:latest" in names)


def _load_ms(res: dict, info: dict | None) -> None:
    value = res.get("load_duration")
    if info is not None and type(value) in (int, float) and value >= 0:
        info["load_ms"] = int(value // 1_000_000)


def ask(url: str, model: str, messages: list, maxtok: int, timeout: float,
        heard: str = "", style: str = "", mode: str = "default", info: dict | None = None) -> str:
    """The model's answer; `info` gets Ollama's load_ms when the reply has it."""
    import shuush_speed as speed

    load = speed.local_load(model)
    keep_alive = load["keep_alive"]
    opts: dict = {"temperature": 0, "num_predict": maxtok, **load["options"]}
    if mode != "command" and speed.is_s1_mini(model):
        opts["stop"] = ["<|im_end|>", "<|endoftext|>"]
        body = json.dumps({
            "model": model,
            "prompt": speed.s1_prompt(heard, style=style, mode=mode),
            "raw": True,
            "stream": False,
            "keep_alive": keep_alive,
            "options": opts,
        }).encode()
        req = urllib.request.Request(url + "/api/generate", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as reply:
            res = json.load(reply)
        _load_ms(res, info)
        if res.get("done_reason") == "length":
            return ""
        text = res.get("response") or ""
        return re.sub(r"<think>.*?</think>\s*", "", text, flags=re.S).strip()

    body = json.dumps({
        "model": model, "messages": messages, "stream": False, "think": False, "keep_alive": keep_alive,
        "options": opts,
    }).encode()
    req = urllib.request.Request(url + "/api/chat", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as reply:
        res = json.load(reply)
    _load_ms(res, info)
    if res.get("done_reason") == "length":
        return ""
    text = (res.get("message") or {}).get("content") or ""
    return re.sub(r"<think>.*?</think>\s*", "", text, flags=re.S).strip()


def with_dictation(messages: list, framed: str, drop_context: bool) -> list:
    last = dict(messages[-1])
    content = last["content"]
    if drop_context:
        content = CHUNK_DROP.sub("", content)
    start = content.rfind("<dictation>")
    end = content.rfind("</dictation>")
    if start < 0 or end < start:
        raise ValueError("no dictation block")
    last["content"] = content[:start] + "<dictation>" + framed + content[end:]
    return messages[:-1] + [last]


def plausible(heard: str, out: str) -> bool:
    """The bash `sane` check, for one chunk; a chunk keeps at least a third of its words."""
    if not out or re.match(r"(?i)^(sure|here( is|'s)|i am (a|an) |i'm (a|an|sorry)|as an ai|i can(no|')t)", out):
        return False
    rw, ow = len(heard.split()), len(out.split())
    if rw * 35 > ow * 100:
        return False
    return ow <= rw + 3 if rw < 6 else ow * 100 <= rw * 130


def main(argv: list[str]) -> int:
    d, url, model, deadline = Path(argv[0]), argv[1], argv[2], int(argv[3])
    opts = dict(zip(argv[4::2], argv[5::2]))
    delay = int(opts.get("--delay-ms", "0"))
    max_words = max(8, int(opts.get("--max-words", "40")))
    style = opts.get("--style", os.environ.get("PP_STYLE", ""))
    mode = opts.get("--mode", os.environ.get("PP_MODE", "default"))
    maxtok = int(os.environ.get("PP_MAXTOK_LOCAL", "512"))
    if not LOCAL_URL.fullmatch(url) or model.lower().endswith((":cloud", "-cloud")):
        return 4
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(2))
    start = now_ms() + delay
    while now_ms() < start and not (d / "go").exists():
        if (d / "cancel").exists():
            return 2
        time.sleep(0.02)
    if (d / "cancel").exists():
        return 2
    # Beside a cloud call a cold model is never waited for; as the take's own
    # cleanup (--cold wait) it loads inside the take's deadline.
    if opts.get("--cold", "skip") != "wait" and not loaded(url, model):
        return 3
    messages = json.loads((d / "messages").read_text(encoding="utf-8"))
    raw = (d / "raw").read_text(encoding="utf-8")
    import voxtype_pp_gate as gate

    parts = chunks(raw, max_words) if len(raw.split()) > max_words else [(raw, "")]
    done: list[str | None] = [None] * len(parts)
    meta = {"chunks": len(parts), "cleaned": 0, "asked": 0, "timeouts": 0, "load_ms": 0}
    try:
        for i, (heard, _sep) in enumerate(parts):
            left = (deadline - now_ms()) / 1000 - 0.15
            if left < 0.4 or (d / "cancel").exists():
                break
            if not meta["asked"]:
                (d / "started").write_text(str(now_ms()))
            meta["asked"] += 1
            info: dict = {}
            t0 = _mono()
            try:
                text = ask(url, model, with_dictation(messages, gate.neutralize_tags(heard), len(parts) > 1),
                           min(maxtok, max(64, len(heard.split()) * 3)) if len(parts) > 1 else maxtok, left,
                           heard=heard, style=style, mode=mode, info=info)
            except (OSError, ValueError, urllib.error.URLError) as e:
                timeout = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
                meta["timeouts"] += timeout
                _span(i, len(parts), t0, "timeout" if timeout else "error", info)
                break
            meta["load_ms"] += info.get("load_ms", 0)
            if len(parts) == 1:
                done[i] = text or None
                _span(i, 1, t0, "ok" if text else "error", info)
                break
            # Each chunk is judged against its own words, before the gate can rebuild a
            # bad answer from them; the caller gates the whole.
            kept = gate.constrain(heard, text) if plausible(heard, text) else ""
            if kept and gate.output_invariants_ok(heard, kept):
                done[i] = kept
            _span(i, len(parts), t0, ("ok" if kept == text else "restored") if done[i] else "guard", info)
    finally:
        meta["cleaned"] = sum(t is not None for t in done)
        try:
            (d / "local.json").write_text(json.dumps(meta))
        except OSError:
            pass
    if not any(done):
        return 4
    out = "".join((text if text is not None else heard) + sep
                  for (heard, sep), text in zip(parts, done))
    tmp = d / "local.tmp"
    tmp.write_text(out.rstrip() if len(parts) > 1 else out, encoding="utf-8")
    tmp.replace(d / "local")
    if meta["cleaned"] < meta["chunks"]:
        (d / "partial").touch()  # part as heard: a cloud answer still on its way is better
    return 0


def _mono() -> int:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1_000_000


def _span(chunk: int, n: int, t0: int, outcome: str, info: dict) -> None:
    """One request as a span in the take's timing.jsonl (PP_SPAN_DIR): counts and labels only."""
    take_dir = os.environ.get("PP_SPAN_DIR", "")
    if not take_dir:
        return
    try:
        import shuush_timing
        shuush_timing.record_span(take_dir, {
            "kind": "request", "provider": "local", "chunk": chunk, "chunks": n, "outcome": outcome,
            "start_ms": t0, "end_ms": _mono(), **({"load_ms": info["load_ms"]} if "load_ms" in info else {})})
    except Exception:  # noqa: BLE001 - timing never costs the take its words
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
