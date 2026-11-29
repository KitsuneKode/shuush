#!/usr/bin/env python3
"""The agents the e2e world's voice commands reach, behind kuwai's real `kuwai-agents`.

    fake_agents.py t3 DIR                      kuwai-t3: DIR/t3.json as it is now
    fake_agents.py t3-answer DIR THREAD REQ D  kuwai-t3-answer: answers only a request still pending
                                               (T3's server says "not pending" otherwise), then resolves it
    fake_agents.py kittymux DIR ARGS…          kittymux: writes down act / answer, does nothing
    fake_agents.py hooks DIR                   kuwai-agent-hook list: none
    fake_agents.py hook DIR KEY ID TOOL WHAT   a permission hook the way kittymux's mux-ask is one: publishes
                                               asks/KEY.json and waits for "allow ID" / "deny ID" in
                                               asks/KEY.answer; leaves when its file is replaced

Everything answered lands in DIR/answers.log, one line each: who answered what, by which id.
"""
import json
import os
import sys
import time
from pathlib import Path


def log(d: Path, line: str) -> None:
    with open(d / "answers.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def t3(d: Path) -> int:
    try:
        sys.stdout.write((d / "t3.json").read_text())
    except OSError:
        sys.stdout.write('{"alive":false,"items":[]}')
    return 0


def t3_answer(d: Path, thread: str, req: str, decision: str) -> int:
    p = d / "t3.json"
    doc = json.loads(p.read_text())
    for it in doc.get("items", []):
        r = it.get("request") or {}
        if it.get("thread") == thread and it.get("status") == "waiting" and r.get("id") == req:
            it.update(status="running", ask=None, request=None)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc))
            os.replace(tmp, p)
            log(d, f"t3 {thread} {req} {decision}")
            print(json.dumps({"ok": True}))
            return 0
    print(json.dumps({"ok": False, "why": "gone"}))
    return 1


def hook(d: Path, key: str, rid: str, tool: str, what: str, state: Path) -> int:
    asks = state / "asks"
    asks.mkdir(parents=True, exist_ok=True)
    req, ans = asks / f"{key}.json", asks / f"{key}.answer"
    ans.unlink(missing_ok=True)
    now = int(time.time())
    tmp = asks / f".{key}.tmp"
    tmp.write_text(json.dumps({"version": 2, "id": rid, "key": key, "agent": "claude", "tool": tool, "what": what,
                               "at": now, "until": now + 120}))
    os.replace(tmp, req)
    end = time.time() + 120
    while time.time() < end:
        try:
            if json.loads(req.read_text()).get("id") != rid:
                return 0
        except (OSError, ValueError):
            return 0
        if ans.exists():
            reply = ans.read_text()[:64]
            if reply in (f"allow {rid}", f"deny {rid}"):
                log(d, f"hook {key} {rid} {reply.split()[0]}")
                req.unlink(missing_ok=True)
                ans.unlink(missing_ok=True)
                return 0
            if not reply.startswith(("allow ", "deny ")):
                ans.unlink(missing_ok=True)
        time.sleep(0.1)
    return 0


def main(argv: list[str]) -> int:
    mode, d = argv[0], Path(argv[1])
    if mode == "t3":
        return t3(d)
    if mode == "t3-answer":
        return t3_answer(d, *argv[2:5])
    if mode == "kittymux":
        log(d, "kittymux " + " ".join(argv[2:]))
        return 0
    if mode == "hooks":
        print("[]")
        return 0
    if mode == "hook":
        return hook(d, argv[2], argv[3], argv[4], argv[5], Path(argv[6]))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
