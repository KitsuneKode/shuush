#!/usr/bin/env python3
"""Which path cleans which take, which settings count, and which copy is installed.

    shuush_route.py [--json]     the effective route (shuush route, shuush caps route)
    shuush_route.py doctor       the doctor's checks, as JSON

The route is the one voxtype-postprocess.sh takes (its route_policy and
shuush_speed.route_take): rules alone for short takes and shell commands, the
local model for the rest, and a cloud provider only as a fallback for a long
prompt to an agent's composer. Read from postprocess.env and the defaults.

Nothing here prints a value from postprocess.env but the route's own settings
(provider and model names, numbers): every other option is named, never shown.
secrets.env is never read; the Groq headroom is what the provider pool
recorded from rate-limit headers (shuush_providers.py), by key name only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import shuush_speed as speed  # noqa: E402

CLOUD = ("groq", "groq2", "cerebras", "opencode", "mistral", "openrouter")
CLOUD_NAMES = {"groq": "Groq", "groq2": "Groq (second key)", "cerebras": "Cerebras", "opencode": "OpenCode",
               "mistral": "Mistral", "openrouter": "OpenRouter"}
DEFAULT_MODEL = "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
# Options the owner may still have that Shuush never read.
DEPRECATED = {
    "PP_SMART_ROUTE": "never implemented; the route policy does this (PP_RULES_MAX_WORDS, PP_CLOUD_MIN_WORDS)",
    "PP_SMART_LOCAL_WORDS": "never implemented; short takes use PP_RULES_MAX_WORDS, cloud fallback PP_CLOUD_MIN_WORDS",
}
_ASSIGN = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
_TRUE = ("1", "on", "true", "yes")


def conf_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype"


def assignments(path: Path | None = None) -> dict[str, str]:
    """NAME -> value of each assignment in postprocess.env, the last one winning."""
    out: dict[str, str] = {}
    try:
        lines = (path or conf_dir() / "postprocess.env").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        m = _ASSIGN.match(line)
        if not m:
            continue
        v = m.group(2).strip()
        if v[:1] in ('"', "'"):
            q = v[0]
            v = v[1:].split(q, 1)[0]
        else:
            v = v.split("#", 1)[0].strip()
        out[m.group(1)] = v
    return out


def _int(env: dict, name: str, default: int) -> int:
    try:
        return int(env.get(name, default))
    except (TypeError, ValueError):
        return default


def effective(env: dict[str, str] | None = None) -> dict:
    """The route as voxtype-postprocess.sh will take it."""
    env = assignments() if env is None else env
    written = env.get("PP_ORDER", "local").split()
    offline = env.get("PP_OFFLINE", "0").lower() in _TRUE
    policy = "order" if env.get("PP_ROUTE_POLICY", "local-first") == "order" else "local-first"
    known = [p for p in written if p == "local" or p in CLOUD]
    if offline:
        order = ["local"] if known else []
    elif policy == "local-first" and known:
        order = ["local"] + [p for p in written if p != "local"]
    else:
        order = list(written)
    local = "local" in order
    cloud = [p for p in order if p in CLOUD]
    fallback = env.get("PP_CLOUD_FALLBACK", "route").lower()
    fallback = {"hard": "route", "0": "off", "never": "off", "always": "any"}.get(fallback, fallback)
    if fallback not in ("route", "any", "off"):
        fallback = "route"
    model = env.get("PP_LOCAL_MODEL", DEFAULT_MODEL)
    command_model = env.get("PP_LOCAL_COMMAND_MODEL", "")
    if "s1-mini" not in model.lower():
        command_model = command_model or model
    rules_max = _int(env, "PP_RULES_MAX_WORDS", speed.RULES_MAX_WORDS)
    cloud_min = _int(env, "PP_CLOUD_MIN_WORDS", speed.CLOUD_MIN_WORDS)
    budget = _int(env, "PP_INTERACTIVE_BUDGET_MS", 3000)
    names = " then ".join(CLOUD_NAMES[p] for p in cloud)
    local_says = f"local model ({model})" if local else "rules (no local model in PP_ORDER)"
    if not cloud or fallback == "off":
        long_agent = local_says
    elif policy == "order" and order and order[0] in CLOUD:
        long_agent = f"{names}, then {local_says}" if local else names
    else:
        long_agent = f"{local_says}, then {names} if it does not answer" if local else names
    any_take = local_says
    if cloud and fallback == "any":
        any_take = f"{local_says}, then {names} if it does not answer"
    if policy == "order" and order and order[0] in CLOUD:
        any_take = f"{names}, then {local_says}" if local else names
    if command_model and local:
        edits = f"local model ({command_model})" + (f", then {names}" if cloud else "")
    elif cloud:
        edits = names
    else:
        edits = "none (set PP_LOCAL_COMMAND_MODEL to an instruction-following model)"
    spec = "off"
    if env.get("PP_SPECULATIVE", "0") == "1":
        sp = "local" if offline else env.get("PP_SPEC_PROVIDER", "primary")
        first = order[0] if order else ""
        spec = "local model" if sp == "local" or (sp == "primary" and first == "local") else (
            CLOUD_NAMES.get(first, first) if sp == "primary" and first else "off")
    routes = [
        {"take": "one or two words, numbers only, already clean, a shell command", "goes_to": "rules"},
        {"take": f"up to {rules_max} words the rules finish (PP_RULES_MAX_WORDS)", "goes_to": "rules"},
        {"take": "everything else: corrections the rules leave, lists, fillers, longer takes, email, docs",
         "goes_to": any_take},
        {"take": f"a prompt of {cloud_min}+ words to an agent (PP_CLOUD_MIN_WORDS)", "goes_to": long_agent},
        {"take": "edits (Super+Ctrl+E)", "goes_to": edits},
        {"take": "cleanup while speaking (PP_SPECULATIVE)", "goes_to": spec},
        {"take": "re-clean from Studio or history", "goes_to": local_says},
    ]
    return {
        "policy": policy, "offline": offline, "written_order": written, "order": order, "local_model": model,
        "local_url": env.get("PP_LOCAL_URL", "http://127.0.0.1:11434"), "command_model": command_model,
        "cloud": cloud, "cloud_fallback": fallback, "rules_max_words": rules_max, "cloud_min_words": cloud_min,
        "interactive_budget_ms": budget, "routes": routes,
    }


def options(env: dict[str, str] | None = None, libexec: Path = HERE) -> dict:
    """The PP_* names in postprocess.env, split into what Shuush reads and what it ignores. Names only."""
    env = assignments() if env is None else env
    used: set[str] = set()
    for f in [*libexec.glob("*.sh"), *libexec.glob("*.py"), *libexec.glob("studio/**/*.py")]:
        if f.name == Path(__file__).name:
            continue
        try:
            used.update(re.findall(r"\b((?:VOXTYPE_)?PP_[A-Z0-9_]+)\b", f.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    names = sorted(k for k in env if k.startswith(("PP_", "VOXTYPE_PP_")))
    deprecated = {k: DEPRECATED[k] for k in names if k in DEPRECATED}
    ignored = [k for k in names if k not in used and k not in deprecated]
    return {"recognised": [k for k in names if k in used and k not in deprecated],
            "deprecated": deprecated, "ignored": ignored}


def quota(order: list[str]) -> list[dict]:
    """Groq's headroom today, as the pool recorded it from rate-limit headers."""
    try:
        import shuush_providers as pool
        rows = pool.status(order)
    except Exception:  # noqa: BLE001 - a broken pool file must not break the doctor
        return []
    return [{"id": r["id"], "state": r["state"], "left": r["left"], "calls_today": r["calls_today"],
             "reset": r["reset"], "keys": r["keys"]}
            for r in rows if r["id"] in ("groq", "groq2") and (r["in_use"] or r["calls_today"])]


def _git(src: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", src, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def install(libexec: Path = HERE) -> dict:
    """The installed copy against the checkout it came from."""
    prefix = libexec.parent
    if (prefix / ".git").exists():
        head = _git(str(prefix), "rev-parse", "--short", "HEAD")
        return {"status": "ok", "label": f"Running from the checkout ({head or 'no commit'})", "hint": ""}
    try:
        mark = json.loads((prefix / "install.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "warn", "label": "Installed copy has no version marker",
                "hint": "run ./install.sh from the checkout once (copies installed before 2026-12-15 have none)"}
    commit, src = str(mark.get("commit") or ""), str(mark.get("source") or "")
    when = str(mark.get("commit_date") or "")[:10]
    short = commit[:7] or "unknown"
    dirty = " with uncommitted changes" if mark.get("dirty") else ""
    if not commit or not src or not Path(src).is_dir():
        return {"status": "ok", "label": f"Installed {short} ({when}){dirty}; its checkout is not on this machine",
                "hint": ""}
    head = _git(src, "rev-parse", "HEAD")
    if not head:
        return {"status": "ok", "label": f"Installed {short} ({when}){dirty}", "hint": ""}
    if head == commit:
        return {"status": "warn" if dirty else "ok",
                "label": f"Installed copy matches the checkout ({short}, {when}){dirty}",
                "hint": "commit the changes and run ./install.sh again" if dirty else ""}
    behind = _git(src, "rev-list", "--count", f"{commit}..{head}")
    ahead = _git(src, "rev-list", "--count", f"{head}..{commit}")
    if behind.isdigit() and int(behind) and ahead == "0":
        lag = f"{behind} commit{'s' if behind != '1' else ''} behind the checkout"
    else:
        lag = "not the checkout's commit"
    return {"status": "warn", "label": f"Installed copy is {lag} (installed {short} of {when}{dirty}; checkout {head[:7]})",
            "hint": f"./install.sh in {src} while voxtype is idle"}


def checks(env: dict[str, str] | None = None) -> list[dict]:
    env = assignments() if env is None else env
    r = effective(env)
    out = []
    order_s = " ".join(r["written_order"])
    model = r["local_model"]
    names = ", ".join(CLOUD_NAMES[p] for p in r["cloud"])
    first_written = r["written_order"][0] if r["written_order"] else ""
    if r["offline"]:
        out.append({"id": "local_first", "status": "ok",
                    "label": f"Cleanup is offline (PP_OFFLINE=1): rules or {model}; nothing leaves this computer",
                    "hint": ""})
    elif not r["order"] or (r["order"][0] in CLOUD):
        out.append({"id": "local_first", "status": "warn",
                    "label": f"Cleanup is cloud-first (PP_ORDER=\"{order_s}\", PP_ROUTE_POLICY={r['policy']})",
                    "hint": "remove PP_ROUTE_POLICY=order or put local first: the free Groq tier is about 100 requests a day"})
    elif not r["cloud"]:
        out.append({"id": "local_first", "status": "ok",
                    "label": f"Cleanup is local only: rules, then {model}; nothing leaves this computer", "hint": ""})
    else:
        when = ("only for prompts of " + str(r["cloud_min_words"]) + "+ words to an agent"
                if r["cloud_fallback"] == "route" else "for any take local misses" if r["cloud_fallback"] == "any"
                else "never (PP_CLOUD_FALLBACK=off)")
        label = f"Cleanup is local-first: rules, then {model}; {names} {when}"
        if first_written in CLOUD:
            out.append({"id": "local_first", "status": "warn",
                        "label": label + f" (PP_ORDER=\"{order_s}\" lists {CLOUD_NAMES[first_written]} first)",
                        "hint": f"write PP_ORDER=\"local {' '.join(p for p in r['written_order'] if p != 'local')}\": "
                                "the policy already tries local first"})
        else:
            out.append({"id": "local_first", "status": "ok", "label": label, "hint": ""})
    o = options(env)
    bad = list(o["deprecated"]) + o["ignored"]
    if bad:
        why = "; ".join(f"{k}: {v}" for k, v in o["deprecated"].items())
        if o["ignored"]:
            why = "; ".join(filter(None, [why, ", ".join(o["ignored"]) + ": not read by this version"]))
        out.append({"id": "options", "status": "warn",
                    "label": f"postprocess.env has {len(bad)} option{'s' if len(bad) != 1 else ''} Shuush ignores ({', '.join(bad)})",
                    "hint": f"remove {'them' if len(bad) > 1 else 'it'}: {why}"})
    else:
        out.append({"id": "options", "status": "ok",
                    "label": f"postprocess.env: {len(o['recognised'])} options, all recognised", "hint": ""})
    if "s1-mini" in model.lower() and not r["command_model"] and not r["cloud"]:
        out.append({"id": "edits", "status": "warn", "label": "Edits (Super+Ctrl+E) have no model to run on",
                    "hint": "S1-mini only cleans dictation: set PP_LOCAL_COMMAND_MODEL to an instruction-following "
                            "Ollama model, or list a cloud provider after local"})
    for q in quota(r["order"]):
        left = q["left"] or "no rate-limit headers recorded today"
        status = "warn" if q["state"] in ("out of quota", "key refused") else "ok"
        out.append({"id": f"quota_{q['id']}", "status": status,
                    "label": f"{CLOUD_NAMES[q['id']]}: {left}; {q['calls_today']} call{'s' if q['calls_today'] != 1 else ''} today"
                             + (f" ({q['state']}, back {q['reset']})" if status == "warn" else ""),
                    "hint": "cleanup stays local; the long agent prompts it would have taken stay as S1-mini cleaned them"})
    out.append({"id": "install_version", **install()})
    return out


def main(argv: list[str]) -> int:
    if argv[:1] == ["doctor"]:
        env = assignments()
        print(json.dumps({"checks": checks(env), "route": effective(env)}))
        return 0
    r = effective()
    if "--json" in argv:
        print(json.dumps(r, indent=1))
        return 0
    print(f"Cleanup route ({'offline' if r['offline'] else r['policy']}; order: {' '.join(r['order']) or 'none'})")
    width = max(len(x["take"]) for x in r["routes"])
    for x in r["routes"]:
        print(f"  {x['take']:<{width}}  →  {x['goes_to']}")
    print(f"  Interactive takes get {r['interactive_budget_ms']} ms in all (PP_INTERACTIVE_BUDGET_MS); "
          "a fallback never adds to it.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
