#!/usr/bin/env python3
"""The F10 gate on the owner's own commands: recognition, then the router, judged by kuwai act's check.

    python3 tests/eval/f10_owner.py [--set FILE] [--hear stored|daemon] [--check fake|live]
                                    [--latency N] [--json OUT] [--show]

The set: the owner's recordings (`shuush commands record`, $XDG_DATA_HOME/shuush/commands/set.jsonl)
when there are any, else tests/eval/f10_owner_seed.jsonl (synthetic, so this runs before they record).
Each row says what a prompt means (plan.v1 steps, "none" for chatter and negations, "undo").

Recognition: the words stored with each clip, or with --hear daemon the voxtype daemon's warm model
on the clip (asked only while it is idle; a busy daemon leaves the stored words).

Routers, on the same words:
  act       shuush_act_words (stages 0 and 1) -> plan.v1 -> check
  grammar   today's shuush_do.route on a fake desk shaped like the check's (SHUUSH_DO_ACT off)
  combined  what F10 does with SHUUSH_DO_ACT=1: act when it parses, else the grammar

A row is right when the router's effects are the ones its meaning resolves to (both through the
same check, so "monitor 1" and "the laptop screen" agree when they are the same screen), or, for
"none", when nothing is done. A false action is anything done that was not meant. --check live asks
the real kuwai's `check` (dry run: nothing is stored, nothing is applied) on the live desk; the
default is tests/fixtures/fake-kuwai in-process. Never `apply`.

Latency: the router's own time per row, and key-up -> checked-done through the whole route with the
fake executor (a `kuwai act serve` child started at key-up, as F10 does), plus an estimate of the real
path from measured numbers (words-ready from the owner's do.jsonl timings, counts only) and kuwai
act's budgets. No words are printed unless --show; no words are written to --json.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEED = HERE / "f10_owner_seed.jsonl"
FAKE = ROOT / "tests" / "fixtures" / "fake-kuwai"
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(1, str(ROOT / "tests" / "commands"))

import desk as fake_desk  # noqa: E402
import shuush_act_words as words  # noqa: E402

WORDS_READY_MS = (279.0, 491.0)
APPLY_BUDGET_MS = {"nav": (50.0, 180.0), "launch": (350.0, 1500.0)}
SERVE_CALL_MS = (3.0, 15.0)


def pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    ys = sorted(xs)
    return float(ys[min(len(ys) - 1, max(0, int(round(q * (len(ys) - 1)))))])


def fake_module():
    loader = importlib.machinery.SourceFileLoader("fake_kuwai", str(FAKE))
    spec = importlib.util.spec_from_loader("fake_kuwai", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeCheck:
    """The fake executor in-process: check resolves, nothing is stored."""

    def __init__(self):
        self.k = fake_module()
        self.origin = dict(self.k.ORIGIN)
        self.windows = {a: cls for a, (cls, _) in self.k.WINDOWS.items()}
        self.monitors = [m["name"] for m in self.k.MONITORS]
        self.apps = dict(self.k.APPS)

    def catalog(self) -> dict:
        return self.k.catalog("owner-voice")

    def check(self, steps: list[dict]) -> dict:
        try:
            p = self.k.make_plan({"v": 1, "principal": "owner-voice", "steps": steps, "origin": self.origin})
        except self.k.Refused as e:
            return {"ok": False, "error": {"code": e.code}}
        return dict(p, ok=True)

    def close(self):
        pass


class LiveCheck:
    """The real kuwai's `check` over `kuwai act serve` (read only: check stores nothing; no plan, no apply)."""

    def __init__(self, binary: str):
        self.p = subprocess.Popen([binary, "act", "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)
        self.n = 0
        st = self._call({"op": "state", "origin": True})
        self.origin = (st or {}).get("origin") or {}
        desk = self._call({"op": "state", "principal": "owner-voice"}) or {}
        self.windows = {c.get("address"): c.get("class") for c in desk.get("clients") or [] if isinstance(c, dict)}
        self.monitors = [m.get("name") for m in desk.get("monitors") or [] if isinstance(m, dict)]
        self.apps = {}

    def _call(self, req: dict) -> dict | None:
        self.n += 1
        if req.get("op") not in ("state", "catalog", "check"):
            raise RuntimeError("the live check only reads")
        self.p.stdin.write(json.dumps(dict(req, id=self.n)) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        try:
            return json.loads(line)
        except ValueError:
            return None

    def catalog(self) -> dict:
        return self._call({"op": "catalog", "principal": "owner-voice", "max_tier": 1}) or {}

    def check(self, steps: list[dict]) -> dict:
        req = {"v": 1, "principal": "owner-voice", "steps": steps}
        if self.origin.get("monitor"):
            req["origin"] = {k: self.origin.get(k) for k in ("monitor", "workspace", "workspace_n", "window", "at_ms", "rev")}
        return self._call({"op": "check", "request": req}) or {"ok": False}

    def close(self):
        with contextlib.suppress(OSError):
            self.p.stdin.close()
        self.p.wait(timeout=5)


def canon(checked: dict, origin_window: str) -> list[tuple] | None:
    """A checked plan as comparable effects; None when the check refused it."""
    if not checked.get("ok"):
        return None
    out = []
    for s in checked.get("steps") or []:
        a, r, args = s["action"], s.get("resolved") or {}, s.get("args") or {}
        win = r.get("window")
        win = "origin" if win == origin_window else win
        if a == "workspace.go":
            out.append(("ws", r.get("monitor"), r.get("workspace", r.get("n"))))
        elif a == "monitor.focus":
            out.append(("mon", r.get("monitor")))
        elif a in ("app.open", "app.focus_or_open"):
            out.append(("open" if a == "app.open" else "bring", args.get("app")))
        elif a == "window.focus":
            out.append(("focus", win))
        elif a == "window.move_to_workspace":
            out.append(("move_ws", win, r.get("workspace", r.get("n")), r.get("monitor")))
        elif a == "window.move_to_monitor":
            out.append(("move_mon", win, r.get("monitor")))
        elif a in ("window.fullscreen", "window.float"):
            out.append((a.split(".")[1], win, r.get("state", args.get("state"))))
        elif a == "window.center":
            out.append(("center", win))
        elif a.startswith("panel."):
            out.append((a, args.get("panel"), args.get("page")))
        elif a == "volume.set":
            out.append(("vol", args.get("level")))
        elif a == "volume.step":
            out.append(("vol_step", 1 if int(args.get("delta") or 0) > 0 else -1))
        elif a == "volume.mute":
            out.append(("mute", args.get("state")))
        elif a == "media.control":
            out.append(("media", args.get("command")))
        else:
            out.append((a,))
    return out


# ── today's grammar on a desk shaped like the check's ───────────────────────────


class OldDesk(fake_desk.Desk):
    def __init__(self, chk):
        super().__init__(kuwai=True, focus="0xa1")
        self.chk = chk
        apps = getattr(chk, "apps", {}) or {}
        self._apps = [{"id": f"{i}.desktop", "name": n, "generic": "", "keywords": [], "exec": "", "terminal": False,
                       "hidden": False, "categories": "System;TerminalEmulator;" if i == "kitty" else ""}
                      for i, n in apps.items()]
        wins = getattr(chk, "windows", {}) or {}
        self.wins = [{"address": a, "class": c, "title": c, "pid": 10 + i, "workspace": "2", "x": 900 * i, "y": 0}
                     for i, (a, c) in enumerate(wins.items())] or self.wins
        self.focus_on = chk.origin.get("window") or self.wins[0]["address"]

    def apps(self):
        return [dict(a) for a in self._apps] or super().apps()

    def monitors(self):
        mons = getattr(self.chk, "monitors", None) or ["eDP-1", "DP-3"]
        out = []
        for i, name in enumerate(mons):
            out.append({"name": name, "x": 1920 * i, "y": 0, "focused": name == self.chk.origin.get("monitor"),
                        "workspace": 1, "make": "", "model": "", "area": (i + 1) * 100})
        return out

    def op(self, op, plan):
        if op == "workspace_monitor":
            self.done.append(f"op:workspace_monitor:{plan['name']}:{plan['n']}")
            return True
        return super().op(op, plan)


BINDS = {"fullscreen": ("fullscreen", "origin", "on"), "mute": ("mute", "on"), "float / tile": ("float", "origin", "on"),
         "centre column": ("center", "origin"), "volume up": ("vol_step", 1), "volume down": ("vol_step", -1),
         "previous workspace": ("workspace.back",), "next track": ("media", "next"), "previous track": ("media", "previous"),
         "play / pause": ("media", "pause"), "lock screen": ("session.lock",), "clipboard": ("panel.open", "clipboard", None)}


def old_effects(done: list[str], desk: OldDesk) -> list[tuple]:
    focused = desk.chk.origin.get("monitor") or "DP-3"
    out = []
    for d in done:
        kind, _, rest = d.partition(":")
        if kind == "workspace":
            out.append(("ws", focused, int(rest)))
        elif d.startswith("op:workspace_monitor:"):
            name, n = rest.split(":", 1)[1].rsplit(":", 1)
            out.append(("ws", name, int(n)))
        elif d.startswith("op:focus_monitor:"):
            out.append(("mon", rest.split(":", 1)[1]))
        elif d.startswith("op:move_workspace_monitor:"):
            name, n = rest.split(":", 1)[1].rsplit(":", 1)
            out.append(("move_ws", "origin", int(n), name))
        elif d.startswith("op:move_workspace:"):
            out.append(("move_ws", "origin", int(rest.split(":", 1)[1]), focused))
        elif d.startswith("op:move_monitor:"):
            out.append(("move_mon", "origin", rest.split(":", 1)[1]))
        elif d.startswith("op:centre"):
            out.append(("center", "origin"))
        elif kind == "launch":
            out.append(("open", rest.removesuffix(".desktop")))
        elif kind == "focus":
            out.append(("focus", "origin" if rest == desk.chk.origin.get("window") else rest))
        elif d.startswith("ipc:island open "):
            out.append(("panel.open", rest.split(" ")[2], None))
        elif d.startswith("ipc:island settings"):
            out.append(("panel.open", "settings", None))
        elif d == "ipc:island close":
            out.append(("panel.close", None, None))
        elif d.startswith("ipc:apps open "):
            out.append(("open", rest.split(" ", 2)[2]))
        elif d == "ipc:lock lock":
            out.append(("session.lock",))
        elif d.startswith("cmd:playerctl "):
            out.append(("media", rest.split(" ")[-1]))
        elif d.startswith("cmd:wpctl set-volume") and rest.endswith("%"):
            v = rest.split(" ")[-1]
            out.append(("vol_step", 1 if v.endswith("+") else -1) if v[-2] in "+-" else ("vol", int(v.rstrip("%"))))
        elif kind == "bind":
            text = rest.strip().lower()
            if text in BINDS:
                out.append(BINDS[text])
            elif text.startswith(("move window to workspace ", "send window to workspace ")):
                n = int("".join(ch for ch in text.split("workspace ")[1] if ch.isdigit()) or 0)
                out.append(("move_ws", "origin", n, focused))
            else:
                out.append(("bind", text))
        else:
            out.append(("other", kind))
    return out


def same(got: list[tuple], want: list[tuple], desk_windows: dict) -> bool:
    """Effects match; "bring up X" is matched by focusing X's window or opening X."""
    if len(got) != len(want):
        return False
    for g, w in zip(got, want):
        if g == w:
            continue
        if w[0] == "bring":
            app = w[1]
            if g == ("open", app) or (g[0] == "focus" and desk_windows.get(g[1]) == app):
                continue
            if g[0] == "focus" and g[1] == "origin" and desk_windows.get(next(iter(desk_windows), "")) == app:
                continue
        if w[0] == "focus" and g[0] == "focus":
            continue
        return False
    return True


# ── the run ─────────────────────────────────────────────────────────────────────


def load_set(path: str | None) -> tuple[list[dict], str]:
    if path:
        p = Path(path)
    else:
        own = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "shuush" / "commands" / "set.jsonl"
        p = own if own.is_file() and own.stat().st_size else SEED
    rows = [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return rows, ("owner" if p != SEED and not all(r.get("synthetic") for r in rows) else "synthetic")


def hear(rows: list[dict], how: str, base: Path) -> None:
    if how != "daemon":
        return
    import shuush_commands as cmds
    for r in rows:
        if r.get("audio"):
            h = cmds.hear(base / r["audio"])
            if h:
                r["heard"], r["heard_via"] = h, "daemon-now"


def run(rows: list[dict], chk, show: bool = False) -> dict:
    cat = words.Catalog.from_doc(chk.catalog(), {v: k for k, v in getattr(chk, "apps", {}).items()})
    ow = chk.origin.get("window") or ""
    wins = {("origin" if a == ow else a): c for a, c in (getattr(chk, "windows", {}) or {}).items()}
    tally = {r: {"single": [0, 0], "multi": [0, 0], "none": [0, 0], "undo": [0, 0]} for r in ("act", "grammar", "combined")}
    false = {r: {"total": 0, "above_navigation": 0} for r in tally}
    stages = {"s0": 0, "s1": 0, "repaired": 0}
    route_ms: list[float] = []
    unheard = unjudged = 0
    with tempfile.TemporaryDirectory(prefix="f10own.") as td, patch.dict(os.environ, {
            "HOME": td, "XDG_CONFIG_HOME": td + "/c", "XDG_STATE_HOME": td + "/s", "XDG_RUNTIME_DIR": td + "/r",
            "SHUUSH_AGENTS_BIN": "/bin/false", "SHUUSH_DO_ACT": "0"}):
        import shuush_do as do
        rt = Path(td) / "r" / "voxtype"
        (rt / "takes" / "1000").mkdir(parents=True)
        for r in rows:
            text = r.get("heard")
            cat_name = r.get("category", "single")
            if not isinstance(text, str):
                unheard += 1
                continue
            exp = r.get("expect")
            if isinstance(exp, dict):
                want = canon(chk.check(exp["steps"]), ow)
                if want is None:
                    unjudged += 1
                    continue
            else:
                want = exp
            t0 = time.perf_counter()
            undo = words.is_undo(text)
            p = None if undo else words.parse(text, cat, alias={})
            got_act = None
            above = False
            if undo:
                got_act = "undo"
            elif p is not None:
                checked = chk.check(p.steps)
                above = bool(checked.get("ok")) and int(checked.get("tier") or 0) >= 2
                got_act = canon(checked, ow) or "refused"
                stages[p.stage] += 1
                stages["repaired"] += int(p.repaired)
            route_ms.append((time.perf_counter() - t0) * 1000)

            ad = OldDesk(chk)
            res = do.route(text, ad.active(), rt, ad, take="1000")
            do.dismiss(rt, quiet=True)
            got_old = old_effects(ad.done + ad.kuwai.done, ad)

            def right(got) -> bool:
                if want == "none":
                    return got in (None, [], "refused")
                if want == "undo":
                    return got == "undo"
                return isinstance(got, list) and isinstance(want, list) and same(got, want, wins)

            def acted(got) -> bool:
                return got not in (None, [], "refused")

            combined = got_act if got_act is not None else got_old
            for name, got in (("act", got_act), ("grammar", got_old), ("combined", combined)):
                ok = right(got)
                tally[name][cat_name][0] += int(ok)
                tally[name][cat_name][1] += 1
                if not ok and acted(got):
                    false[name]["total"] += 1
                    false[name]["above_navigation"] += int(above and name != "grammar")
            if show and not right(combined):
                print(f"  {r['id']:>5} {cat_name:<6} {text!r}\n        meant {want}\n        act {got_act} · grammar {got_old}"
                      f" ({res.get('result')})")
    def rate(t, cats):
        ok = sum(t[c][0] for c in cats)
        n = sum(t[c][1] for c in cats)
        return {"right": ok, "of": n, "pct": round(100.0 * ok / n, 1) if n else None}
    out = {}
    for name, t in tally.items():
        out[name] = {"single": rate(t, ["single"]), "multi": rate(t, ["multi"]), "none": rate(t, ["none"]),
                     "undo": rate(t, ["undo"]), "overall": rate(t, ["single", "multi", "none", "undo"]),
                     "false_actions": false[name]}
    return {"routers": out, "stages": stages, "unheard": unheard, "unjudged": unjudged,
            "router_ms": {"p50": round(pct(route_ms, 0.5), 2), "p95": round(pct(route_ms, 0.95), 2)}}


def latency(rows: list[dict], n: int) -> dict:
    """Key-up -> checked-done through shuush_do.route with the fake executor child started at key-up."""
    picked = [r for r in rows if isinstance(r.get("expect"), dict) and isinstance(r.get("heard"), str)][:n]
    took: list[float] = []
    with tempfile.TemporaryDirectory(prefix="f10lat.") as td, patch.dict(os.environ, {
            "HOME": td, "XDG_CONFIG_HOME": td + "/c", "XDG_STATE_HOME": td + "/s", "XDG_RUNTIME_DIR": td + "/r",
            "SHUUSH_AGENTS_BIN": "/bin/false", "SHUUSH_DO_ACT": "1", "SHUUSH_KUWAI_BIN": str(FAKE),
            "FAKE_KUWAI_DIR": td + "/k", "FAKE_KUWAI_MODE": "ok"}):
        import shuush_do as do
        import shuush_do_act as da
        rt = Path(td) / "r" / "voxtype"
        for i, r in enumerate(picked):
            take = str(1000 + i)
            (rt / "takes" / take).mkdir(parents=True)
            ad = fake_desk.Desk()
            t0 = time.perf_counter()
            da.prepare(take)
            time.sleep(0.12)
            t1 = time.perf_counter()
            res = do.route(r["heard"], ad.active(), rt, ad, take=take)
            if res.get("verb") == "act":
                took.append((time.perf_counter() - t1) * 1000)
            del t0
    nav50, nav95 = APPLY_BUDGET_MS["nav"]
    w50, w95 = owner_words_ready()
    over50, over95 = pct(took, 0.5), pct(took, 0.95)
    return {
        "fake_route_ms": {"n": len(took), "p50": round(over50, 1), "p95": round(over95, 1),
                          "note": "key-up after the words are ready -> receipt: parse, catalog, plan and apply over the fake serve child"},
        "words_ready_ms": {"p50": w50, "p95": w95},
        "estimate_one_nav_step_ms": {"p50": round(w50 + 2 * SERVE_CALL_MS[0] + nav50, 0),
                                     "p95": round(w95 + 2 * SERVE_CALL_MS[1] + nav95, 0)},
        "estimate_three_nav_steps_ms": {"p50": round(w50 + 2 * SERVE_CALL_MS[0] + 3 * nav50, 0),
                                        "p95": round(w95 + 2 * SERVE_CALL_MS[1] + 3 * nav95, 0)},
        "estimate_with_app_launch_ms": {"p50": round(w50 + 2 * SERVE_CALL_MS[0] + 2 * nav50 + APPLY_BUDGET_MS["launch"][0], 0),
                                        "p95": round(w95 + 2 * SERVE_CALL_MS[1] + 2 * nav95 + APPLY_BUDGET_MS["launch"][1], 0)},
        "sources": "words: the owner's done commands in do.jsonl timing_ms (else the 2026-12-15 audit's 279/491); "
                   "plan and apply calls: kuwai act's check in a warm serve child, 2.3/15 ms measured on the live desk "
                   "(--check live); per step: "
                   "kuwai act's budgets (navigation 50/180, app launch 350/1500), not yet measured on this desk",
    }


def owner_words_ready() -> tuple[float, float]:
    """words_ready of the owner's commands that were done, from do.jsonl (timings only; it holds no words)."""
    p = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "shuush" / "do.jsonl"
    xs = []
    with contextlib.suppress(OSError):
        for ln in p.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                row = json.loads(ln)
                t = row.get("timing_ms") or {}
                if "words_ready" in t and row.get("result") == "did":
                    xs.append(float(t["words_ready"]))
    if len(xs) >= 10:
        return round(pct(xs, 0.5), 1), round(pct(xs, 0.95), 1)
    return WORDS_READY_MS


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set")
    ap.add_argument("--hear", choices=("stored", "daemon"), default="stored")
    ap.add_argument("--check", choices=("fake", "live"), default="fake")
    ap.add_argument("--latency", type=int, default=30, help="rows timed end to end with the fake executor (0: none)")
    ap.add_argument("--json")
    ap.add_argument("--show", action="store_true", help="print the rows F10 gets wrong, with their words")
    args = ap.parse_args(argv)
    rows, kind = load_set(args.set)
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "shuush" / "commands"
    hear(rows, args.hear, base)
    if args.check == "live":
        import shutil
        b = os.environ.get("SHUUSH_KUWAI_BIN") or shutil.which("kuwai")
        if not b:
            print("no kuwai here", file=sys.stderr)
            return 2
        chk = LiveCheck(b)
    else:
        chk = FakeCheck()
    try:
        rep = run(rows, chk, args.show)
    finally:
        chk.close()
    rep.update(set=kind, rows=len(rows), check=args.check)
    if args.latency:
        rep["latency"] = latency(rows, args.latency)
    print(f"{kind} set, {len(rows)} rows, check: {args.check}" + (f", {rep['unheard']} without words" if rep["unheard"] else "")
          + (f", {rep['unjudged']} set aside (what they mean can't be done on this desk)" if rep["unjudged"] else ""))
    for name, r in rep["routers"].items():
        cells = "  ".join(f"{k} {v['right']}/{v['of']} ({v['pct']}%)" for k, v in r.items() if k != "false_actions" and v["of"])
        fa = r["false_actions"]
        print(f"  {name:<9} {cells}  false actions {fa['total']} (above navigation {fa['above_navigation']})")
    print(f"  act stages: {rep['stages']}  router {rep['router_ms']['p50']}/{rep['router_ms']['p95']} ms (p50/p95)")
    if "latency" in rep:
        lat = rep["latency"]
        print(f"  key-up → checked-done with fakes (after the words): {lat['fake_route_ms']['p50']}/{lat['fake_route_ms']['p95']} ms "
              f"(n={lat['fake_route_ms']['n']})")
        for k in ("estimate_one_nav_step_ms", "estimate_three_nav_steps_ms", "estimate_with_app_launch_ms"):
            print(f"  real path, {k.removeprefix('estimate_').removesuffix('_ms').replace('_', ' ')}: "
                  f"~{lat[k]['p50']:.0f}/{lat[k]['p95']:.0f} ms (p50/p95, estimate)")
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
