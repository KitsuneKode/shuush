#!/usr/bin/env python3
"""How often a spoken command is done right: the Do key's confusion bench.

    command_bench.py hear --vocab before|after [--jobs 2]   synthesise and recognise every line
    command_bench.py score [--vocab before|after] [--grammar ROOT] [--show] [--owner [FILE]]
    command_bench.py latency [FILE]                          the owner's receipts: each stage, median and p95
    command_bench.py model [--vocab after] [--owner] [--models a,b]   the local model on what the grammar missed

`hear` speaks each line of tests/commands/said.txt and unsaid.txt in several
espeak voices and rates, and has the real recogniser (the fork's CPU build,
offline `voxtype transcribe`, a scratch config, never the daemon) write down
what it heard. The command profile's vocabulary is applied the way the daemon
applies it, through acoustic rescoring: "before" is the vocabulary phase 2
shipped (the 43 inline terms after the global vocabulary), "after" is the file
shuush writes for each command take (`shuush_command.terms()`, profile terms
first). Transcripts are cached under ~/.cache/shuush-cmdbench.

`score` routes every transcript through the grammar and the router against a
fake desktop (tests/commands/desk.py: windows, apps, screens and kuwai's
binds) and compares what would be done with tests/commands/confusion.tsv. In
grammar: done right, missed (nothing done), or wrong. Out of grammar: anything
done is wrong; a card that asks is not done.

`--owner` adds the owner's own takes: tests/commands/owner.local.tsv (gitignored,
heard<TAB>want, "a | b" for either, "nothing" for nothing done), what the live
recogniser really wrote under the Do key, labelled by hand. Never committed.
A wrong act that closes, quits or kills is counted apart as destructive.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
LISTS = ROOT / "tests" / "commands"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "shuush-cmdbench"
VOICES = (("en-us", 165), ("en-gb+f3", 185), ("en-gb-scotland+m3", 145))
BIN = Path(os.environ.get("BENCH_VOXTYPE") or Path.home() / ".local/lib/voxtype-fork/voxtype.cpu")
MODEL = Path(os.environ.get("BENCH_MODEL") or Path.home() / ".local/share/voxtype/models/parakeet-unified-en-0.6b")
VOXCONF = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype"
OLD_TERMS = [
    "send", "submit", "new line", "new paragraph", "scratch that", "undo that", "undo", "redo",
    "press", "enter", "escape", "tab", "shift tab", "control c", "control", "shift", "alt",
    "go to", "switch to", "workspace", "next window", "previous window", "scroll down", "scroll up",
    "copy that", "paste", "cut that", "delete last word", "delete last sentence", "select all",
    "close window", "next agent", "what can I say", "confirm", "cancel", "never mind",
    "page up", "page down", "backspace", "arrow", "T3 Code", "Zen", "kitty",
]


def lines(name: str) -> list[str]:
    out = []
    for ln in (LISTS / name).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln)
    return out


def _global_terms() -> list[str]:
    try:
        return [x.strip() for x in (VOXCONF / "vocabulary.txt").read_text(encoding="utf-8").splitlines()
                if x.strip() and not x.lstrip().startswith("#")]
    except OSError:
        return []


def after_terms(grammar_root: Path) -> list[str]:
    """The inline terms, then the terms file shuush writes at a command take's start, for the
    fake desk's windows, screens, apps and binds."""
    sys.path.insert(0, str(grammar_root / "libexec"))
    sys.path.insert(0, str(grammar_root / "tests" / "commands"))
    import desk
    import shuush_do
    import shuush_do_desktop
    return shuush_do.command_terms(shuush_do_desktop.vocabulary_context(desk.Desk()))


def vocab_lines(which: str, grammar_root: Path) -> list[str]:
    if which == "before":
        return _global_terms() + OLD_TERMS
    return after_terms(grammar_root) + _global_terms()


def config(dirp: Path, vocab: list[str]) -> Path:
    (dirp / "voxtype").mkdir(parents=True, exist_ok=True)
    (dirp / "vocab.txt").write_text("\n".join(vocab) + "\n", encoding="utf-8")
    corr = VOXCONF / "corrections.tsv"
    lines_ = [
        'engine = "parakeet"', "[parakeet]", f'model = "{MODEL}"', "streaming = true",
        "streaming_chunk_secs = 0.32", "streaming_left_context_secs = 5.6", "streaming_right_context_secs = 0.32",
        "streaming_final_pass = true", f'vocabulary_file = "{dirp / "vocab.txt"}"',
    ]
    if corr.exists():
        shutil.copy(corr, dirp / "corrections.tsv")
        lines_.append(f'corrections_file = "{dirp / "corrections.tsv"}"')
    lines_ += ["[parakeet.cpu]", "threads = 3"]
    cfg = dirp / "voxtype" / "config.toml"
    cfg.write_text("\n".join(lines_) + "\n", encoding="utf-8")
    return cfg


def wav(text: str, voice: str, rate: int) -> Path:
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:16]
    out = CACHE / "wav" / f"{key}.wav"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        raw = out.with_suffix(".raw.wav")
        subprocess.run(["espeak-ng", "-v", voice, "-s", str(rate), "-w", str(raw), "--", text], check=True,
                       capture_output=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-threads", "1", "-filter_threads", "1", "-y", "-i", str(raw), "-af", "adelay=300|300,apad=pad_dur=0.4",
                        "-ar", "16000", "-ac", "1", str(out)], check=True, capture_output=True)
        raw.unlink()
    return out


def hear_one(cfg: Path, w: Path, scratch: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WAYLAND", "HYPRLAND", "DBUS"))}
    env.update({"XDG_CONFIG_HOME": str(cfg.parent.parent), "XDG_RUNTIME_DIR": str(scratch), "NO_COLOR": "1",
                "XDG_STATE_HOME": str(scratch), "XDG_DATA_HOME": str(scratch)})
    p = subprocess.run(["nice", "-n", "19", str(BIN), "-c", str(cfg), "transcribe", str(w)], capture_output=True,
                       text=True, env=env, timeout=300, check=True)
    return transcript(p.stdout or "")


def transcript(out: str) -> str:
    """What `voxtype transcribe` heard: the lines after its "Processing N samples" line."""
    body = [ln.strip() for ln in out.splitlines() if ln.strip()]
    at = max((i for i, ln in enumerate(body) if re.match(r"^Processing \d+ samples", ln)), default=-1)
    return " ".join(body[at + 1:]) if at >= 0 else (body[-1] if body else "")


def cmd_hear(args) -> int:
    root = Path(args.grammar).resolve()
    vocab = vocab_lines(args.vocab, root)
    tag = hashlib.sha1("\n".join(vocab).encode()).hexdigest()[:10]
    out_dir = CACHE / "heard" / f"{args.vocab}-{tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "vocab.txt").write_text("\n".join(vocab) + "\n", encoding="utf-8")
    texts = lines("said.txt") + lines("unsaid.txt")
    jobs = []
    for voice, rate in VOICES:
        for t in texts:
            dest = out_dir / hashlib.sha1(f"{voice}|{rate}|{t}".encode()).hexdigest()[:16]
            if not dest.exists():
                jobs.append((voice, rate, t, dest))
    print(f"{len(jobs)} to hear into {out_dir}", flush=True)
    with tempfile.TemporaryDirectory(prefix="cmdbench.") as td:
        cfg = config(Path(td) / "cfg", vocab)

        def run(job):
            voice, rate, t, dest = job
            scratch = Path(tempfile.mkdtemp(dir=td))
            heard = hear_one(cfg, wav(t, voice, rate), scratch)
            dest.write_text(json.dumps({"said": t, "voice": voice, "rate": rate, "heard": heard}), encoding="utf-8")
            shutil.rmtree(scratch, ignore_errors=True)
            return t, heard

        done = 0
        with cf.ThreadPoolExecutor(max_workers=args.jobs) as ex:
            for t, heard in ex.map(run, jobs):
                done += 1
                if done % 25 == 0:
                    print(f"{done}/{len(jobs)}", flush=True)
    print(out_dir)
    return 0


def transcripts(which: str) -> list[dict]:
    dirs = sorted((CACHE / "heard").glob(f"{which}-*"), key=lambda p: p.stat().st_mtime)
    if not dirs:
        return []
    rows = []
    for f in dirs[-1].iterdir():
        if f.name != "vocab.txt":
            r = json.loads(f.read_text(encoding="utf-8"))
            if re.match(r"^Processing \d+ samples", r["heard"]):
                r["heard"] = ""
            rows.append(r)
    return rows


NOTHING = ("", "miss", "not", "nothing")
DESTRUCTIVE = re.compile(r"^(close|cmd:.*(kill|quit))|close_app|bind:.*(Close|Quit|Kill|Log out|Power|Restart)")


def owner_rows(path: Path) -> list[dict]:
    rows = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.startswith("#") and "\t" in ln:
            heard, want = ln.split("\t", 1)
            rows.append({"said": "owner", "heard": heard.strip(), "want": [w.strip() for w in want.split("|")]})
    return rows


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else 0.0


def cmd_score(args) -> int:
    root = Path(args.grammar).resolve()
    sys.path.insert(0, str(root / "libexec"))
    sys.path.insert(1, str(LISTS))
    import desk as fake
    expect = {}
    for ln in (LISTS / "confusion.tsv").read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.startswith("#") and "\t" in ln:
            said, want = ln.split("\t", 1)
            expect[said.strip()] = want.strip()
    unsaid = set(lines("unsaid.txt"))
    sources = [("typed", [{"said": s, "heard": s, "voice": "text", "rate": 0} for s in list(expect) + sorted(unsaid)])]
    for which in ([args.vocab] if args.vocab else ["before", "after"]):
        rows = transcripts(which)
        if rows:
            sources.append((which, rows))
    if args.owner is not None:
        path = Path(args.owner) if args.owner else LISTS / "owner.local.tsv"
        if path.is_file():
            sources.append(("owner", owner_rows(path)))
        else:
            print(f"no {path}", file=sys.stderr)
    report = {}
    for name, rows in sources:
        tally = {"in": 0, "right": 0, "missed": 0, "wrong": 0, "destructive": 0, "out": 0, "out_done": 0,
                 "out_asked": 0}
        bad, took = [], []
        for r in rows:
            said, heard = r["said"], r["heard"]
            t0 = time.perf_counter()
            got = fake.outcome(heard)
            took.append((time.perf_counter() - t0) * 1000)
            want = r.get("want")
            if want is None and said in unsaid:
                want = ["nothing"]
            elif want is None:
                want = [expect[said]] if said in expect else None
            if want is None:
                continue
            if want == ["nothing"]:
                tally["out"] += 1
                if got.startswith("ask"):
                    tally["out_asked"] += 1
                elif got not in NOTHING:
                    tally["out_done"] += 1
                    tally["destructive"] += bool(DESTRUCTIVE.search(got))
                    bad.append(("OUT", said, heard, got, ""))
                continue
            tally["in"] += 1
            if got in want or ("nothing" in want and (got in NOTHING or got.startswith("ask:"))):
                tally["right"] += 1
            elif got in NOTHING or got.startswith("ask:"):
                tally["missed"] += 1
                bad.append(("MISS", said, heard, got, " | ".join(want)))
            else:
                tally["wrong"] += 1
                tally["destructive"] += bool(DESTRUCTIVE.search(got))
                bad.append(("WRONG", said, heard, got, " | ".join(want)))
        tally["route_ms_p50"] = round(pct(took, 0.5), 2)
        tally["route_ms_p95"] = round(pct(took, 0.95), 2)
        report[name] = tally
        p = 100.0 * tally["right"] / max(1, tally["in"])
        print(f"{name:>7}: in grammar {tally['right']}/{tally['in']} right ({p:.1f}%), {tally['missed']} missed, "
              f"{tally['wrong']} wrong · out of grammar {tally['out_done']}/{tally['out']} done "
              f"({tally['out_asked']} asked) · destructive {tally['destructive']} · route "
              f"{tally['route_ms_p50']}/{tally['route_ms_p95']} ms")
        if args.show:
            for b in bad:
                print("   ", " | ".join(b))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


def cmd_latency(args) -> int:
    """Each stage of the owner's command takes from their receipts (do.jsonl timing_ms, ms after the key
    came up): the recogniser's words, the router, the act."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = Path(args.file) if args.file else state / "shuush" / "do.jsonl"
    stages = {"words (key up → words)": [], "route (words → routed)": [], "act (routed → receipt)": [],
              "total (key up → receipt)": []}
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            t = json.loads(ln).get("timing_ms") or {}
        except ValueError:
            continue
        if "words_ready" not in t or "receipt" not in t:
            continue
        stages["words (key up → words)"].append(t["words_ready"])
        stages["route (words → routed)"].append(t.get("action_start", t["receipt"]) - t.get("route_start", t["words_ready"]))
        if "action_start" in t:
            stages["act (routed → receipt)"].append(t["receipt"] - t["action_start"])
        stages["total (key up → receipt)"].append(t["receipt"])
    for k, xs in stages.items():
        print(f"{k:>26}: n={len(xs):3d}  median {pct(xs, 0.5):6.1f} ms  p95 {pct(xs, 0.95):6.1f} ms")
    return 0


def cmd_model(args) -> int:
    """The optional CPU model (shuush_do_model, a "Did you mean" card, never an act) on every take the
    router leaves undone: in grammar, is the card's command the one meant; out of grammar, a card at all."""
    root = Path(args.grammar).resolve()
    sys.path.insert(0, str(root / "libexec"))
    sys.path.insert(1, str(LISTS))
    import desk as fake
    import shuush_do_model as model
    expect = {}
    for ln in (LISTS / "confusion.tsv").read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.startswith("#") and "\t" in ln:
            said, want = ln.split("\t", 1)
            expect[said.strip()] = [want.strip()]
    unsaid = set(lines("unsaid.txt"))
    rows = [dict(r, want=["nothing"] if r["said"] in unsaid else expect.get(r["said"])) for r in transcripts(args.vocab)]
    if args.owner:
        rows += owner_rows(LISTS / "owner.local.tsv")
    rows = [r for r in rows if r.get("want")]
    apps = [a["name"] for a in fake.Desk().apps()]
    todo = []
    for r in rows:
        got = fake.outcome(r["heard"])
        if got in NOTHING or got == "ask:teach":
            todo.append(r)
    print(f"{len(todo)} of {len(rows)} takes left undone (or only a teach card) by the grammar")
    if args.while_building:
        real = model.subprocess.run
        model.subprocess.run = lambda argv, **kw: (subprocess.CompletedProcess(argv, 1) if argv[:2] == ["pgrep", "-x"]
                                                     else real(argv, **kw))
    for name in args.models.split(","):
        model.MODEL = name
        os.environ["SHUUSH_DO_MODEL"] = name
        if apps:
            model.propose(f"please bring {apps[0]} back", apps, timeout=60)
        tally = {"in": 0, "rescued": 0, "wrong_card": 0, "no_card": 0, "out": 0, "false_card": 0}
        took = []
        for r in todo:
            t0 = time.perf_counter()
            near = model.propose(r["heard"], apps, timeout=args.timeout)
            took.append((time.perf_counter() - t0) * 1000)
            meant = fake.outcome(near) if near else ""
            if r["want"] == ["nothing"]:
                tally["out"] += 1
                tally["false_card"] += bool(near)
            else:
                tally["in"] += 1
                if not near:
                    tally["no_card"] += 1
                elif meant in r["want"]:
                    tally["rescued"] += 1
                else:
                    tally["wrong_card"] += 1
            if args.show and near:
                print(f"    {r['heard']!r} -> {near!r} ({meant}; want {' | '.join(r['want'])})")
        print(f"{name:>28}: in grammar {tally['rescued']}/{tally['in']} offered right, {tally['wrong_card']} offered "
              f"wrong, {tally['no_card']} nothing · out of grammar {tally['false_card']}/{tally['out']} offered · "
              f"{pct(took, 0.5):.0f}/{pct(took, 0.95):.0f} ms (median/p95, CPU)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hear")
    h.add_argument("--vocab", choices=("before", "after"), required=True)
    h.add_argument("--jobs", type=int, default=2)
    h.add_argument("--grammar", default=str(ROOT))
    s = sub.add_parser("score")
    s.add_argument("--vocab", choices=("before", "after"))
    s.add_argument("--grammar", default=str(ROOT))
    s.add_argument("--show", action="store_true")
    s.add_argument("--json")
    s.add_argument("--owner", nargs="?", const="")
    mo = sub.add_parser("model")
    mo.add_argument("--vocab", choices=("before", "after"), default="after")
    mo.add_argument("--grammar", default=str(ROOT))
    mo.add_argument("--owner", action="store_true")
    mo.add_argument("--show", action="store_true")
    mo.add_argument("--models", default="qwen3:1.7b")
    mo.add_argument("--timeout", type=float, default=1.5, help="seconds to wait for an Ollama reply per take")
    mo.add_argument("--while-building", action="store_true", help="ask even while cargo builds (the router never does)")
    lat = sub.add_parser("latency")
    lat.add_argument("file", nargs="?")
    args = ap.parse_args()
    return {"hear": cmd_hear, "score": cmd_score, "latency": cmd_latency, "model": cmd_model}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
