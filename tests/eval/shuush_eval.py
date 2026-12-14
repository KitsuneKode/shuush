#!/usr/bin/env python3
"""Formatting and context evaluation for Shuush's cleanup.

Each case is one dictation with where it goes (app, window title, profile)
and what is around it (screen, the field's text around the cursor), the
words as heard, the text a careful typist would have typed, and checks
that decide pass or fail without a model:

    {"id": "num-03", "cat": "numbers", "mode": "default",
     "app": {"class": "zen", "title": "Inbox - Gmail"},
     "ctx": {"screen": "...", "draft": "...", "before_caret": "...",
             "field": {"before": "...", "after": "..."}},
     "raw": "it costs twenty five dollars",
     "expect": "It costs $25.",
     "must": ["$25"], "must_not": ["twenty"], "src": "history|synthetic"}

`must` strings must all be in the output, `must_not` none of them (both
case-sensitive; a string starting "re:" is a regular expression).

    shuush_eval.py run   [--live] [--root DIR] [--cases F] [--only X] [--out F]
    shuush_eval.py score RESULTS [--judge] [--max-calls N]
    shuush_eval.py compare BEFORE AFTER
    shuush_eval.py bench [--root DIR] [--cases F]     pre-model path, p50/p90 ms

`run` pipes each case through the real libexec/voxtype-postprocess.sh in a
sandbox: a fake take directory carries the window and the screen context,
the field text sits where the input method writes it, and wl-paste,
hyprctl and notifications are stubs. Without --live no provider is asked
(what is typed when no model answers). With --live the owner's providers
from ~/.config/voxtype/postprocess.env and secrets.env answer, one call a
case; the vocabulary is the repo's (tests/eval/vocabulary.txt) so a run
does not depend on what was learned since. Every model call is appended
to results/calls.log; --max-calls stops a run before it passes the budget.

The cases come from the owner's history and stay on this machine:
tests/eval/cases.local.jsonl (gitignored), else
$XDG_STATE_HOME/shuush/eval/cases.jsonl. tests/eval/cases.example.jsonl is
a small synthetic set the unit tests use. The default is the 64-case
accuracy-synthetic.jsonl corpus. Use --cases explicitly for material you select.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "libexec"))
from shuush_bench import cleanup_summary, score_cleanup  # noqa: E402
RESULTS = HERE / "results"
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
LIVE_CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"


def default_cases() -> Path:
    return HERE / "accuracy-synthetic.jsonl"


def load_cases(path: Path, only: str = "") -> list[dict]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        c = json.loads(line)
        if only and not (c["id"] == only or c["cat"] == only or c["id"].startswith(only)):
            continue
        cases.append(c)
    return cases


# ── Checks ───────────────────────────────────────────────────────────────


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _has(out: str, needle: str) -> bool:
    if needle.startswith("re:"):
        return re.search(needle[3:], out) is not None
    return needle in out


def check(case: dict, out: str) -> dict:
    """Deterministic verdict for one output."""
    missing = [m for m in case.get("must", []) if not _has(out, m)]
    present = [m for m in case.get("must_not", []) if _has(out, m)]
    exp = case.get("expect", "")
    exact = _norm(out) == _norm(exp)
    ow, ew = _norm(out).lower().split(), _norm(exp).lower().split()
    sim = difflib.SequenceMatcher(a=ew, b=ow, autojunk=False).ratio() if ew or ow else 1.0
    return {
        "pass": not missing and not present,
        "exact": exact,
        "sim": round(sim, 3),
        "missing": missing,
        "present": present,
    }


# ── Sandbox ──────────────────────────────────────────────────────────────

SHIMS = ("wl-paste", "wl-copy", "hyprctl", "niri", "swaymsg", "notify-send", "kitten", "pw-play", "paplay")


def make_sandbox(live: bool, root: Path) -> Path:
    box = Path(tempfile.mkdtemp(prefix="shuush-eval."))
    (box / "shim").mkdir()
    for c in SHIMS:
        p = box / "shim" / c
        p.write_text("#!/bin/sh\nexit 1\n")
        p.chmod(0o755)
    conf = box / "config/voxtype"
    conf.mkdir(parents=True)
    env_lines = []
    if live and (LIVE_CONF / "postprocess.env").is_file():
        for line in (LIVE_CONF / "postprocess.env").read_text(encoding="utf-8").splitlines():
            # The sandbox decides what context and delivery mean here.
            if re.match(r"\s*(PP_DELIVERY|PP_IME|PP_KEEP_ON_CLIPBOARD|PP_SPEAKER_BIO|PP_STYLE)", line):
                continue
            env_lines.append(line)
    if not live:
        env_lines.append('PP_ORDER="offline"')
    env_lines += ["PP_APP_CONTEXT=1", "PP_SCREEN_CONTEXT=1", "PP_CLIPBOARD_CONTEXT=1",
                  "PP_PRIVATE_GUARD=1", "PP_KEEP_ON_CLIPBOARD=0"]
    (conf / "postprocess.env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    if live and (LIVE_CONF / "secrets.env").is_file():
        (conf / "secrets.env").symlink_to(LIVE_CONF / "secrets.env")
    shutil.copy(HERE / "vocabulary.txt", conf / "vocabulary.txt")
    shutil.copy(REPO / "tests/fixtures/corrections.tsv", conf / "corrections.tsv")
    (conf / "snippets").write_text("", encoding="utf-8")
    styles = HERE / "styles.toml"
    if styles.is_file():
        shutil.copy(styles, conf / "styles.toml")
    for d in ("rt", "state", "cache"):
        (box / d).mkdir()
    return box


def case_env(box: Path, root: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k in ("HOME", "USER", "LANG", "LC_ALL", "TERM", "SHELL", "TZ")}
    env.update({
        "PATH": f"{box / 'shim'}:/usr/local/bin:/usr/bin:/bin",
        "XDG_CONFIG_HOME": str(box / "config"),
        "XDG_RUNTIME_DIR": str(box / "rt"),
        "XDG_STATE_HOME": str(box / "state"),
        "XDG_CACHE_HOME": str(box / "cache"),
        "SHUUSH_VOXTYPE_BIN": str(REPO / "tests/fixtures/fake-voxtype"),
        "VOXTYPE_STREAM_OUTPUT": "0",
        "PP_WORKER_CLEANUP": "1",
        "PP_TAKE_ID_OVERRIDE": "1",
    })
    return env


def stage_case(box: Path, case: dict) -> Path:
    rt = box / "rt/voxtype"
    if rt.exists():
        shutil.rmtree(rt)
    take = rt / "takes/1"
    take.mkdir(parents=True)
    os.chmod(rt, 0o700)
    app = case.get("app") or {}
    (take / "target_window").write_text(json.dumps({
        "address": "0xe0", "class": app.get("class", ""), "title": app.get("title", ""), "pid": 4242}))
    mode = case.get("mode", "default")
    (take / "target_profile").write_text(mode if mode != "default" else "default")
    ctx = case.get("ctx") or {}
    (take / "take_screen_ctx.json").write_text(json.dumps({
        "password": False, "private": False, "known": "atspi", "draft": ctx.get("draft", ""), "screen": ctx.get("screen", ""),
        "source": "atspi" if ctx.get("draft") or ctx.get("screen") else "none",
        "before_caret": ctx.get("before_caret", "")}))
    if "field" in ctx:
        (rt / "current_capture").write_text(take.name)
        (take / "take_window").touch()
        (rt / "field_text.json").write_text(json.dumps(ctx["field"]))
    if ctx.get("clipboard"):
        # Copied during the take: the toggle's clipboard capture at key-down.
        clip = ctx["clipboard"]
        (take / "take_clip").write_text(clip, encoding="utf-8")
        digest = hashlib.sha256(clip.encode("utf-8")).hexdigest()
        (take / "take_clip_start").write_text(f"{digest}\n{int(time.time())}\n")
    return take


def _join(root: Path, text: str, rt: Path, take: Path, mode: str) -> str:
    """What the delivery worker does after the cleanup: the root's own smart join."""
    sys.path.insert(0, str(root / "libexec"))
    try:
        import importlib
        import shuush_deliver
        if Path(shuush_deliver.__file__).resolve().parent != (root / "libexec").resolve():
            shuush_deliver = importlib.reload(shuush_deliver)
        return shuush_deliver.apply_smart_join(text, rt, take, mode=mode, enabled=True)
    finally:
        sys.path.pop(0)


def run_case(root: Path, box: Path, case: dict, dump: Path | None = None) -> dict:
    take = stage_case(box, case)
    env = case_env(box, root)
    env["PP_TAKE_DIR_OVERRIDE"] = str(take)
    meta = box / "meta.json"
    meta.unlink(missing_ok=True)
    env["PP_META_OUT"] = str(meta)
    if dump is not None:
        env["PP_DUMP_MESSAGES"] = str(dump)
    mode = case.get("mode", "default")
    arg = "default"
    t0 = time.perf_counter()
    p = subprocess.run(["bash", str(root / "libexec/voxtype-postprocess.sh"), arg], input=case["raw"],
                       text=True, capture_output=True, env=env, timeout=40)
    ms = (time.perf_counter() - t0) * 1000
    out = p.stdout
    info = {}
    if meta.is_file():
        try:
            info = json.loads(meta.read_text())
        except ValueError:
            info = {}
    if dump is None:
        out = _join(root, out, box / "rt/voxtype", take, info.get("mode") or mode)
    try:
        log = [l.split("  ", 1)[-1] for l in (box / "rt/voxtype/pp.log").read_text().splitlines()
               if "invoked" not in l]
    except OSError:
        log = []
    return {"out": out, "ms": round(ms, 1), "via": info.get("via", ""), "llm_ms": info.get("llm_ms", 0),
            "rc": p.returncode, "log": log[-6:]}


def calls_log(kind: str, n: int = 1) -> None:
    RESULTS.mkdir(exist_ok=True)
    with open(RESULTS / "calls.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {kind} {n}\n")


def calls_so_far() -> int:
    try:
        return sum(int(l.split()[2]) for l in (RESULTS / "calls.log").read_text().splitlines() if l.strip())
    except (OSError, ValueError, IndexError):
        return 0


def cmd_run(a) -> int:
    root = Path(a.root).resolve()
    cases = load_cases(Path(a.cases), a.only)
    drop = {k for k in (a.drop_ctx or "").split(",") if k}
    for c in cases:
        c["ctx"] = {k: v for k, v in (c.get("ctx") or {}).items() if k not in drop}
    out_path = Path(a.out) if a.out else RESULTS / f"{a.label}-{'live' if a.live else 'offline'}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    kept: dict[str, dict] = {}
    if a.retry:
        # A provider that failed in transport (a rate limit, a timeout) says
        # nothing about the pipeline: those cases run again, and so do the
        # ones a stopped run never reached.
        old = [json.loads(l) for l in out_path.read_text().splitlines() if l.strip()]
        kept = {r["id"]: r for r in old
                if r["via"] != "passthrough" or any("rejected" in x for x in r.get("log", []))}
        cases = [c for c in cases if c["id"] not in kept]
        print(f"running {len(cases)} case(s): not run yet, or no provider answered", file=sys.stderr)
    order = {c["id"]: i for i, c in enumerate(load_cases(Path(a.cases)))}

    def save(rows: list[dict]) -> list[dict]:
        # Written after every case: a run that is stopped keeps what it did,
        # and --retry picks up the rest.
        merged = sorted(list(kept.values()) + rows, key=lambda r: order.get(r["id"], 1 << 30))
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged), encoding="utf-8")
        tmp.replace(out_path)
        return merged

    box = make_sandbox(a.live, root)
    rows: list[dict] = []
    try:
        for c in cases:
            if a.live and calls_so_far() >= a.max_calls:
                print(f"budget: {calls_so_far()} calls logged, stopping before {c['id']}", file=sys.stderr)
                break
            r = run_case(root, box, c)
            if a.live and r["via"] not in ("short", "snippet", "private", "skip", ""):
                calls_log(f"run:{c['id']}:{r['via']}")
            r.update(id=c["id"], cat=c["cat"], **check(c, r["out"]), **faithfulness(c, r))
            rows.append(r)
            save(rows)
            if a.verbose:
                mark = "ok " if r["pass"] else "FAIL"
                print(f"{mark} {c['id']:<10} {r['via']:<12} {r['out']!r}")
            if a.live and a.sleep:
                time.sleep(a.sleep)
    finally:
        shutil.rmtree(box, ignore_errors=True)
    rows = save(rows)
    print_summary(rows, cases)
    print(f"results: {out_path}")
    return 0


# ── Scoring ──────────────────────────────────────────────────────────────


def summary(rows: list[dict]) -> dict:
    cats: dict[str, list[dict]] = {}
    for r in rows:
        cats.setdefault(r["cat"], []).append(r)
    out = {}
    for cat, rs in sorted(cats.items()):
        out[cat] = {"n": len(rs), "pass": sum(r["pass"] for r in rs), "exact": sum(r["exact"] for r in rs),
                    "sim": round(statistics.mean(r["sim"] for r in rs), 3)}
    out["ALL"] = {"n": len(rows), "pass": sum(r["pass"] for r in rows), "exact": sum(r["exact"] for r in rows),
                  "sim": round(statistics.mean(r["sim"] for r in rows), 3) if rows else 0}
    return out


def faithfulness(case: dict, row: dict) -> dict:
    if "expect" not in case:
        return {}
    return {"faithfulness": score_cleanup(
        case["expect"], case["raw"], row["out"], case.get("terms", ()),
        spoken=case.get("spoken"),
        delivered=row.get("delivery_success", case.get("delivery_success")),
    )}


def print_summary(rows: list[dict], cases: list[dict] | None = None) -> None:
    s = summary(rows)
    print(f"{'category':<14} {'n':>3} {'pass':>5} {'exact':>6} {'sim':>6}")
    for cat, v in s.items():
        print(f"{cat:<14} {v['n']:>3} {v['pass']:>5} {v['exact']:>6} {v['sim']:>6.3f}")

    metrics = [r["faithfulness"] for r in rows if "faithfulness" in r]
    if metrics:
        for key, values in cleanup_summary(metrics).items():
            hits, total = values.values()
            value = f"{hits}/{total} ({hits / total:.1%})" if total else "unmeasured"
            print(f"{key}: {value}")


def rescore(rows: list[dict], cases: dict[str, dict]) -> list[dict]:
    """Checks from the case file as it is now (a fixed expectation re-scores old runs)."""
    out = []
    for r in rows:
        c = cases.get(r["id"])
        if c is None:
            continue
        r = dict(r)
        r.update(cat=c["cat"], **check(c, r["out"]), **faithfulness(c, r))
        out.append(r)
    return out


JUDGE = """You grade a dictation app. It turned spoken words (HEARD) into typed text (OUTPUT) for the destination named. IDEAL is what a careful typist would type. Score OUTPUT from 1 to 5:
5 = as good as IDEAL (differences only in harmless style)
4 = correct words and meaning, minor formatting differences (a comma, casing of one word, a list not split)
3 = meaning kept but a formatting or correction miss a reader would notice (number in words where digits were meant, a self-correction left in, a missing line break)
2 = wrong in a way that changes what is said (a corrected word kept, content dropped, a wrong number or name)
1 = unusable (an answer instead of a cleanup, garbled, most content missing)
Reply with the digit only."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def judge_one(case: dict, out: str) -> int | None:
    dest = (case.get("app") or {}).get("class", "") or case.get("mode", "default")
    user = (f"DESTINATION: {dest} ({case.get('mode', 'default')})\nHEARD: {case['raw']}\n"
            f"IDEAL: {case.get('expect', '')}\nOUTPUT: {out}")
    # An instruction-following local model; none is assumed (S1-mini cannot judge).
    model = os.environ.get("PP_JUDGE_MODEL", "")
    if not model or model.lower().endswith((":cloud", "-cloud")):
        return None
    body = json.dumps({"model": model,
                       "messages": [{"role": "system", "content": JUDGE}, {"role": "user", "content": user}],
                       "stream": False, "think": False,
                       "options": {"temperature": 0, "num_predict": 8, "num_gpu": 0}}).encode()
    url = os.environ.get("PP_JUDGE_URL", "http://127.0.0.1:11434/api/chat")
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|\[::1\]|localhost)(?::[0-9]+)?/api/chat", url):
        return None
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=20) as resp:
            txt = json.loads(resp.read())["message"]["content"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    m = re.fullmatch(r"[1-5]", txt.strip()) if isinstance(txt, str) else None
    return int(m.group(0)) if m else None


def cmd_score(a) -> int:
    rows = [json.loads(l) for l in Path(a.results).read_text().splitlines() if l.strip()]
    cases = {c["id"]: c for c in load_cases(Path(a.cases))}
    rows = rescore(rows, cases)
    if a.judge:
        for r in [row for row in rows if "expect" in cases[row["id"]]][:max(0, a.max_calls)]:
            r["judge"] = judge_one(cases[r["id"]], r["out"])
        Path(a.results).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print_summary(rows)
    judged = [r for r in rows if r.get("judge")]
    if judged:
        by: dict[str, list[int]] = {}
        for r in judged:
            by.setdefault(r["cat"], []).append(r["judge"])
        print("judge (mean 1-5):", ", ".join(f"{k} {statistics.mean(v):.2f}" for k, v in sorted(by.items())),
              f"| ALL {statistics.mean(r['judge'] for r in judged):.2f}")
    if a.fails:
        for r in rows:
            if not r["pass"]:
                c = cases[r["id"]]
                print(f"\n{r['id']} [{r['cat']}] missing={r['missing']} present={r['present']}\n"
                      f"  heard:  {c['raw']!r}\n  expect: {c['expect']!r}\n  got:    {r['out']!r}")
    return 0


def cmd_compare(a) -> int:
    cases = {c["id"]: c for c in load_cases(Path(a.cases))}
    before = rescore([json.loads(l) for l in Path(a.before).read_text().splitlines() if l.strip()], cases)
    after = rescore([json.loads(l) for l in Path(a.after).read_text().splitlines() if l.strip()], cases)
    sb, sa = summary(before), summary(after)
    print(f"{'category':<14} {'n':>3}  {'pass before':>11} {'after':>6}  {'exact':>9}  {'sim':>13}")
    for cat in sa:
        b = sb.get(cat, {"n": 0, "pass": 0, "exact": 0, "sim": 0})
        v = sa[cat]
        print(f"{cat:<14} {v['n']:>3}  {b['pass']:>11} {v['pass']:>6}  {b['exact']:>4}->{v['exact']:<4}"
              f"  {b['sim']:.3f}->{v['sim']:.3f}")
    bi = {r["id"]: r for r in before}
    worse = [r["id"] for r in after if r["id"] in bi and bi[r["id"]]["pass"] and not r["pass"]]
    better = [r["id"] for r in after if r["id"] in bi and not bi[r["id"]]["pass"] and r["pass"]]
    print("newly passing:", " ".join(better) or "-")
    print("newly failing:", " ".join(worse) or "-")
    return 0


def cmd_bench(a) -> int:
    """Time the path before the model: everything up to the request (PP_DUMP_MESSAGES)."""
    root = Path(a.root).resolve()
    cases = load_cases(Path(a.cases), a.only)
    box = make_sandbox(False, root)
    times = []
    try:
        for _ in range(a.repeat):
            for c in cases:
                dump = box / "msg.json"
                r = run_case(root, box, c, dump=dump)
                if dump.is_file():
                    times.append(r["ms"])
                    dump.unlink()
    finally:
        shutil.rmtree(box, ignore_errors=True)
    times.sort()
    if not times:
        print("no case reached the model request")
        return 1
    p = lambda q: times[min(len(times) - 1, int(q * len(times)))]
    print(f"pre-model path: n={len(times)} p50={p(0.5):.1f}ms p90={p(0.9):.1f}ms")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--live", action="store_true")
    r.add_argument("--root", default=str(REPO))
    r.add_argument("--cases", default=str(default_cases()))
    r.add_argument("--only", default="")
    r.add_argument("--out", default="")
    r.add_argument("--label", default="run")
    r.add_argument("--max-calls", type=int, default=280)
    r.add_argument("--retry", action="store_true",
                   help="run only the cases not in the results yet or that no provider answered")
    r.add_argument("--sleep", type=float, default=2.5, help="seconds between live calls (provider rate limits)")
    r.add_argument("--drop-ctx", default="", help="context keys to leave out (e.g. clipboard), for a baseline")
    r.add_argument("-v", "--verbose", action="store_true")
    s = sub.add_parser("score")
    s.add_argument("results")
    s.add_argument("--cases", default=str(default_cases()))
    s.add_argument("--judge", action="store_true")
    s.add_argument("--max-calls", type=int, default=280)
    s.add_argument("--fails", action="store_true")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    c.add_argument("--cases", default=str(default_cases()))
    b = sub.add_parser("bench")
    b.add_argument("--root", default=str(REPO))
    b.add_argument("--cases", default=str(default_cases()))
    b.add_argument("--only", default="")
    b.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args(argv[1:])
    return {"run": cmd_run, "score": cmd_score, "compare": cmd_compare, "bench": cmd_bench}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
