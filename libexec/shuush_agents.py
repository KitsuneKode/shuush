#!/usr/bin/env python3
"""Agents by voice: the Do key's agent commands (docs/VOICE-FIRST.md, phase 3).

A grammar module the router asks before the core grammar (shuush_command.py,
unchanged). It claims only its own heads; anything else is left to the core.

    allow · allow always · deny          the approval in the kitty pane Do was pressed over;
                                         anywhere else a numbered "Allow which?" card
    deny claude · allow kuwai            one of several, by its agent
    agent 3 · go to agent kuwai          an agent by the number the island shows, or
    go to kuwai claude                   by name (claimed from the core's "go to" only
                                         when it names an agent and no app)
    tell codex run the tests again       preview the words before sending to that agent
    stop claude · stop agent             Escape to that agent (asks first)
    status · what are agents doing       a short summary in the island
    slash compact · slash clear          preview a slash command to the agent in front

The agents come from kuwai (`kuwai-agents list`, `SHUUSH_AGENTS_BIN`), captured
when the take starts (the command take's agents.json): "allow" acts on what was
pending when you began to speak. allow, deny, allow always, stop and tell act only
on that capture: when it is missing or unreadable nothing is done ("Say it again"),
never on a later listing that could hold a request that came after you spoke
(go and status, which decide nothing, may list again). Every answer carries the request's own id;
kuwai re-reads the request before it answers and refuses when the id no longer
matches, so a prompt that changed while you spoke is never approved. "allow
always" and a command that can destroy something raise a card answered only by
voice ("yes" or "confirm"): a tap on Do never answers an agent. Every "allow" and
"allow always" raises that card, with the ask written out in full: an ask too long
for the island, or an edit whose change it can't show, is never answered by voice
("Can't read it all · go to it"). A number never answers by itself: "allow 2"
raises the numbered card, so the numbers are on screen before one is said. Saying
"allow" to an open Allow card answers it. Receipts and the Do log carry the action
and the ids, never what was asked or said.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import shuush_command as grammar

ALLOW = ("allow always", "always allow", "allow for the session", "allow for this session", "allow for session",
         "approve always", "always approve", "allow", "approve", "accept", "allow it", "allow that", "approve it",
         "approve that", "deny", "deny it", "deny that", "refuse", "refuse it", "reject", "reject it", "decline")
DECISION = {"allow always": "always", "always allow": "always", "allow for the session": "always",
            "allow for this session": "always", "allow for session": "always", "approve always": "always",
            "always approve": "always", "allow": "allow", "approve": "allow", "accept": "allow", "allow it": "allow",
            "allow that": "allow", "approve it": "allow", "approve that": "allow", "deny": "deny", "deny it": "deny",
            "deny that": "deny", "refuse": "deny", "refuse it": "deny", "reject": "deny", "reject it": "deny",
            "decline": "deny"}
STATUS = ("status", "agent status", "agents status", "agents", "what are agents doing", "what are the agents doing",
          "what are my agents doing", "what's everyone doing", "what is everyone doing", "how are the agents doing",
          "how are my agents doing", "where are the agents", "agent update")
STOP = ("stop", "interrupt")
HERE_WORDS = ("agent", "the agent", "this agent", "that agent")
SLASH = ("compact", "clear", "model", "cost", "context", "status", "help", "review", "usage", "init",
         "resume", "rewind", "memory", "agents", "mcp", "permissions", "export", "config", "doctor", "todos")
SPOKEN = {"claude": ("cloud", "clod", "clawed", "claud", "claude's", "clyde", "claud code", "claude code"),
          "codex": ("code x", "codecs", "kodex", "codex's", "code ex"),
          "kiro": ("kero", "kira", "keira", "kyro"), "gemini": ("jemini", "gemini cli"),
          "cursor": ("cursor agent",), "opencode": ("open code",)}
DESTROYS = re.compile(
    r"(?:^(?:\w+:\s*)?|[;&|(`]\s*|\b(?:sudo|doas|xargs|nohup|exec|time)\s+(?:-\S+\s+)*)"
    r"(?:sudo|doas|pkexec|dd|mkfs\S*|shred|wipefs|fdisk|parted|shutdown|reboot|poweroff|halt"
    r"|kill|pkill|killall|truncate|crontab\s+-r|rm\s+(?:-\S*[rRfd]\S*|--recursive|--force)|rmdir"
    r"|git\s+(?:push\b.*(?:\s-f\b|--force|--delete|\s:\S)|reset\s+--hard|clean\s+-\S*f\S*|checkout\s+--\s|branch\s+-D"
    r"|stash\s+(?:drop|clear)|filter-branch|reflog\s+expire|gc\s+--prune)"
    r"|docker\s+(?:rm|rmi|system\s+prune|volume\s+(?:rm|prune))|kubectl\s+delete|terraform\s+(?:destroy|apply)"
    r"|systemctl\s+(?:stop|disable|mask|kill)|npm\s+publish|cargo\s+publish|gh\s+(?:pr\s+merge|release|repo\s+delete)"
    r"|chmod\s+-R|chown\s+-R|find\b.*\s-delete)(?=$|[\s;&|)`])"
    r"|>\s*/dev/(?:sd|nvme|disk)|\bDROP\s+(?:TABLE|DATABASE)\b|\bTRUNCATE\s+TABLE\b|\|\s*(?:ba|z)?sh\b",
    re.IGNORECASE)
DECIDES = ("answer", "tell", "stop")
EDITS = ("edit", "write", "multiedit", "notebookedit")
SHOWN = 80
MATCH = 0.75
MARGIN = 0.1
SAY_MAX = 44


def bin_path() -> str:
    own = os.environ.get("SHUUSH_AGENTS_BIN")
    if own:
        return own
    shell = os.environ.get("KUWAI_SHELL") or str(Path.home() / ".local/share/kuwai/shell")
    p = Path(shell).parent / "bin" / "kuwai-agents"
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return shutil.which("kuwai-agents") or ""


def _cli(args: list[str], stdin: str | None = None, timeout: float = 12.0) -> dict:
    exe = bin_path()
    if not exe:
        return {"ok": False, "why": "none"}
    try:
        p = subprocess.run([exe, *args], input=stdin, capture_output=True, text=True, timeout=timeout,
                           stdin=None if stdin is not None else subprocess.DEVNULL)
        doc = json.loads((p.stdout or "").strip().splitlines()[-1]) if (p.stdout or "").strip() else {}
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return {"ok": False, "why": "failed"}
    return doc if isinstance(doc, dict) else {"ok": False, "why": "failed"}


def listing(timeout: float = 4.0) -> list[dict] | None:
    doc = _cli(["list"], timeout=timeout)
    agents = doc.get("agents")
    return [a for a in agents if isinstance(a, dict)] if isinstance(agents, list) else None


# ── the grammar ──────────────────────────────────────────────────────────────────


def _n(word: str, hi: int = 20) -> int | None:
    w = word.strip()
    if w in grammar.ORDINALS:
        return grammar.ORDINALS[w]
    return grammar.number(w, 1, hi)


def _target(rest: str) -> dict:
    """What follows a head: nothing, a number ("2", "number two", "the second", "agent 3"), or a name."""
    r = rest.strip()
    for lead in ("the ", "for "):
        if r.startswith(lead):
            r = r[len(lead):]
    if r in ("", "it", "that", "this", "this one", "that one", "one"):
        return {}
    m = re.fullmatch(r"(?:agent |number |option )?(?:number )?(?P<n>[a-z0-9]+)(?: one| agent)?", r)
    if m and _n(m.group("n")) is not None:
        return {"n": _n(m.group("n"))}
    if r.startswith("agent "):
        r = r[6:]
    if r.endswith(" agent"):
        r = r[:-6]
    return {"name": r} if r else {}


def parse(text: str) -> dict | None:
    """The agent command in a whole utterance, or None when it is not one (the core decides)."""
    t = grammar.normalise(text)
    if not t:
        return None
    if t in STATUS:
        return {"verb": "status"}
    for head in ALLOW:
        if t == head or t.startswith(head + " "):
            rest = t[len(head):].strip()
            decision = DECISION[head]
            if decision == "allow" and rest.endswith(" always"):
                rest, decision = rest[:-7].strip(), "always"
            if decision == "allow" and rest in ("always", "for the session", "for this session"):
                rest, decision = "", "always"
            return {"verb": "answer", "decision": decision, **_target(rest)}
    m = re.fullmatch(r"(?:(?:go to|switch to|jump to|show me) )?(?:the )?agent (?:number )?(?P<n>[a-z0-9]+)", t)
    if m and _n(m.group("n")) is not None:
        return {"verb": "go", "n": _n(m.group("n"))}
    m = re.fullmatch(r"(?:the )?(?P<o>first|second|third|fourth|fifth) agent", t)
    if m:
        return {"verb": "go", "n": grammar.ORDINALS[m.group("o")]}
    for g in ("go to agent ", "switch to agent ", "jump to agent ", "agent "):
        if t.startswith(g) and t[len(g):].strip():
            return {"verb": "go", "name": t[len(g):].strip()}
    for g in grammar.GO:
        if t.startswith(g + " "):
            name = t[len(g) + 1:].strip()
            name = name[4:] if name.startswith("the ") else name
            name = name[:-6] if name.endswith(" agent") else name
            if name and name not in ("next agent", "agent"):
                return {"verb": "go", "name": name, "soft": True}
    if t.startswith("tell ") and len(t.split()) >= 3:
        return {"verb": "tell", "words": t.split()[1:]}
    for s in STOP:
        if t.startswith(s + " "):
            rest = t[len(s) + 1:].strip()
            if rest in HERE_WORDS:
                return {"verb": "stop", "here": True}
            tgt = _target(rest)
            return {"verb": "stop", **tgt} if tgt else None
    m = re.fullmatch(r"(?:slash|forward slash) (?:command )?(?P<c>[a-z ]+)", t)
    if m:
        c = m.group("c").replace(" ", "")
        best = difflib.get_close_matches(c, SLASH, n=1, cutoff=0.8)
        return {"verb": "slash", "command": best[0]} if best else {"verb": "slash", "command": "", "heard": c}
    return None


def terms() -> list[str]:
    """What a command take's recognition is also biased toward ([profiles.do] vocabulary)."""
    return ["allow", "allow always", "deny", "agent", "tell", "status", "stop", "slash compact", "slash clear",
            "Claude", "Codex", "Kiro", "Gemini"]


def groups() -> list[tuple[str, list[tuple[str, str]]]]:
    """What the agents' commands are, for "what can I say"."""
    return [("Agents", [
        ("allow · deny · allow always", "Shows the request in the pane you were in; yes answers it (elsewhere it asks which)"),
        ("allow 2 · deny claude", "One of several, by the number on the card or its agent, then yes"),
        ("agent 3 · go to agent kuwai", "An agent by the number the island shows, or by name"),
        ("tell codex run the tests again", "Typed into that agent's prompt and sent"),
        ("stop claude · stop agent", "Escape to that agent (asks first)"),
        ("status · what are agents doing", "Who needs you and who works"),
        ("slash compact · slash clear", "A slash command to the agent in front"),
    ])]


# ── the agents, and which one was meant ──────────────────────────────────────────


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", grammar.normalise(s))


def sound(s: str) -> str:
    """A rough phonetic key: how a misheard name still finds its agent ("cloud" for claude, "kawaii" for kuwai)."""
    t = re.sub(r"[^a-z]+", "", grammar.normalise(s))
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kw"), ("x", "ks"), ("c", "k"), ("q", "k"), ("z", "s"), ("y", "i")):
        t = t.replace(a, b)
    t = re.sub(r"[aeiou]+", "a", t)
    t = re.sub(r"(.)\1+", r"\1", t)
    return t[:-1] if len(t) > 3 and t.endswith("a") else t


def names(a: dict) -> list[str]:
    agent = str(a.get("agent") or "").lower()
    name = str(a.get("name") or "").lower()
    project = str(a.get("project") or "").lower()
    out = [name, agent, project]
    if project:
        out += [f"{project} {name}", f"{name} {project}", f"{name} in {project}", f"{name} on {project}"]
    out += list(SPOKEN.get(agent, ()))
    return [n for n in out if n]


def fit(heard: str, a: dict) -> float:
    n = _squash(heard)
    if not n:
        return 0.0
    best = 0.0
    for x in names(a):
        s = _squash(x)
        if not s:
            continue
        if s == n:
            return 1.0
        best = max(best, difflib.SequenceMatcher(None, n, s).ratio() * 0.95,
                   difflib.SequenceMatcher(None, sound(heard), sound(x)).ratio() * 0.9)
    words = grammar.normalise(heard).split()
    tw = [w for w in grammar.normalise(str(a.get("title") or "")).split() if len(w) > 2]
    if words and tw and all(any(w == x or difflib.SequenceMatcher(None, w, x).ratio() >= 0.85 for x in tw) for w in words):
        best = max(best, 0.88)
    return best


def pick(heard: str, agents: list[dict]) -> tuple[list[dict], float]:
    """(the agents a spoken name fits, the best fit): one when it fits one clearly, several
    when two or more fit about as well, none when nothing fits."""
    scored = sorted(((fit(heard, a), a) for a in agents), key=lambda x: (-x[0], x[1].get("n") or 99))
    scored = [x for x in scored if x[0] >= MATCH]
    if not scored:
        return [], 0.0
    top = scored[0][0]
    return [a for s, a in scored if s >= top - MARGIN][:5], top


def who(a: dict) -> str:
    name = str(a.get("name") or "Agent")
    project = str(a.get("project") or "")
    if project:
        return f"{name} · {project}"
    title = str(a.get("title") or "")
    return f"{name} · {title[:22]}" if title and title.lower() != name.lower() else name


def ask_line(a: dict) -> str:
    k = a.get("ask") or {}
    tool, what = str(k.get("tool") or ""), str(k.get("what") or "")
    if tool and not re.match(r"^[A-Za-z][\w ]{0,20}:\s", what):
        what = f"{tool}: {what}"
    return re.sub(r"\s+", " ", what).strip()


def clip(s: str, n: int = SAY_MAX) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def destructive(a: dict) -> bool:
    k = a.get("ask") or {}
    return bool(DESTROYS.search(str(k.get("what") or "")))


def pending(agents: list[dict]) -> list[dict]:
    """The asks waiting for an answer, the one that has waited longest first: the order the island numbers them."""
    out = [a for a in agents if isinstance(a.get("ask"), dict) and a["ask"].get("id")]
    return sorted(out, key=lambda a: (a.get("since") or 0, a.get("n") or 99, str(a.get("key"))))


def in_window(agents: list[dict], win: dict) -> list[dict]:
    """The agents running in the window Do was pressed over: a kitty's panes by its process,
    T3 Code's threads when it is T3 Code."""
    pid = win.get("pid") or 0
    cls = str(win.get("class") or "").lower()
    if "t3code" in cls.replace(".", "").replace("-", "") or cls == "com.t3tools.t3code":
        return [a for a in agents if a.get("src") == "t3"]
    return [a for a in agents if a.get("src") == "kitty" and pid and a.get("pid") == pid]


def the_ask(agents: list[dict], win: dict, focus: str = "") -> tuple[dict | None, list[dict]]:
    """(the ask "allow" means, every pending ask): the one in the kitty pane that had focus when
    Do went down (`focus`, its key), else none: anything else is chosen from a numbered card."""
    asks = pending(agents)
    here = [a for a in asks if focus and a.get("src") == "kitty" and a.get("key") == focus]
    return (here[0] if len(here) == 1 else None), asks


def shown(a: dict) -> str:
    return f"{who(a)} · {ask_line(a)}"


def whole(a: dict) -> bool:
    """The ask fits on the island as it is, and says what it does (an edit shows only a path)."""
    tool = str((a.get("ask") or {}).get("tool") or "").lower().replace(" ", "")
    return len(shown(a)) <= SHOWN and tool not in EDITS


def preview(agents: list[dict] | None, win: dict, focus: str = "") -> dict:
    """What the island shows while Do is held: the approval "allow" would answer, or how many wait."""
    if not agents:
        return {}
    one, asks = the_ask(agents, win, focus)
    if one:
        return {"ask": clip(shown(one), SHOWN), "asks": len(asks)}
    if asks:
        return {"ask": f"{len(asks)} waiting · say allow to choose", "asks": len(asks)}
    return {}


# ── the router's side ────────────────────────────────────────────────────────────


def snapshot(d: Path) -> list[dict] | None:
    """The agents as they are now, kept with the command take (taken at key-down)."""
    try:
        (d / "agents.pending").write_text("1")
    except OSError:
        pass
    agents = listing()
    try:
        if agents is not None:
            tmp = d / "agents.json.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"agents": agents}, f)
            os.replace(tmp, d / "agents.json")
        (d / "agents.pending").unlink()
    except OSError:
        pass
    return agents


def captured(rt: Path, take: str, wait_s: float = 2.0, sleep=time.sleep, clock=time.monotonic) -> list[dict] | None:
    """The agents captured at this take's key-down (waiting a moment for a capture still running)."""
    if not take:
        return None
    d = rt / "takes" / take
    end = clock() + wait_s
    while (d / "agents.pending").exists() and not (d / "agents.json").exists() and clock() < end:
        sleep(0.05)
    try:
        doc = json.loads((d / "agents.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    agents = doc.get("agents") if isinstance(doc, dict) else None
    return [a for a in agents if isinstance(a, dict)] if isinstance(agents, list) else None


def _original_tail(text: str, head_words: int) -> str:
    """The words after the first `head_words` spoken words, as heard (case and punctuation kept)."""
    toks = str(text or "").split()
    for i in range(len(toks) + 1):
        if len(grammar.normalise(" ".join(toks[:i])).split()) >= head_words:
            return " ".join(toks[i:]).strip()
    return ""


def _plan(kind: str, a: dict, verb: str, say: str, cls: str, **more) -> dict:
    return {"do": kind, "src": str(a.get("src") or ""), "key": str(a.get("key") or ""), "verb": verb, "say": say,
            "class": cls, **more}


def route(text: str, ctx: dict) -> dict | None:
    """The router's call: a receipt when the words are an agent command, None when they are not."""
    p = parse(text)
    if not p:
        return None
    do = ctx["do"]
    rt, ad, win, take = ctx["rt"], ctx["ad"], ctx["win"], ctx["take"]
    cls, heard, private = str(win.get("class") or ""), ctx["heard"], ctx["private"]
    v = p["verb"]
    if private and v in ("tell", "slash"):
        return do.emit("not", take, cls, rt=rt, verb=v, say="Not sent in private mode")
    snap = captured(rt, take)
    if p.get("soft"):
        if snap is None:
            return None
        choices, how = do.match_window(p["name"], ad.windows())
        if how == "app":
            return None
        hits, top = pick(p["name"], snap)
        if not hits or top < 0.85:
            return None
        return _go(hits, p, ctx)
    if v == "slash":
        return _slash(p, ctx, snap)
    if v == "answer":
        r = _on_card(p, ctx)
        if r is not None:
            return r
    if v in DECIDES and snap is None:
        verb = {"allow": "allow", "always": "allow_always", "deny": "deny"}.get(p.get("decision"), v)
        return do.emit("not", take, cls, rt=rt, verb=verb, say="Say it again")
    agents = snap if snap is not None else listing()
    if agents is None:
        return do.emit("not", take, cls, rt=rt, verb=v, say="No agents to reach")
    if v == "status":
        return _status(agents, ctx)
    if v == "answer":
        return _answer(p, agents, ctx)
    if v == "go":
        if p.get("n"):
            ranked = [a for a in agents if a.get("n")]
            hit = next((a for a in ranked if a.get("n") == p["n"]), None)
            if not hit:
                return do.emit("not", take, cls, rt=rt, verb="agent", say=f"There is no agent {p['n']}")
            return _go([hit], p, ctx)
        hits, _ = pick(p["name"], agents)
        if not hits:
            return do.emit("not", take, cls, rt=rt, verb="agent", heard=heard,
                           say=clip("No agent called " + p["name"]) if not private else "No agent by that name")
        return _go(hits, p, ctx)
    if v == "tell":
        return _tell(text, p, agents, ctx)
    if v == "stop":
        return _stop(p, agents, ctx)
    return None


def _go(hits: list[dict], p: dict, ctx: dict) -> dict:
    do, rt, take, cls = ctx["do"], ctx["rt"], ctx["take"], str(ctx["win"].get("class") or "")
    plans = [_plan("agent_go", a, "agent", clip("Go to " + who(a)), cls) for a in hits]
    if len(plans) > 1:
        return do.ask(rt, take, cls, "Which agent?", plans, ctx["heard"], [who(a) for a in hits], verb="agent")
    return do.act(plans[0], rt, ctx["ad"], take)


def _status(agents: list[dict], ctx: dict) -> dict:
    do, rt, take, cls = ctx["do"], ctx["rt"], ctx["take"], str(ctx["win"].get("class") or "")
    ranked = [a for a in agents if a.get("n")]
    needs = sum(1 for a in ranked if a.get("state") == "needs")
    working = sum(1 for a in ranked if a.get("state") == "working")
    stuck = sum(1 for a in ranked if a.get("state") in ("error", "limited"))
    parts = [f"{needs} need{'s' if needs == 1 else ''} you"] if needs else []
    parts += [f"{working} working"] if working else []
    parts += [f"{stuck} stopped"] if stuck else []
    say = " · ".join(parts) if parts else "No agent is working"
    lines = []
    for a in ranked[:5]:
        state = a.get("word") or {"working": "working", "needs": "needs you", "error": "failed",
                                  "limited": "at its limit"}.get(str(a.get("state")), str(a.get("state") or ""))
        lines.append(clip(f"{a['n']} {who(a)} · {state}".strip(" ·"), 60))
    if read_aloud():
        speak(". ".join([say] + [re.sub(r"^\d+ ", "", x).replace(" · ", ", ") for x in lines]))
    return do.emit("status", take, cls, rt=rt, verb="status", say=say, hint=lines)


def read_aloud() -> bool:
    if os.environ.get("SHUUSH_DO_READ_STATUS") == "1":
        return True
    conf = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype" / "postprocess.env"
    try:
        for line in conf.read_text(encoding="utf-8").splitlines():
            if re.fullmatch(r"\s*SHUUSH_DO_READ_STATUS\s*=\s*['\"]?1['\"]?\s*", line):
                return True
    except OSError:
        pass
    return False


def speak(words: str) -> None:
    for cmd in (["spd-say", "-w", "--"], ["espeak-ng", "--"], ["espeak", "--"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen([*cmd, words[:400]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                pass
            return


def _on_card(p: dict, ctx: dict) -> dict | None:
    """allow / allow always / deny said to the Allow card that was up when Do went down: its answer."""
    do, rt, card, at = ctx["do"], ctx["rt"], ctx.get("card") or "", ctx.get("at")
    up = do.pending_ask(rt, at)
    plans = (up or {}).get("plans") or []
    if not card or not up or str(up.get("id") or "") != card or len(plans) != 1 or plans[0].get("do") != "agent_answer":
        return None
    if p["decision"] == plans[0].get("decision"):
        return do.confirm(rt, ctx["ad"], ask_id=card, at=at)
    if p["decision"] != "deny":
        return None
    if do.dismiss(rt, quiet=True, ask_id=card, at=at).get("result") != "cancelled":
        return do.emit("not", ctx["take"], str(ctx["win"].get("class") or ""), rt=rt, verb="deny", say=do.CHANGED)
    plan = dict(plans[0], decision="deny", verb="deny", say=clip("Denied · " + str(plans[0].get("line") or "")))
    return act(plan, rt, ctx["ad"], ctx["take"], do=do)


def _answer(p: dict, agents: list[dict], ctx: dict) -> dict:
    do, rt, take, win = ctx["do"], ctx["rt"], ctx["take"], ctx["win"]
    cls, heard = str(win.get("class") or ""), ctx["heard"]
    decision = p["decision"]
    verb = {"allow": "allow", "always": "allow_always", "deny": "deny"}[decision]
    one, asks = the_ask(agents, win, ctx.get("focus") or "")
    if not asks:
        return do.emit("not", take, cls, rt=rt, verb=verb, say="Nothing to answer")
    if p.get("n"):
        return _which(decision, verb, asks, ctx)
    if p.get("name"):
        hits, _ = pick(p["name"], asks)
        if not hits:
            return do.emit("not", take, cls, rt=rt, verb=verb, heard=heard,
                           say=clip("No approval from " + p["name"]) if not ctx["private"] else "No approval by that name")
        if len(hits) > 1:
            return _which(decision, verb, hits, ctx)
        one = hits[0]
    elif one is None:
        return _which(decision, verb, asks, ctx)
    return _decide(one, decision, verb, ctx)


def _which(decision: str, verb: str, asks: list[dict], ctx: dict) -> dict:
    do, rt, take, cls = ctx["do"], ctx["rt"], ctx["take"], str(ctx["win"].get("class") or "")
    word = {"allow": "Allow", "always": "Allow always", "deny": "Deny"}[decision]
    plans = [dict(_answer_plan(a, decision, verb, cls), check=True) for a in asks[:5]]
    opts = [clip(shown(a), 60) for a in asks[:5]]
    return do.ask(rt, take, cls, f"{word} which?", plans, ctx["heard"], opts, verb=verb, voice=True)


def _answer_plan(a: dict, decision: str, verb: str, cls: str) -> dict:
    k = a.get("ask") or {}
    word = {"allow": "Allowed", "always": "Allowed always", "deny": "Denied"}[decision]
    return _plan("agent_answer", a, verb, clip(f"{word} · {ask_line(a)}"), cls, id=str(k.get("id") or ""),
                 decision=decision, destructive=destructive(a), line=ask_line(a), who=who(a), whole=whole(a))


def card_say(decision: str, destroys: bool) -> str:
    """The Allow card's question; the destructive check only adds why it matters."""
    word = "Allow always" if decision == "always" else "Allow"
    return f"{word}? · it can’t be undone" if destroys else f"{word}?"


def _decide(a: dict, decision: str, verb: str, ctx: dict) -> dict:
    do, rt, take, cls = ctx["do"], ctx["rt"], ctx["take"], str(ctx["win"].get("class") or "")
    k = a.get("ask") or {}
    if not k.get("readable"):
        return do.emit("not", take, cls, rt=rt, verb=verb, say="Can’t read it · go to it")
    if decision not in (k.get("can") or []):
        return do.emit("not", take, cls, rt=rt, verb=verb, say="No allow always here")
    if not whole(a):
        return do.emit("not", take, cls, rt=rt, verb=verb, say="Can’t read it all · go to it")
    plan = _answer_plan(a, decision, verb, cls)
    if decision == "deny":
        return do.act(plan, rt, ctx["ad"], take)
    return do.ask(rt, take, cls, card_say(decision, plan["destructive"]), [plan], ctx["heard"], verb=verb, voice=True,
                  what=shown(a))


def _tell(text: str, p: dict, agents: list[dict], ctx: dict) -> dict:
    do, rt, take, cls, heard = ctx["do"], ctx["rt"], ctx["take"], str(ctx["win"].get("class") or ""), ctx["heard"]
    words = p["words"]
    if len(words) >= 3 and words[0] == "agent" and _n(words[1]) is not None:
        hit = next((a for a in agents if a.get("n") == _n(words[1])), None)
        if not hit:
            return do.emit("not", take, cls, rt=rt, verb="tell", say=f"There is no agent {_n(words[1])}")
        hits, size = [hit], 2
    else:
        best = None
        for size in (1, 2, 3):
            if len(words) <= size:
                continue
            hits, top = pick(" ".join(words[:size]), agents)
            if not hits or top < 0.8:
                continue
            key = (round(top, 2), len(hits) == 1)
            if best is None or key >= best[0]:
                best = (key, hits, size)
        if best is None:
            return do.emit("not", take, cls, rt=rt, verb="tell", heard=heard, say="No agent by that name")
        _, hits, size = best
    if len(hits) > 1:
        return do.emit("not", take, cls, rt=rt, verb="tell", heard=heard,
                       say=f"Which {hits[0].get('name') or 'agent'}?",
                       options=[{"n": a.get("n") or i + 1, "say": who(a)} for i, a in enumerate(hits)])
    tail = _original_tail(text, 1 + size)
    tail = re.sub(r"^(?:to|that)\s+", "", tail, flags=re.IGNORECASE).strip()
    if not grammar.normalise(tail):
        return do.emit("not", take, cls, rt=rt, verb="tell", say="Say what to tell it")
    a = hits[0]
    if a.get("src") != "kitty":
        return do.emit("not", take, cls, rt=rt, verb="tell", say="Not for T3 Code yet")
    if a.get("ask"):
        return do.emit("not", take, cls, rt=rt, verb="tell", say=WHY["asking"])
    question = f"Tell {who(a)}?"
    if len(question) > SAY_MAX or len(tail) > SHOWN or not tail.isprintable():
        return do.emit("not", take, cls, rt=rt, verb="tell", say="Can't preview it all · go to it")
    plan = _plan("agent_tell", a, "tell", "Told " + who(a), cls, text=tail)
    return do.ask(rt, take, cls, question, [plan], verb="tell", voice=True, what=tail)


def _stop(p: dict, agents: list[dict], ctx: dict) -> dict:
    do, rt, take, win = ctx["do"], ctx["rt"], ctx["take"], ctx["win"]
    cls, heard = str(win.get("class") or ""), ctx["heard"]
    if p.get("here"):
        hits = [a for a in in_window(agents, win) if a.get("src") == "kitty"]
        if not hits:
            return do.emit("not", take, cls, rt=rt, verb="stop", say="No agent in this window")
    elif p.get("n"):
        hits = [a for a in agents if a.get("n") == p["n"]]
        if not hits:
            return do.emit("not", take, cls, rt=rt, verb="stop", say=f"There is no agent {p['n']}")
    else:
        hits, _ = pick(p["name"], agents)
        if not hits:
            return None
    plans = [_plan("agent_stop", a, "stop", clip("Stopped " + who(a)), cls) for a in hits[:5]]
    if len(plans) == 1:
        return do.ask(rt, take, cls, clip(f"Stop {who(hits[0])}?"), plans, heard, verb="stop", voice=True)
    return do.ask(rt, take, cls, "Stop which?", plans, heard, [who(a) for a in hits[:5]], verb="stop", voice=True)


def _slash(p: dict, ctx: dict, snap: list[dict] | None) -> dict:
    do, rt, take, win, ad = ctx["do"], ctx["rt"], ctx["take"], ctx["win"], ctx["ad"]
    cls = str(win.get("class") or "")
    c = p.get("command") or ""
    if not c:
        return do.emit("miss", take, cls, rt=rt, verb="miss", heard=ctx["heard"], near="slash compact")
    addr = str(win.get("address") or "")
    t3 = "t3code" in cls.lower().replace(".", "").replace("-", "")
    if not addr or not ad.valid(addr):
        return do.emit("not", take, cls, rt=rt, verb="slash", say="Not done · no window had focus")
    if not t3 and not (do.is_terminal(cls) and do.agent_in(win)):
        return do.emit("not", take, cls, rt=rt, verb="slash", say="No agent in this window")
    if snap and any(a.get("ask") for a in in_window(snap, win) if a.get("src") == "kitty"):
        return do.emit("not", take, cls, rt=rt, verb="slash", say="Not now · it’s asking")
    plan = {"do": "agent_slash", "verb": "slash", "command": c, "class": cls, "address": addr,
            "pid": win.get("pid"), "focus": ctx.get("focus")}
    return do.ask(rt, take, cls, f"Send /{c} to {do.friendly(cls) or 'this agent'}?", [plan],
                  verb="slash", voice=True)


# ── acting: kuwai does it, after checking the request is still the one heard ─────


WHY = {"changed": "Not done · it changed", "gone": "Not done · it’s gone", "unreadable": "Not done · can’t read it",
       "unsupported": "Not for this agent", "asking": "Not sent · it’s asking", "none": "No agents to reach",
       "away": "Not sent · the agent isn’t in front"}


def act(plan: dict, rt: Path, ad, take: str = "", do=None) -> dict | None:
    """A plan this module made, run through kuwai. None for a plan that is not this module's."""
    if do is None:
        import shuush_do as do
    kind = str(plan.get("do") or "")
    if not kind.startswith("agent_"):
        return None
    src, key, cls, verb = str(plan.get("src") or ""), str(plan.get("key") or ""), str(plan.get("class") or ""), str(plan.get("verb") or "")
    ref = f"{src}:{key}"
    if kind == "agent_answer":
        if plan.get("check"):
            plan = {k: v for k, v in plan.items() if k != "check"}
            if not plan.get("whole"):
                return do.emit("not", take, cls, rt=rt, verb=verb, ref=ref, say="Can’t read it all · go to it")
            if plan.get("decision") != "deny":
                return do.ask(rt, take, cls, card_say(str(plan.get("decision")), bool(plan.get("destructive"))), [plan],
                              verb=verb, voice=True, what=f"{plan.get('who') or ''} · {plan.get('line') or ''}".strip(" ·"))
        rid = str(plan.get("id") or "")
        ref += "#" + rid
        r = _cli(["answer", src, key, rid, str(plan.get("decision") or "")])
    elif kind == "agent_go":
        r = _cli(["go", src, key])
    elif kind == "agent_tell":
        text = plan.get("text")
        if not text:
            return do.emit("not", take, cls, rt=rt, verb=verb, ref=ref, say="Say what to tell it")
        r = _cli(["tell", src, key], stdin=text)
    elif kind == "agent_slash":
        c, addr = plan.get("command"), plan.get("address")
        win = next((w for w in ad.windows() if w.get("address") == addr), None)
        if (c not in SLASH or not win or ad.focused() != addr or win.get("pid") != plan.get("pid")
                or win.get("class") != cls or (do.is_terminal(cls) and not do.agent_in(win))
                or (plan.get("focus") and do.focus_of(win, do.kitty_focus(win) or "") != plan["focus"])):
            return do.emit("not", take, cls, rt=rt, verb=verb, say=do.CHANGED)
        agents = listing()
        if agents is None or any(a.get("ask") for a in in_window(agents, win)):
            return do.emit("not", take, cls, rt=rt, verb=verb, say=do.CHANGED)
        steps = [do.step([], "slash")] + [do.step([], ch) for ch in c] + [do.step([], "Return")]
        return do.act(do.keys_plan(win, f"/{c}", verb, steps), rt, ad, take)
    elif kind == "agent_stop":
        r = _cli(["stop", src, key])
    else:
        return do.emit("failed", take, cls, "unknown plan", rt=rt, verb=verb, say="Couldn’t do that")
    if r.get("ok"):
        return do.emit("did", take, cls, rt=rt, verb=verb, via=str(r.get("via") or ""), ref=ref, say=str(plan.get("say") or "Done"))
    why = str(r.get("why") or "failed")
    if why == "unsupported" and src == "t3" and kind in ("agent_tell", "agent_stop"):
        return do.emit("not", take, cls, rt=rt, verb=verb, ref=ref, why=why, say="Not for T3 Code yet")
    if why in WHY:
        return do.emit("not", take, cls, rt=rt, verb=verb, ref=ref, why=why, say=WHY[why])
    return do.emit("failed", take, cls, why, rt=rt, verb=verb, ref=ref, say="Couldn’t reach that agent")
