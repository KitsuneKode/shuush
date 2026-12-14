"""The cleanup failover chain (PP_ORDER in postprocess.env) and its keys."""
from __future__ import annotations

from . import store

PROVIDERS: list[dict[str, str]] = [
    {"id": "local", "label": "Local Ollama", "model": "S1-mini by Superwhisper, on the CPU", "secret": ""},
    {"id": "groq", "label": "Groq", "model": "qwen/qwen3.8-27b", "secret": "GROQ_API_KEY"},
    {"id": "groq2", "label": "Groq (second key)", "model": "qwen/qwen3.8-27b", "secret": "GROQ_API_KEY2"},
    {"id": "openrouter", "label": "OpenRouter", "model": "gemma-4-31b-it:free", "secret": "OPENROUTER_API_KEY"},
    {"id": "opencode", "label": "OpenCode", "model": "deepseek-v4.1-flash", "secret": "OPENCODE_API_KEY"},
    {"id": "cerebras", "label": "Cerebras", "model": "qwen-3.8-27b", "secret": "CEREBRAS_API_KEY"},
    {"id": "mistral", "label": "Mistral", "model": "mistral-small-latest", "secret": "MISTRAL_API_KEY"},
]
BY_ID = {p["id"]: p for p in PROVIDERS}


def order() -> list[str]:
    seen: list[str] = []
    for p in store.read_env_flag("PP_ORDER", "local").split():
        if p in BY_ID and p not in seen:
            seen.append(p)
    return seen


def save(new: list[str]) -> list[str]:
    """Write the chain; returns the old one for undo."""
    old = order()
    store.write_env_flag("PP_ORDER", " ".join(new), quoted=True)
    return old


def moved(cur: list[str], pid: str, to: int) -> list[str]:
    if pid not in cur:
        return cur
    out = [p for p in cur if p != pid]
    out.insert(max(0, min(len(out), to)), pid)
    return out


def toggled(cur: list[str], pid: str) -> list[str] | None:
    """The chain with pid added at the end or removed; None when it would leave nothing."""
    if pid in cur:
        return None if len(cur) == 1 else [p for p in cur if p != pid]
    return cur + [pid]


def is_offline() -> bool:
    return store.read_env_flag("PP_OFFLINE", "0").lower() in ("1", "on", "true", "yes")


def offline(on: bool) -> list[str]:
    """Pin cleanup to the local model (PP_OFFLINE: edits, speculation and
    re-cleaning too), or bring back the chain from before."""
    store.write_env_flag("PP_OFFLINE", "1" if on else "0")
    cur = order()
    if on:
        if cur and cur != ["local"]:
            store.write_env_flag("PP_ORDER_PREV", " ".join(cur), quoted=True)
        return ["local"]
    prev = store.read_env_flag("PP_ORDER_PREV", "local groq openrouter").split()
    return [p for p in prev if p in BY_ID] or ["local"]


def ready(pid: str, keys: set[str] | None = None) -> bool:
    p = BY_ID[pid]
    return not p["secret"] or p["secret"] in (store.configured_secret_keys() if keys is None else keys)
