"""The dictation view's local history and clipboard actions."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voxtype_reclean import run_reclean, update_history_entry
from voxtype_storage import (atomic_write, cleanup_provenance, dictation_row, history_id,
                             history_lines, locked, needs_cleanup)


def copy_text(text):
    try:
        return subprocess.run(
            ["wl-copy", "--sensitive", "--type", "text/plain"], input=text.encode(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def list_items(rows):
    result = {}
    for row in reversed(rows):
        key = history_id(row)
        if key in result:
            continue
        text = row.get("clean") or row.get("raw") or ""
        result[key] = {
            "id": key, "ts": row.get("ts") or "", "preview": text[:400],
            "chars": len(text), "hasRaw": bool(row.get("raw")), "hasClean": bool(row.get("clean")),
            "retry": bool(row.get("raw")) and needs_cleanup(row),
            "status": "Re-cleaned" if row.get("original_clean", text) != text else cleanup_provenance(row)[0],
        }
    return list(result.values())


def retry_item(path, row):
    raw = row.get("raw")
    if not raw or not needs_cleanup(row):
        return False
    mode = row.get("mode") or "default"
    if not isinstance(mode, str):
        return False
    with tempfile.TemporaryDirectory(prefix="shuush-history-") as runtime:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VOXTYPE_", "PP_"))}
        env.update(XDG_RUNTIME_DIR=runtime, PP_HISTORY_RETRY="1")
        ok, clean = run_reclean(raw, mode, env=env, timeout=120)
    if not ok or clean == (row.get("clean") or "").strip():
        return False
    return update_history_entry(path, {**row, "history_id": history_id(row)}, clean, retry=True)


def main():
    parser = argparse.ArgumentParser(prog="shuush history")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("clear")
    for name in ("copy", "retry", "delete"):
        action = actions.add_parser(name)
        action.add_argument("id")
        if name == "copy":
            action.add_argument("field", choices=("raw", "clean"))
    args = parser.parse_args()
    path = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "voxtype/history.jsonl"
    if args.action in ("clear", "delete"):
        with locked(path):
            lines = list(history_lines(path))
            kept = [line for line, row in lines if not dictation_row(row)
                    or (args.action == "delete" and history_id(row) != args.id)]
            if len(kept) < len(lines):
                atomic_write(path, "".join(kept))
                return 0
        return int(args.action == "delete")

    rows = [row for _, row in history_lines(path) if dictation_row(row)]
    if args.action == "list":
        json.dump(list_items(rows), sys.stdout, ensure_ascii=True)
        return 0
    row = next((row for row in reversed(rows) if history_id(row) == args.id), None)
    if row is None:
        return 1
    if args.action == "retry":
        return int(not retry_item(path, row))
    text = row.get(args.field)
    return int(not text or not copy_text(text))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError:
        sys.exit("Could not access dictation history")
