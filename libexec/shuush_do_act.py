#!/usr/bin/env python3
"""The F10 loop on kuwai act (SHUUSH_DO_ACT=1; off by default): words -> plan.v1 ->
`kuwai act apply` -> a receipt on the pill.

A grammar module of shuush_do's router (after the agents and editing, before the
desktop): `route(text, ctx)` claims only what shuush_act_words parses whole and
leaves the rest to today's grammar; `act(plan, ...)` answers its own cards.

    key-down   capture_origin(): `kuwai act state --origin` beside the take
               (origin.json, 0600), so "come back here" is where the owner was
    key-up     prepare(): a private `kuwai act serve` child starts while the words
               are still coming, and is asked for the catalog (principal owner-voice)
    words      shuush_act_words.parse (stage 0, then 1) -> a plan.v1 request
    execute    plan, then apply its id. `changed: true`: the plan it returns is applied
               once, never a third. An `ask` (a window, monitor or workspace fits several):
               a card with kuwai's candidates; a tap or F10 "one"/"two" plans the steps not
               yet run with that choice. An effect is never retried.
    receipt    do.json carries the plan's steps, each ticked as its check passed
    undo that  `kuwai act undo` of the last plan this key ran, while it is the newest
               thing done (a dictation since makes "undo that" today's scratch)

The kuwai binary: SHUUSH_KUWAI_BIN, else `kuwai` on PATH. Without one, or with no
answer from it, the words go to today's grammar as before.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_act_words as words  # noqa: E402

ENV = "SHUUSH_DO_ACT"
PRINCIPAL = "owner-voice"
ORIGIN_S = 1.5
CALL_S = {"catalog": 2.0, "plan": 3.0, "check": 3.0, "apply": 25.0, "undo": 8.0}
UNDO_FOR_S = 600
ADDR = re.compile(r"^0x[0-9a-f]{1,16}$")
PLAN_ID = re.compile(r"^[0-9a-f]{12}$")
ORIGIN_KEYS = ("monitor", "workspace", "workspace_n", "window", "at_ms", "rev")

_prepared: dict[str, "Client"] = {}


def enabled() -> bool:
    return os.environ.get(ENV, "") == "1"


def kuwai_bin() -> str:
    b = os.environ.get("SHUUSH_KUWAI_BIN") or shutil.which("kuwai") or ""
    return b if b and os.access(b, os.X_OK) else ""


class Client:
    """`kuwai act serve` over stdio: one JSON line a request, one line back, in order."""

    def __init__(self, binary: str):
        self.binary = binary
        self.proc: subprocess.Popen | None = None
        self.n = 0
        self.sent: dict[int, str] = {}
        self.got: dict[int, dict | None] = {}
        self.catalog_doc: dict | None = None
        self._catalog_id: int | None = None

    def start(self) -> bool:
        if self.proc is not None:
            return self.proc.poll() is None
        if not self.binary:
            return False
        try:
            self.proc = subprocess.Popen([self.binary, "act", "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        except OSError:
            self.proc = None
            return False
        return True

    def send(self, op: str, **kw) -> int | None:
        if not self.start() or self.proc is None or self.proc.stdin is None:
            return None
        self.n += 1
        line = json.dumps(dict(kw, op=op, id=self.n), separators=(",", ":")) + "\n"
        try:
            self.proc.stdin.write(line.encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            return None
        self.sent[self.n] = op
        return self.n

    def wait(self, rid: int | None, timeout: float) -> dict | None:
        if rid is None or self.proc is None or self.proc.stdout is None:
            return None
        end = time.monotonic() + timeout
        fd = self.proc.stdout.fileno()
        while rid not in self.got:
            left = end - time.monotonic()
            if left <= 0:
                self.close()
                return None
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            line = self.proc.stdout.readline()
            if not line:
                self.close()
                return None
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("id"), int):
                self.got[doc["id"]] = doc
        return self.got.pop(rid)

    def call(self, op: str, **kw) -> dict | None:
        return self.wait(self.send(op, **kw), CALL_S.get(op, 5.0))

    def ask_catalog(self) -> None:
        if self._catalog_id is None and self.catalog_doc is None:
            self._catalog_id = self.send("catalog", principal=PRINCIPAL, max_tier=1)

    def catalog(self) -> dict | None:
        if self.catalog_doc is None:
            self.ask_catalog()
            doc = self.wait(self._catalog_id, CALL_S["catalog"])
            self._catalog_id = None
            self.catalog_doc = doc if isinstance(doc, dict) and doc.get("ok") else None
        return self.catalog_doc

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        with contextlib.suppress(OSError, ValueError):
            if p.stdin:
                p.stdin.close()
        try:
            p.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                p.kill()
        with contextlib.suppress(OSError, ValueError):
            if p.stdout:
                p.stdout.close()


def prepare(take: str) -> None:
    """Key-up: start the executor child and ask for the catalog while the words still come."""
    if not enabled() or not take:
        return
    b = kuwai_bin()
    if not b:
        return
    c = Client(b)
    c.ask_catalog()
    for old in list(_prepared):
        _prepared.pop(old).close()
    _prepared[take] = c


def client_for(take: str) -> Client | None:
    c = _prepared.pop(take, None)
    if c is not None:
        return c
    b = kuwai_bin()
    return Client(b) if b else None


# ── origin at key-down ──────────────────────────────────────────────────────────


def _origin_now(run=None) -> tuple[dict | None, float]:
    t0 = time.monotonic()
    b = kuwai_bin()
    if run is not None:
        doc = run()
    elif not b:
        return None, 0.0
    else:
        try:
            p = subprocess.run([b, "act", "state", "--origin", "--principal", PRINCIPAL], capture_output=True,
                               text=True, timeout=ORIGIN_S, stdin=subprocess.DEVNULL)
            doc = json.loads(p.stdout or "null")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            doc = None
    ms = round((time.monotonic() - t0) * 1000, 1)
    o = doc.get("origin") if isinstance(doc, dict) and doc.get("ok") else None
    return (o if isinstance(o, dict) and isinstance(o.get("monitor"), str) else None), ms


def start_origin(run=None) -> "threading.Thread | None":
    """At key-down, in the background: the thread's `result` is (origin, ms)."""
    if not enabled():
        return None
    t = threading.Thread(target=lambda: setattr(t, "result", _origin_now(run)), daemon=True)
    t.result = (None, 0.0)
    t.start()
    return t


def keep_origin(t: "threading.Thread | None", d: Path, win: dict) -> None:
    """With the take: origin.json (0600): where kuwai says the owner was, how long it took to ask,
    and whether its window is the one shuush captured at key-down."""
    if t is None:
        return
    t.join(ORIGIN_S + 0.5)
    origin, ms = getattr(t, "result", (None, 0.0))
    if not origin:
        return
    doc = {"origin": {k: origin.get(k) for k in ORIGIN_KEYS if k in origin}, "ms": ms,
           "agrees": str(origin.get("window") or "") == str(win.get("address") or "")}
    with contextlib.suppress(OSError):
        fd = os.open(d / "origin.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc))


def origin_of(d: Path) -> dict | None:
    try:
        doc = json.loads((d / "origin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    o = doc.get("origin") if isinstance(doc, dict) else None
    if not isinstance(o, dict) or not isinstance(o.get("monitor"), str):
        return None
    if o.get("window") is not None and not ADDR.match(str(o["window"])):
        o = dict(o, window=None)
    return {k: o[k] for k in ORIGIN_KEYS if k in o}


# ── the receipt ─────────────────────────────────────────────────────────────────


def receipt_steps(plan: dict, result: dict | None = None) -> list[dict]:
    """The plan's steps for the pill: its fixed summary, ticked (True) once its check passed,
    False where it stopped, None not run."""
    recs = {}
    for r in (result or {}).get("steps") or []:
        if isinstance(r, dict) and isinstance(r.get("i"), int):
            recs[r["i"]] = r
    out = []
    for s in plan.get("steps") or [recs[i] for i in sorted(recs)]:
        r = recs.get(s.get("i"))
        out.append({"say": str(s.get("summary") or s.get("action") or "")[:80],
                    "ok": None if r is None else bool(r.get("ok"))})
    return out[:6]


def _say(steps: list[dict]) -> str:
    if len(steps) == 1:
        return steps[0]["say"]
    return f"Done · {len(steps)} steps"


def _err(doc: dict | None, fallback: str) -> str:
    if isinstance(doc, dict):
        e = doc.get("error")
        if isinstance(e, dict) and e.get("say"):
            return str(e["say"])[:80]
        if doc.get("say"):
            return str(doc["say"])[:80]
    return fallback


def _ask(doc: dict | None, req: dict) -> dict | None:
    """kuwai's question (result.v1 `status: "ask"`, or `stopped` on an ask mid-plan): `error.step`'s
    `field` (window, monitor, workspace) fits several `candidates`. Each choice is a fresh request: the
    steps not yet run, with that step bound to the candidate (kuwai's docs/ACT.md, "Ask")."""
    if not isinstance(doc, dict) or not isinstance(req, dict):
        return None
    e = doc.get("error") if isinstance(doc.get("error"), dict) else {}
    if e.get("code") != "ask" or doc.get("status") not in ("ask", "stopped"):
        return None
    steps = [dict(x, args=dict(x.get("args") or {})) for x in req.get("steps") or [] if isinstance(x, dict)]
    i = e.get("step")
    if not isinstance(i, int) or not 0 <= i < len(steps):
        return None
    first = i if doc.get("status") == "stopped" else 0
    choices = []
    for c in (e.get("candidates") or [])[:5]:
        if not isinstance(c, dict) or not isinstance(c.get("id"), (str, int)):
            continue
        rest = [dict(x, args=dict(x["args"])) for x in steps[first:]]
        st = rest[i - first]
        field = e.get("field")
        if field == "window" and isinstance(c["id"], str) and ADDR.match(c["id"]):
            if st["action"] == "app.focus_or_open":
                st.clear()
                st.update({"action": "window.focus", "args": {"window": c["id"]}})
            else:
                st["args"]["window"] = c["id"]
        elif field == "monitor" and isinstance(c["id"], str):
            st["args"]["monitor"] = c["id"]
        elif field == "workspace" and isinstance(c.get("monitor"), str):
            st["args"]["monitor"] = c["monitor"]
        else:
            continue
        choices.append((str(c.get("label") or c["id"])[:60], {"request": dict(req, steps=rest)}))
    if not choices:
        return None
    return {"say": str(e.get("say") or "Which one did you mean?")[:80], "choices": choices}


def last_path(rt: Path) -> Path:
    return rt / "do_act_last.json"


def _remember(rt: Path, plan_id: str, take: str) -> None:
    with contextlib.suppress(OSError):
        tmp = last_path(rt).with_name(f"do_act_last.json.{os.getpid()}")
        tmp.write_text(json.dumps({"plan_id": plan_id, "at_ms": int(time.time() * 1000), "take": take}))
        os.replace(tmp, last_path(rt))


def _last(rt: Path) -> dict | None:
    try:
        doc = json.loads(last_path(rt).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not PLAN_ID.match(str(doc.get("plan_id") or "")):
        return None
    at = int(doc.get("at_ms") or 0)
    if time.time() * 1000 - at > UNDO_FOR_S * 1000:
        return None
    cap = (rt / "current_capture").read_text().strip() if (rt / "current_capture").is_file() else ""
    if cap.isdigit() and int(cap) // 1_000_000 > at:
        return None
    return doc


# ── the router's module interface ───────────────────────────────────────────────


def _alts(d: Path) -> list[str]:
    """Stage 0's alternatives, if the recogniser wrote any beside heard.txt (voxtype writes none today)."""
    try:
        doc = json.loads((d / "heard.alts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [a for a in doc if isinstance(a, str)][:5] if isinstance(doc, list) else []


def _names(ad) -> dict[str, str]:
    try:
        import shuush_do_desktop as desktop
        return {e["name"]: e["id"].removesuffix(".desktop") for e in desktop._apps(ad)
                if isinstance(e, dict) and e.get("name") and e.get("id")}
    except Exception:
        return {}


def route(text: str, ctx: dict) -> dict | None:
    if not enabled():
        return None
    do, rt, take = ctx["do"], ctx["rt"], ctx["take"]
    d = rt / "takes" / take if take.isdigit() else None
    if words.is_undo(text):
        last = _last(rt)
        if not last:
            _drop(take)
            return None
        c = client_for(take)
        if c is None:
            return None
        try:
            return _undo(c, last, ctx)
        finally:
            c.close()
    c = client_for(take)
    if c is None:
        return None
    try:
        doc = c.catalog()
        cat = words.Catalog.from_doc(doc, _names(ctx["ad"]))
        if cat is None:
            return None
        p = words.parse(text, cat, alts=_alts(d) if d else [])
        if p is None:
            return None
        do.stage("act_parsed")
        req = p.request(origin_of(d) if d else None, ref=take)
        info = {"stage": p.stage, "n": len(p.steps), "repaired": p.repaired}
        return run(c, req, ctx, info)
    finally:
        c.close()


def _drop(take: str) -> None:
    c = _prepared.pop(take, None)
    if c is not None:
        c.close()


def _emit(ctx: dict, result: str, **kw) -> dict:
    do, win = ctx["do"], ctx["win"]
    return do.emit(result, ctx["take"], str(win.get("class") or ""), rt=ctx["rt"], via="kuwai-act", **kw)


def run(c: Client, req: dict, ctx: dict, info: dict | None = None) -> dict | None:
    """plan -> apply (-> the changed plan, once). None when kuwai never answered the plan."""
    do = ctx["do"]
    info = dict(info or {})
    plan = c.call("plan", request=req)
    do.stage("act_planned")
    if plan is None:
        return None
    a = _ask(plan, req)
    if a:
        return _card(a, ctx, info, [])
    if not plan.get("ok") or not PLAN_ID.match(str(plan.get("plan_id") or "")):
        return _emit(ctx, "not", verb="act", say=_err(plan, "Not done"), act_row=dict(info, ok=False, why="plan"))
    return _apply(c, plan, req, ctx, info)


def _apply(c: Client, plan: dict, req: dict, ctx: dict, info: dict, again: bool = True) -> dict:
    do = ctx["do"]
    steps = receipt_steps(plan)
    _emit(ctx, "hearing", verb="act", steps=steps)
    res = c.call("apply", plan_id=plan["plan_id"])
    do.stage("act_applied")
    if res is None:
        return _emit(ctx, "failed", why="no answer from kuwai act", verb="act", say="Couldn’t tell if that went through",
                     steps=steps, act_row=dict(info, ok=False, why="apply"))
    done = receipt_steps(plan, res)
    a = _ask(res, req)
    if a:
        return _card(a, ctx, info, done)
    if res.get("status") == "changed" or res.get("changed") is True:
        fresh = res.get("plan")
        if again and isinstance(fresh, dict) and PLAN_ID.match(str(fresh.get("plan_id") or "")):
            return _apply(c, dict(fresh, ok=True), req, ctx, dict(info, changed=True), again=False)
        return _emit(ctx, "not", verb="act", say="The desktop changed · nothing done", steps=steps,
                     act_row=dict(info, ok=False, why="changed"))
    status = str(res.get("status") or "")
    if res.get("ok") and status == "done":
        _remember(ctx["rt"], plan["plan_id"], ctx["take"])
        return _emit(ctx, "did", verb="act", say=_say(done), steps=done, ref=plan["plan_id"],
                     act_row=dict(info, ok=True))
    if any(x["ok"] for x in done):
        _remember(ctx["rt"], plan["plan_id"], ctx["take"])
    kind = "not" if status == "refused" else "failed"
    return _emit(ctx, kind, why=f"act {status or 'error'}", verb="act", say=_err(res, "Couldn’t do that"), steps=done,
                 ref=plan["plan_id"], act_row=dict(info, ok=False, why=status or "error"))


def _card(a: dict, ctx: dict, info: dict, done: list[dict]) -> dict:
    """kuwai's question as a card: a tap takes the first choice, F10 "one"/"two" another; what already ran
    (an ask mid-plan) is shown above it and is not run again."""
    do, win = ctx["do"], ctx["win"]
    cls = str(win.get("class") or "")
    plans = [dict(t, do="kuwai-act", cls=cls, info=info) for _, t in a["choices"]]
    what = words_done(done)
    return do.ask(ctx["rt"], ctx["take"], cls, a["say"], plans, ctx["heard"], [label for label, _ in a["choices"]],
                  verb="act", what=what)


def words_done(done: list[dict]) -> str:
    ran = [x["say"] for x in done if x.get("ok")]
    return ("Done: " + " · ".join(ran))[:80] if ran else ""


def _undo(c: Client, last: dict, ctx: dict) -> dict:
    res = c.call("undo", plan_id=last["plan_id"])
    with contextlib.suppress(OSError):
        last_path(ctx["rt"]).unlink()
    if res is None:
        return _emit(ctx, "failed", why="no answer from kuwai act", verb="act_undo", say="Couldn’t tell if that was undone")
    status = str(res.get("status") or "")
    if res.get("ok") and status == "undone":
        kept = res.get("kept") or []
        say = "Undone" + (" · new windows stay open" if kept else "")
        return _emit(ctx, "did", verb="act_undo", say=say, ref=last["plan_id"], act_row={"ok": True, "undo": True})
    return _emit(ctx, "not", verb="act_undo", say=_err(res, "Couldn’t undo all of that"), ref=last["plan_id"],
                 act_row={"ok": False, "undo": True, "why": status or "error"})


def act(plan: dict, rt: Path, ad, take: str = "", do=None) -> dict | None:
    """A card's choice: plan the fresh request kuwai's question led to, and apply it."""
    if plan.get("do") != "kuwai-act" or do is None:
        return None
    win = {"class": str(plan.get("cls") or "")}
    ctx = {"do": do, "rt": rt, "ad": ad, "win": win, "take": take, "heard": ""}
    req = plan.get("request")
    if not isinstance(req, dict) or not isinstance(req.get("steps"), list):
        return do.emit("not", take, win["class"], rt=rt, verb="act", say="Not done")
    c = client_for("")
    if c is None:
        return do.emit("failed", take, win["class"], "kuwai act is not here", rt=rt, verb="act", say="Couldn’t do that")
    try:
        r = run(c, dict(req, principal=PRINCIPAL), ctx, dict(plan.get("info") or {}, asked=True))
        return r or do.emit("failed", take, win["class"], "no answer from kuwai act", rt=rt, verb="act",
                            say="Couldn’t do that")
    finally:
        c.close()


def terms(ctx: dict | None = None) -> list[str]:
    return ["come back here", "where I was", "undo that"] if enabled() else []


def groups() -> list[tuple[str, list[tuple[str, str]]]]:
    if not enabled():
        return []
    return [("Chains", [("monitor 1 workspace 1, open Chrome and come back here", "Several steps, each checked"),
                        ("come back here", "Back to where you were when you pressed Do"),
                        ("undo that", "Put back what the last command changed")])]
