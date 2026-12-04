#!/usr/bin/env python3
"""The cleanup provider pool: what each provider and key has left, and saying so.

Every answer a provider gives (through the proxy, a direct call or a stream)
is noted per key: the rate-limit headers, a 429 and why (a minute's limit, a
day's quota, a busy shared pool), a key that was refused, the tokens used
today and how long the call took. A provider whose keys are all out is
skipped until its reset, so a take no longer waits on a 429 it could have
known about.

    shuush_providers.py record-file KEY PROVIDER HEADERS_FILE [MS] [SECRETS_MTIME]
    shuush_providers.py announce NOTE PRIMARY VIA
    shuush_providers.py status [--json]
    shuush_providers.py refresh            asks OpenRouter what is left (no quota spent)

State: $XDG_STATE_HOME/shuush/providers.json (per key; never a key itself,
only its name in secrets.env), and providers-pool, the small file the
cleanup reads with no Python start:

    key NAME UNTIL_EPOCH REASON    (one key out)
    block PROVIDER UNTIL_EPOCH REASON  (every key of the provider out)
    rank PROVIDER                  (PP_POOL=measured: best measured first)

Measured quality and latency on the synthetic sets come from
tests/eval/provider_bench.py --save (providers-measured.json).

When cleanup moves to a backup because the first provider is out, or types
the words as heard because every provider is, one notification says so with
the time it comes back; once things are back, one more says that.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

# What the pool knows about each provider. `secrets` names the keys in
# secrets.env that serve it (a regular expression over the name).
CATALOG: list[dict] = [
    {"id": "local", "label": "This computer (recommended)", "secrets": "", "model": "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M",
     "model_var": "PP_LOCAL_MODEL",
     "free": "Free, unlimited; local-first on CPU (S1-mini by Superwhisper, 0 VRAM, unloads at rest)",
     "privacy": "Never leaves this computer", "signup": ""},
    {"id": "groq", "label": "Groq", "secrets": r"GROQ_API_KEY\d*", "model": "qwen/qwen3.8-27b",
     "model_var": "PP_GROQ_MODEL",
     "free": "Scheduled change 2026-12-14: 100 req/day, 10/min (docs list 1,000/day as of 2026-12-04; 200k tokens/day); optional fallback only",
     "day_tokens": 200_000, "day_requests": 100,
     "scheduled_change": "2026-12-14: 100 requests/day, 10 requests/minute (announced by email; console.groq.com/docs/rate-limits still lists 1,000/day as of 2026-12-04)",
     "privacy": "Keeps nothing by default", "signup": "https://console.groq.com/keys"},
    {"id": "groq2", "label": "Groq (second account)", "secrets": r"GROQ_API_KEY2", "model": "qwen/qwen3.8-27b",
     "model_var": "PP_GROQ_MODEL",
     "free": "Scheduled change 2026-12-14: 100 req/day, 10/min (docs list 1,000/day as of 2026-12-04; 200k tokens/day); optional fallback only",
     "day_tokens": 200_000, "day_requests": 100,
     "scheduled_change": "2026-12-14: 100 requests/day, 10 requests/minute (announced by email; console.groq.com/docs/rate-limits still lists 1,000/day as of 2026-12-04)",
     "privacy": "Keeps nothing by default", "signup": "https://console.groq.com/keys"},
    {"id": "openrouter", "label": "OpenRouter", "secrets": r"OPENROUTER_API_KEY",
     "model": "google/gemma-4-31b-it:free", "model_var": "PP_OPENROUTER_MODELS",
     "free": "50 free-model requests a day (shared pool, often 429); optional fallback only", "day_requests": 50,
     "privacy": "Only providers that keep no data (when private routing is on)",
     "signup": "https://openrouter.ai/settings/keys"},
    {"id": "cerebras", "label": "Cerebras", "secrets": r"CEREBRAS_API_KEY", "model": "qwen-3.8-27b",
     "model_var": "PP_CEREBRAS_MODEL", "free": "Paid ($5 trial credit with a card)",
     "privacy": "Keeps nothing", "signup": "https://cloud.cerebras.ai/"},
    {"id": "mistral", "label": "Mistral", "secrets": r"MISTRAL_API_KEY", "model": "mistral-small-latest",
     "model_var": "PP_MISTRAL_MODEL", "free": "Paid: the Free plan has no API access",
     "privacy": "Trains on requests unless turned off in its privacy settings",
     "signup": "https://console.mistral.ai/api-keys"},
    {"id": "opencode", "label": "OpenCode", "secrets": r"OPENCODE_API_KEY", "model": "deepseek-v4.1-flash",
     "model_var": "PP_OPENCODE_MODEL", "free": "Paid credits (free models answer only in OpenCode)",
     "privacy": "Keeps nothing on paid models", "signup": "https://opencode.ai/auth"},
]
BY_ID = {p["id"]: p for p in CATALOG}

SHORT_BLOCK_S = 20        # a minute's limit with no retry hint
BUSY_BLOCK_S = 60         # a shared free pool that is busy upstream
CREDIT_BLOCK_S = 1800     # credit may be replenished independently of the key
AUTH_BLOCK_UNTIL = 253402300799  # use the existing numeric pool protocol for an indefinite block
DAILY_GUESS_S = 300       # a retry further away than this is a day's quota, not a minute's
LATENCIES = 40            # recent call times kept per provider


def _home(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


def state_dir() -> Path:
    return _home("XDG_STATE_HOME", ".local/state") / "shuush"


def conf_dir() -> Path:
    return _home("XDG_CONFIG_HOME", ".config") / "voxtype"


def secrets_stamp() -> str:
    """An auth block belongs to the credential file generation that failed."""
    try:
        return str((conf_dir() / "secrets.env").stat().st_mtime_ns)
    except OSError:
        return "missing"


def secret_names() -> list[str]:
    """The names of the keys set in secrets.env (never their values)."""
    try:
        text = (conf_dir() / "secrets.env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [m.group(1) for m in re.finditer(r'^([A-Z][A-Z0-9_]*)\s*=\s*"?[^"\s]', text, re.M)]


def keys_of(provider: str, names: list[str] | None = None) -> list[str]:
    pat = BY_ID.get(provider, {}).get("secrets", "")
    if not pat:
        return []
    return [n for n in (secret_names() if names is None else names) if re.fullmatch(pat, n)]


# ── Reading what a provider said ─────────────────────────────────────────

def parse_duration(s: str) -> float | None:
    """'2m59.56s', '7.66s', '1h2m', '120ms' or plain seconds → seconds."""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    total, ok = 0.0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", s):
        total += float(num) * {"ms": 0.001, "h": 3600, "m": 60, "s": 1}[unit]
        ok = True
    return total if ok else None


def _at(value: str, now: float) -> float | None:
    """A reset given as a duration, epoch seconds or epoch milliseconds."""
    v = (value or "").strip()
    if re.fullmatch(r"\d{12,}", v):
        return int(v) / 1000
    if re.fullmatch(r"\d{10}(\.\d+)?", v):
        return float(v)
    d = parse_duration(v)
    return now + d if d is not None else None


def _int(v) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def parse_headers(headers: dict, now: float) -> dict:
    h = {k.lower(): str(v) for k, v in (headers or {}).items()}
    out: dict = {}
    if "retry-after" in h:
        d = parse_duration(h["retry-after"])
        if d is not None:
            out["retry_at"] = now + d
    # Groq: requests are per day, tokens per minute. Cerebras / SambaNova add -day variants.
    for src, dst in (("x-ratelimit-remaining-requests-day", "requests_left"),
                     ("x-ratelimit-limit-requests-day", "requests_limit"),
                     ("x-ratelimit-remaining-tokens-day", "tokens_left"),
                     ("x-ratelimit-limit-tokens-day", "tokens_limit")):
        if src in h and _int(h[src]) is not None:
            out[dst] = _int(h[src])
    if "x-ratelimit-reset-requests-day" in h:
        out["requests_reset_at"] = _at(h["x-ratelimit-reset-requests-day"], now)
    if "x-ratelimit-reset-tokens-day" in h:
        out["tokens_reset_at"] = _at(h["x-ratelimit-reset-tokens-day"], now)
    if "requests_left" not in out and _int(h.get("x-ratelimit-remaining-requests")) is not None:
        out["requests_left"] = _int(h["x-ratelimit-remaining-requests"])
        out["requests_limit"] = _int(h.get("x-ratelimit-limit-requests"))
        if "x-ratelimit-reset-requests" in h:
            out["requests_reset_at"] = _at(h["x-ratelimit-reset-requests"], now)
    if _int(h.get("x-ratelimit-remaining-tokens")) is not None:
        out["minute_tokens_left"] = _int(h["x-ratelimit-remaining-tokens"])
    # OpenRouter's free-model 429: X-RateLimit-Remaining / -Reset (epoch ms).
    if "requests_left" not in out and _int(h.get("x-ratelimit-remaining")) is not None:
        out["requests_left"] = _int(h["x-ratelimit-remaining"])
        out["requests_limit"] = _int(h.get("x-ratelimit-limit"))
        if "x-ratelimit-reset" in h:
            out["requests_reset_at"] = _at(h["x-ratelimit-reset"], now)
    return {k: v for k, v in out.items() if v is not None}


def next_utc_midnight(now: float) -> float:
    return (int(now) // 86400 + 1) * 86400


def parse_body(body: str, now: float) -> dict:
    """What an answer's body says about the quota (a 429's message, a usage block).
    Only numbers and kinds are kept: never an organisation id or any text."""
    b = body or ""
    out: dict = {}
    m = re.search(r'"total_tokens"\s*:\s*(\d+)', b)
    if m:
        out["tokens"] = int(m.group(1))
    m = re.search(r"per day \((TPD|RPD)\):\s*Limit (\d+), Used (\d+)", b)
    if m:
        out["daily"] = True
        key = "tokens" if m.group(1) == "TPD" else "requests"
        out[f"day_{key}_limit"], out[f"day_{key}_used"] = int(m.group(2)), int(m.group(3))
    m = re.search(r"try again in ((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", b)
    if m:
        d = parse_duration(m.group(1))
        if d is not None:
            out["retry_at"] = now + d
    if re.search(r"free-models-per-day|per-day|daily limit|per day", b, re.I):
        out["daily"] = True
        if "retry_at" not in out and re.search(r"free-models-per-day", b):
            out["retry_at"] = next_utc_midnight(now)
    if re.search(r"upstream_provider_shared_pool|rate-limited upstream", b):
        out["busy"] = True
    if re.search(r"insufficient (balance|credits|quota)|payment required", b, re.I):
        out["credit"] = True
    return out


def parse_header_file(text: str) -> tuple[int, dict, str]:
    """`curl -D` output (or the stream's own copy): the last response's status
    line and headers, then an optional body after a blank line."""
    head, _, body = text.replace("\r\n", "\n").partition("\n\n")
    # curl writes one block per response (a 100-continue, a redirect): keep the last.
    while re.match(r"HTTP/\S+\s+\d+", body or ""):
        head, _, body = body.partition("\n\n")
    lines = head.split("\n")
    m = re.match(r"HTTP/\S+\s+(\d+)", lines[0] if lines else "")
    status = int(m.group(1)) if m else 0
    headers = {}
    for ln in lines[1:]:
        k, sep, v = ln.partition(":")
        if sep:
            headers[k.strip()] = v.strip()
    return status, headers, body


# ── State ────────────────────────────────────────────────────────────────

@contextmanager
def _locked():
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "providers.lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load() -> dict:
    try:
        st = json.loads((state_dir() / "providers.json").read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def save(st: dict, now: float) -> None:
    _write(state_dir() / "providers.json", json.dumps(st, indent=1, sort_keys=True) + "\n")
    _write(state_dir() / "providers-pool", pool_lines(st, now))


def measured() -> dict:
    try:
        m = json.loads((state_dir() / "providers-measured.json").read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _block(k: dict, reason: str, until: float) -> None:
    k["blocked"], k["until"] = reason, round(until)


def record(key: str, provider: str, status: int, headers: dict | None = None,
           body: str = "", ms: float | None = None, now: float | None = None,
           auth_stamp: str | None = None) -> dict:
    """Note one answer from `provider` on the key named `key`."""
    now = time.time() if now is None else now
    h = parse_headers(headers or {}, now)
    b = parse_body(body, now)
    with _locked():
        st = load()
        keys = st.setdefault("keys", {})
        k = keys.setdefault(key, {})
        stamp = secrets_stamp()
        if auth_stamp is not None and auth_stamp != stamp:
            return dict(k)  # an in-flight answer for credentials since replaced
        if k.get("auth_stamp", stamp) != stamp:
            # secrets.env changed since the key was refused: try it again.
            k.pop("auth_stamp")
            if k.get("blocked") == "key":
                k.pop("blocked", None)
                k.pop("until", None)
        latched = "auth_stamp" in k
        if k.get("day") != _day(now):
            k.update(day=_day(now), calls=0, tokens=0, fails=0)
            for f in ("day_tokens_limit", "day_tokens_used", "day_requests_limit", "day_requests_used"):
                k.pop(f, None)
        k["provider"], k["status"], k["seen"] = provider, status, round(now)
        k.update({f: round(v) if f.endswith("_at") else v for f, v in h.items() if f != "retry_at"})
        for f in ("day_tokens_limit", "day_tokens_used", "day_requests_limit", "day_requests_used"):
            if f in b:
                k[f] = b[f]
        retry = h.get("retry_at") or b.get("retry_at")
        if status == 200:
            k["calls"] = k.get("calls", 0) + 1
            k["tokens"] = k.get("tokens", 0) + b.get("tokens", 0)
            # An answer proves the key works, even while it was latched.
            for f in ("blocked", "until", "auth_stamp"):
                k.pop(f, None)
            if h.get("requests_left") == 0 and h.get("requests_reset_at"):
                _block(k, "quota", h["requests_reset_at"])
            if h.get("tokens_left") == 0 and h.get("tokens_reset_at"):
                _block(k, "quota", h["tokens_reset_at"])
            if ms is not None:
                lat = st.setdefault("latency", {}).setdefault(provider, [])
                lat.append(round(ms))
                del lat[:-LATENCIES]
        elif status == 429:
            k["fails"] = k.get("fails", 0) + 1
            if b.get("busy"):
                _block(k, "busy", retry or now + BUSY_BLOCK_S)
            elif b.get("daily") or (retry and retry - now > DAILY_GUESS_S):
                _block(k, "quota", retry or h.get("requests_reset_at") or next_utc_midnight(now))
            else:
                _block(k, "limited", retry or now + SHORT_BLOCK_S)
        elif status in (401, 403):
            k["fails"] = k.get("fails", 0) + 1
            _block(k, "key", AUTH_BLOCK_UNTIL)
            k["auth_stamp"] = stamp
        elif status == 402 or b.get("credit"):
            k["fails"] = k.get("fails", 0) + 1
            _block(k, "credit", now + CREDIT_BLOCK_S)
        else:
            k["fails"] = k.get("fails", 0) + 1
        if latched and status not in (200, 401, 403):
            _block(k, "key", AUTH_BLOCK_UNTIL)  # a refused key stays refused
        save(st, now)
        return dict(k)


def key_blocked(st: dict, key: str, now: float) -> float:
    """When the key is usable again (0 when it is now)."""
    k = st.get("keys", {}).get(key) or {}
    if k.get("blocked") == "key" and "auth_stamp" in k:
        return float(AUTH_BLOCK_UNTIL) if k["auth_stamp"] == secrets_stamp() else 0.0
    until = float(k.get("until") or 0)
    return until if k.get("blocked") and until > now else 0.0


def provider_block(st: dict, provider: str, now: float, names: list[str] | None = None) -> tuple[float, str]:
    """(until, reason) when every key of the provider is out, else (0, "")."""
    keys = keys_of(provider, names)
    if not keys:
        return 0.0, ""
    untils = [key_blocked(st, k, now) for k in keys]
    if not all(untils):
        return 0.0, ""
    soonest = min(range(len(keys)), key=lambda i: untils[i])
    return untils[soonest], str(st["keys"][keys[soonest]].get("blocked", ""))


def pool_lines(st: dict, now: float) -> str:
    names = secret_names()
    out = []
    for name, key in sorted(st.get("keys", {}).items()):
        until = key_blocked(st, name, now)
        if until:
            stamp = f" {key['auth_stamp']}" if key.get("blocked") == "key" and "auth_stamp" in key else ""
            out.append(f"key {name} {int(until)} {key.get('blocked', '')}{stamp}")
    for p in CATALOG:
        until, why = provider_block(st, p["id"], now, names)
        if until:
            auth_stamp = next((st["keys"][key]["auth_stamp"] for key in keys_of(p["id"], names)
                               if key_blocked(st, key, now) == AUTH_BLOCK_UNTIL), "")
            out.append(f"block {p['id']} {int(until)} {why}" + (f" {auth_stamp}" if auth_stamp else ""))
    m = measured()
    ranked = sorted((pid for pid in m if pid in BY_ID and m[pid].get("n")),
                    key=lambda pid: (-float(m[pid].get("quality") or 0), float(m[pid].get("p50_ms") or 1e9)))
    out += [f"rank {pid}" for pid in ranked]
    return "".join(line + "\n" for line in out)


def order(pp_order: list[str], now: float | None = None, mode: str = "order") -> tuple[list[str], list[str]]:
    """The providers to try, and the ones skipped because they are out (the
    same rule the cleanup applies to providers-pool)."""
    now = time.time() if now is None else now
    st = load()
    names = secret_names()
    use = [p for p in pp_order if not provider_block(st, p, now, names)[0]]
    skipped = [p for p in pp_order if p not in use]
    if mode == "measured":
        rank = [ln.split()[1] for ln in pool_lines(st, now).splitlines() if ln.startswith("rank ")]
        use.sort(key=lambda p: rank.index(p) if p in rank else len(rank) + pp_order.index(p))
    return use, skipped


def written_block(provider: str, now: float) -> float:
    """The block the cleanup itself read for the provider (providers-pool)."""
    try:
        lines = (state_dir() / "providers-pool").read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0.0
    for ln in lines:
        f = ln.split()
        if len(f) >= 3 and f[0] == "block" and f[1] == provider and f[2].isdigit() and int(f[2]) > now:
            if len(f) < 5 or f[4] == secrets_stamp():
                return float(f[2])
    return 0.0


# ── Saying so ────────────────────────────────────────────────────────────

def when(until: float, now: float) -> str:
    if not until or until == AUTH_BLOCK_UNTIL:
        return ""
    t = time.localtime(until)
    hm = time.strftime("%H:%M", t)
    if time.strftime("%Y-%m-%d", t) == time.strftime("%Y-%m-%d", time.localtime(now)):
        return f"until {hm}"
    if until - now < 2 * 86400:
        return f"until tomorrow {hm}"
    return f"until {time.strftime('%a %H:%M', t)}"


def notice_line(note: str, until: float, now: float) -> str:
    w = when(until, now)
    if note == "backup":
        return f"Cleanup is using the backup model {w or 'for now'}"
    if note == "off":
        return f"Cleanup is off {w or 'for now'}: words are typed as heard"
    if note == "back":
        return "Cleanup is back on the main model"
    return ""


def _notify(summary: str, body: str, urgency: str = "normal") -> None:
    nbin = Path(os.environ.get("KUWAI_ROOT") or Path.home() / ".local/share/kuwai") / "bin/kuwai-notify"
    cmd = [str(nbin)] if os.access(nbin, os.X_OK) else ["notify-send"]
    try:
        subprocess.run(cmd + ["-a", "Voxtype", "-u", urgency, "-i", "dialog-information", summary, body],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def announce(note: str, primary: str, via: str, now: float | None = None, notify=_notify) -> str:
    """Say a change of cleanup state once. `note` is what the take saw:
    "backup" (a backup model cleaned it because the first is out), "off"
    (every provider is out: typed as heard) or "" (nothing out)."""
    now = time.time() if now is None else now
    with _locked():
        st = load()
        last = st.get("notice") or {"state": "normal"}
        until = (provider_block(st, primary, now)[0] or written_block(primary, now)) if note else 0.0
        if note == "off":
            # Back when the first of them is back.
            names = secret_names()
            soon = [u for u in (provider_block(st, p["id"], now, names)[0] or written_block(p["id"], now)
                                for p in CATALOG) if u]
            until = min(soon) if soon else until
        if note in ("backup", "off"):
            if last.get("state") == note and abs(float(last.get("until") or 0) - until) < 120:
                return ""
            line = notice_line(note, until, now)
            st["notice"] = {"state": note, "until": round(until), "at": round(now)}
        elif last.get("state") in ("backup", "off") and via == primary:
            line = notice_line("back", 0, now)
            st["notice"] = {"state": "normal", "at": round(now)}
        else:
            return ""
        save(st, now)
        marker = state_dir() / "providers-notice"
        if st["notice"]["state"] == "normal":
            marker.unlink(missing_ok=True)
        else:
            _write(marker, st["notice"]["state"] + "\n")
    body = {"backup": "Words may need a little more fixing. Shuush Studio → Providers shows what is left.",
            "off": "Add a backup provider in Shuush Studio → Providers to keep cleanup on.",
            "": ""}.get(note, "")
    notify(line, body, "normal")
    return line


# ── What the Studio page shows ───────────────────────────────────────────

def _pct(xs: list[int], q: float) -> int:
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def status(pp_order: list[str] | None = None, now: float | None = None) -> list[dict]:
    """One row per provider: in use or not, its keys, what is left, when it
    resets, measured quality and latency."""
    now = time.time() if now is None else now
    st = load()
    names = secret_names()
    m = measured()
    order_ = pp_order or []
    rows = []
    for p in CATALOG:
        keys = keys_of(p["id"], names)
        until, why = provider_block(st, p["id"], now, names)
        ks = [st.get("keys", {}).get(k) or {} for k in keys]
        today = [k for k in ks if k.get("day") == _day(now)]
        left = ""
        if p["id"] in ("groq", "groq2") or p.get("day_tokens"):
            limit = max([k.get("day_tokens_limit") or p.get("day_tokens") or 0 for k in ks] or [0])
            used = sum(k.get("day_tokens_used") or k.get("tokens") or 0 for k in today)
            if limit and today:
                left = f"~{max(0, limit * len(keys) - used) // 1000}k tokens left today"
        req = [k for k in today if k.get("requests_left") is not None]
        if req:
            left = (left + " · " if left else "") + f"{sum(k['requests_left'] for k in req)} requests left"
        lat = (st.get("latency") or {}).get(p["id"], [])
        meas = m.get(p["id"]) or {}
        if p["secrets"] and not keys:
            state = "no key"
        elif until:
            state = {"quota": "out of quota", "busy": "busy", "limited": "resting", "key": "key refused",
                     "credit": "no credit"}.get(why, "out")
        else:
            state = "ready"
        rows.append({
            "id": p["id"], "label": p["label"], "model": p["model"], "in_use": p["id"] in order_,
            "position": order_.index(p["id"]) + 1 if p["id"] in order_ else 0,
            "state": state, "until": 0 if until == AUTH_BLOCK_UNTIL else round(until),
            "reset": ("when secrets.env changes" if until == AUTH_BLOCK_UNTIL
                      else when(until, now).removeprefix("until ")),
            "left": left, "keys": len(keys), "calls_today": sum(k.get("calls", 0) for k in today),
            "p50_ms": _pct(lat, 0.5), "p95_ms": _pct(lat, 0.95), "live_calls": len(lat),
            "quality": meas.get("quality"), "bench_p50_ms": meas.get("p50_ms"), "measured": meas.get("measured", ""),
            "free": p["free"], "privacy": p["privacy"], "signup": p["signup"],
            "secret": (p["secrets"].replace(r"\d*", "") if p["secrets"] else ""),
        })
    return rows


def configured_order() -> list[str]:
    try:
        text = (conf_dir() / "postprocess.env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    m = re.findall(r'^PP_ORDER="?([^"\n#]*)"?', text, re.M)
    return m[-1].split() if m else []


def _secret(name: str) -> str:
    try:
        text = (conf_dir() / "secrets.env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(rf'^{re.escape(name)}\s*=\s*"?([^"\n]+)"?', text, re.M)
    return m.group(1).strip() if m else ""


def refresh(now: float | None = None) -> None:
    """OpenRouter says how many free requests are left today (GET /key spends none)."""
    now = time.time() if now is None else now
    if key_blocked(load(), "OPENROUTER_API_KEY", now) == AUTH_BLOCK_UNTIL:
        return
    key = _secret("OPENROUTER_API_KEY")
    if not key:
        return
    req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                                 headers={"Authorization": f"Bearer {key}", "User-Agent": "shuush/1"})
    try:
        with urllib.request.urlopen(req, timeout=6) as f:
            data = json.loads(f.read()).get("data") or {}
    except (OSError, ValueError, urllib.error.URLError):
        return
    free = data.get("free_model_daily_requests") or {}
    if not isinstance(free, dict) or "remaining" not in free:
        return
    with _locked():
        st = load()
        k = st.setdefault("keys", {}).setdefault("OPENROUTER_API_KEY", {"provider": "openrouter"})
        if k.get("day") != _day(now):
            k.update(day=_day(now), calls=0, tokens=0, fails=0)
        k["requests_left"], k["requests_limit"] = _int(free.get("remaining")), _int(free.get("limit"))
        k["requests_reset_at"] = round(next_utc_midnight(now))
        if k["requests_left"] == 0:
            _block(k, "quota", next_utc_midnight(now))
        save(st, now)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "record-file" and len(args) >= 3:
        path = Path(args[2])
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 1
        finally:
            path.unlink(missing_ok=True)
        status_, headers, body = parse_header_file(text)
        ms = float(args[3]) if len(args) > 3 and re.fullmatch(r"\d+(\.\d+)?", args[3]) else None
        record(args[0], args[1], status_, headers, body, ms, auth_stamp=args[4] if len(args) > 4 else None)
        return 0
    if cmd == "announce" and len(args) == 3:
        announce(args[0], args[1], args[2])
        return 0
    if cmd == "refresh":
        refresh()
        return 0
    if cmd == "status":
        rows = status(configured_order())
        if "--json" in args:
            print(json.dumps(rows, indent=1))
        else:
            for r in rows:
                pos = f"{r['position']}." if r["position"] else "  "
                extra = " · ".join(x for x in (r["reset"] and f"back {r['reset']}", r["left"],
                                               r["p50_ms"] and f"{r['p50_ms']} ms") if x)
                print(f"{pos:<3} {r['label']:<24} {r['state']:<13} {extra}")
        return 0
    print(f"unknown: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
