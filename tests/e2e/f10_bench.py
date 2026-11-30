"""Compare exact actions for synthetic F10 speech in a two-monitor desktop.

Run once per --grammar checkout. --audio synthesizes each case with espeak and
transcribes offline using the fork's CPU Parakeet and that checkout's vocabulary.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
NUMBERS = "one two three four five six seven eight nine ten".split()
APPS = ("firefox", "discord", "spotify", "steam", "calculator", "files")
CATALOG = {"songs": ["river", "yellow", "heroes", "replay"], "albums": ["blue", "rumours", "kind of blue", "abbey road"],
           "artists": ["queen", "prince", "david bowie", "the cure"]}


def cases():
    for n, word in enumerate(NUMBERS, 1):
        for side, output in (("left", "eDP-1"), ("right", "DP-3")):
            for head in ("workspace", "switch to workspace", "show desktop"):
                yield "workspace", f"{head} {word} on the {side} screen", f"ws:{output}:{n}"
        for head in ("agent", "go to agent", "switch to agent number", "jump to agent"):
            yield "agent", f"{head} {word}", f"agent:{n}"
    for side, output in (("laptop", "eDP-1"), ("external", "DP-3"), ("big", "DP-3")):
        for noun in ("screen", "monitor", "display"):
            for head in ("focus the", "go to the", "switch to the"):
                yield "monitor", f"{head} {side} {noun}", f"op:focus_monitor:{output}"
    for head in ("move this to the", "send this to the", "put this window on the"):
        for side in ("big", "external"):
            yield "monitor", f"{head} {side} screen", "op:move_monitor:DP-3"
    ids = {"files": "org.gnome.Nautilus", "calculator": "org.gnome.Calculator"}
    for app in APPS:
        for head in ("open", "launch", "start", "bring up", "go to", "focus"):
            yield "apps", f"{head} {app}", "launch:" + ids.get(app, app) + ".desktop"
    for kind, titles in CATALOG.items():
        for title in titles:
            for head in ("play", "please play", "play the"):
                yield "music", f"{head} {kind[:-1]} {title} on cider", f"music:{kind}:{title}"
    for text, endpoint in (("next", "playback/next"), ("previous", "playback/previous"), ("like this song", "library/now-playing/love"),
                           ("what is playing", "playback/now-playing"), ("pause", "playback/pause"), ("play", "playback/play")):
        yield "music", text + " on cider", endpoint


class Player:
    def __init__(self, done):
        self.done = done
        self.index = {}

    def request(self, method, path, body=None):
        if path.startswith("amapi/search?"):
            args = parse_qs(urlsplit(path).query)
            q = args["term"][0]
            results = {}
            for kind in args["types"][0].split(","):
                if q in CATALOG[kind]:
                    number = str(100 * list(CATALOG).index(kind) + CATALOG[kind].index(q) + 1)
                    self.index[number] = (kind, q)
                    results[kind] = {"data": [{"type": kind, "id": number, "attributes": {"name": q}}]}
            return {"results": results}
        if path == "playback/play-item":
            kind, q = self.index[body["id"]]
            self.done.append(f"music:{body['type']}:{q}" if kind == body["type"] else "wrong type")
        else:
            self.done.append(path)
        return {"name": "River"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grammar", type=Path, default=HERE.parent.parent)
    parser.add_argument("--audio", action="store_true")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--per-group", type=int, help="Evenly sample this many utterances in each group")
    args = parser.parse_args()
    sys.path[:0] = [str(args.grammar.resolve() / "libexec"), str(HERE.parent / "commands")]
    import desk
    import shuush_do as do
    import command_bench as speech

    class World(desk.Desk):
        def __init__(self):
            super().__init__(kuwai=False)
            self.cider = Player(self.done)

        def monitors(self):
            return [dict(m, focused=i == 0, area=(i + 1) * 100) for i, m in enumerate(super().monitors())]

        def op(self, op, plan):
            if op == "workspace_monitor":
                self.done.append(f"ws:{plan['name']}:{plan['n']}")
                return True
            return super().op(op, plan)

    counts, elapsed = {}, []
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "HOME": tmp, "XDG_CONFIG_HOME": tmp, "XDG_STATE_HOME": tmp, "XDG_RUNTIME_DIR": tmp,
        "SHUUSH_DO_MODEL": "", "SHUUSH_AGENTS_BIN": "/bin/false",
    }):
        rt = Path(tmp) / "voxtype"
        take = rt / "takes/1"
        take.mkdir(parents=True)
        agents = [{"n": i, "src": "test", "name": f"probe {i}", "key": str(i)} for i in range(1, 11)]
        (take / "agents.json").write_text(json.dumps({"agents": agents}))
        if args.audio:
            speech.CACHE = Path(tmp)
            speech.VOXCONF = Path(tmp)
            cfg = speech.config(Path(tmp), do.command_terms(do.desktop.vocabulary_context(World())))
        selected = list(cases())
        if args.per_group:
            rows = []
            for area in sorted({case[0] for case in selected}):
                group_cases = [case for case in selected if case[0] == area]
                n = min(args.per_group, len(group_cases))
                rows.extend(group_cases[int(i * (len(group_cases) - 1) / max(1, n - 1))] for i in range(n))
            selected = rows
        for group, said, expected in selected:
            world = World()
            heard = said
            if args.audio:
                if subprocess.run(["pgrep", "-x", "cargo"], capture_output=True).returncode != 1:
                    raise SystemExit("cargo active; speech bench stopped")
                heard = speech.hear_one(cfg, speech.wav(said, "en-us", 165), Path(tmp))
            def agent_call(argv, **kwargs):
                world.done.append("agent:" + argv[-1] if argv[0] == "go" else "unexpected agent operation")
                return {"ok": True}
            with patch.object(do.shuush_agents, "_cli", agent_call):
                start = time.perf_counter()
                receipt = do.route(heard, world.active(), rt, world, take="1", card="")
                elapsed.append(1000 * (time.perf_counter() - start))
            acts = world.done + world.kuwai.done
            result = "right" if receipt["result"] == "did" and acts == [expected] else "wrong" if acts else "miss"
            counts.setdefault(group, Counter())[result] += 1
            if args.details and result != "right":
                print(said, "|", heard, "|", result, acts, flush=True)
    print(json.dumps({"groups": counts, "cases": len(elapsed), "router_p50_ms": round(statistics.median(elapsed), 2),
                      "router_p95_ms": round(sorted(elapsed)[int(0.95 * len(elapsed))], 2)}))


if __name__ == "__main__":
    main()
