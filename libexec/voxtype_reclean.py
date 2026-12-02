"""Run cleanup offline and persist reviewed history edits."""
import difflib
import os
import re
import subprocess
from pathlib import Path

from voxtype_storage import dictation_row, needs_cleanup, update_history

SCRIPTS = Path(__file__).resolve().parent


def _swap_tokens(s: str) -> tuple[list[str], list[str]]:
    keys, orig = [], []
    for t in s.split():
        cleaned = t.strip(".,;:!?\"'()[]{}")
        k = re.sub(r"[^\w'.+-]", "", cleaned).lower().strip(".")
        if k:
            keys.append(k)
            orig.append(cleaned or k)
    return keys, orig


def compute_swaps(raw: str, clean: str, mode: str = "default") -> list[str]:
    if mode == "command":
        return []
    a, _ = _swap_tokens(raw)
    b, b_orig = _swap_tokens(clean)
    swaps = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "replace":
            swaps.append(f"{' '.join(a[i1:i2])} -> {' '.join(b_orig[j1:j2])}")
    return swaps


def run_reclean(
    raw: str,
    mode: str,
    script: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 25.0,
) -> tuple[bool, str]:
    """Run voxtype-postprocess.sh <mode> on raw text without touching clipboard or history."""
    pp = (SCRIPTS / "voxtype-postprocess.sh") if script is None else script
    run_env = dict(os.environ if env is None else env)
    run_env["PP_KEEP_ON_CLIPBOARD"] = "0"
    run_env["PP_NO_HISTORY"] = "1"
    run_env["PP_REPLAY_LOCAL"] = "1"
    run_env["VOXTYPE_STREAM_OUTPUT"] = "0"
    try:
        proc = subprocess.run(
            [str(pp), mode],
            input=raw,
            text=True,
            capture_output=True,
            env=run_env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "Re-clean timed out"
    except OSError as exc:
        return False, f"Could not run postprocess: {exc}"
    if proc.returncode != 0:
        return False, f"Postprocess failed (exit {proc.returncode})"
    out = proc.stdout.strip()
    if not out:
        return False, "Postprocess returned empty output"
    return True, out


def update_history_entry(
    history_path: Path,
    entry: dict,
    new_clean: str,
    new_mode: str | None = None,
    *,
    retry: bool = False,
) -> bool:
    """Atomically update a matching entry in history.jsonl with new cleaned text and mode."""
    def changes(row):
        if retry and (not dictation_row(row) or not needs_cleanup(row) or row.get("clean") != entry.get("clean")):
            return None
        mode = new_mode or row.get("mode") or "default"
        return {"clean": new_clean, "mode": mode,
                "chars": len(new_clean),
                "original_clean": row.get("original_clean", row.get("clean", "")),
                "swaps": compute_swaps(row.get("raw", ""), new_clean, mode)}
    return update_history(history_path, entry, changes)
