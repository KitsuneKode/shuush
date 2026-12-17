"""Shared transactions for Shuush's history and correction writers."""
import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def locked(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The sibling inode stays stable when a writer replaces the data file.
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def atomic_write(path, text, *, durable=False):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
        if durable:
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def history_lines(path):
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                yield line, row if isinstance(row, dict) else None
    except FileNotFoundError:
        return


def dictation_row(row):
    return bool(isinstance(row, dict) and row.get("mode") != "command" and row.get("kind") != "command"
                and row.get("via") != "private"
                and all(row.get(k) not in ("private", "private_not_inserted") for k in ("disposition", "outcome"))
                and not any(row.get(k) for k in ("private", "redacted", "deleted"))
                and any(isinstance(row.get(k), str) and row[k].strip() for k in ("raw", "clean")))


def history_id(row):
    if row.get("history_id"):
        return row["history_id"]
    identity = json.dumps([row.get(k) for k in ("take_id", "ts", "raw")], ensure_ascii=True)
    return hashlib.sha256(identity.encode()).hexdigest()


def update_history(path, entry, changes):
    with locked(path):
        if not path.exists():
            return False
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for i in reversed(range(len(lines))):
            try:
                row = json.loads(lines[i])
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if entry.get("history_id"):
                matches = history_id(row) == entry["history_id"]
            elif entry.get("take_id"):
                matches = row.get("take_id") == entry["take_id"]
            else:
                matches = all(row.get(k) == entry.get(k) for k in ("ts", "raw"))
            if matches:
                if row.get("deleted"):
                    return False
                update = changes(row)
                if update is None:
                    return False
                row.update(update)
                lines[i] = json.dumps(row, ensure_ascii=False)
                atomic_write(path, "\n".join(lines) + "\n")
                return True
        return False


# Existing history rows still carry their original route, even without a model ID.
CLEANUP_REASONS = {
    "budget": "Cleanup ran out of time",
    "provider_blocked": "A provider was unavailable or rate limited",
    "primary_blocked": "Primary provider was unavailable or rate limited",
    "primary_slow": "Primary provider timed out",
    "rejected": "A model reply failed the transcript checks",
    "unavailable": "No model returned a usable reply",
    "worker_failed": "Cleanup did not finish",
    "model_disabled": "Model disabled for this destination",
    "user_skipped": "Cleanup skipped on request",
    "partial": "The end was typed as heard after the model stopped",
    "route_rules": "Short take: the rules were enough",
    "terminal_command": "A shell command, typed exactly",
}
# The route chose these on purpose: nothing failed.
ROUTED_REASONS = frozenset({"", "model_disabled", "user_skipped", "route_rules", "terminal_command"})
PROVIDER_NAMES = {"groq": "Groq", "groq2": "Groq", "openrouter": "OpenRouter", "cerebras": "Cerebras",
                  "mistral": "Mistral", "opencode": "OpenCode"}
TYPED_RAW_ROUTES = frozenset({"passthrough", "skip", "short", "raw"})


def cleanup_provenance(row):
    via = row.get("via") or ""
    reason = CLEANUP_REASONS.get(row.get("cleanup_reason", ""), "")
    if not via:
        return "Cleanup unknown", "This take has no cleanup record"
    if via in TYPED_RAW_ROUTES:
        default_reason = {"skip": "Fast path or cleanup skipped", "short": "Short or numbers-only take",
                          "raw": "Cleanup bypassed"}.get(via, "No usable cleanup was recorded")
        label = "Cleaned by local rules" if via in {"skip", "short"} and not needs_cleanup(row) else "Typed as heard"
        return label, reason or default_reason
    if via == "rules":
        if model_failed(row):
            # The pill's ending for this take reads "cleanup is off".
            return "Typed as heard, after local rules", reason
        return "Cleaned by local rules", reason
    if via == "snippet":
        return "Expanded snippet", reason
    if via == "spec":
        return "Cleaned while recording", reason
    provider = via.removesuffix("-partial")
    model = row.get("model") or "model unrecorded"
    if provider == "local":
        label = f"Cleaned on this computer · {model}"
    elif provider in PROVIDER_NAMES:
        label = f"Cleaned by {PROVIDER_NAMES[provider]} (cloud) · {model}"
    else:
        label = f"{provider} · {model}"
    if row.get("cleanup_note") == "backup":
        label += " · backup cleanup"
    if via.endswith("-partial"):
        return label, reason or CLEANUP_REASONS["partial"]
    return label, reason


def model_failed(row):
    return row.get("cleanup_reason", "") not in ROUTED_REASONS


def needs_cleanup(row):
    via = row.get("via") or ""
    if row.get("original_clean", row.get("clean")) != row.get("clean"):
        return False
    if via in {"passthrough", "raw"} or via.endswith("-partial"):
        return True
    if via == "rules":
        return model_failed(row)
    if via in {"short", "skip"}:
        # The gate may have applied a repair before it decided to skip the model.
        return (row.get("raw") or "").strip() == (row.get("clean") or "").strip()
    return False
