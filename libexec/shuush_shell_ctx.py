#!/usr/bin/env python3
"""What a terminal's shell is working on, for a take dictated into it: its folder and git branch,
the names in that folder, the project's script names and the names of recently run commands.

Any terminal (Ghostty has no way to read its screen): the shell is found under the window's process
in /proc. One terminal process can hold many shells (Ghostty, kitty --single-instance); the one whose
terminal was used last is the one being dictated into. Never the commands' arguments (they can hold
secrets), never file contents.

    shuush_shell_ctx.py WINDOW_PID           prints a few short lines, or nothing
    shuush_shell_ctx.py --terms WINDOW_PID   prints the same names as a JSON list, for the speech
                                             model's vocabulary ([] when no shell is found)
"""
import json
import os
import re
import sys

SHELLS = {"zsh", "bash", "fish", "sh", "nu", "dash", "ksh", "xonsh", "elvish"}
MAX_FILES = 40
MAX_SCRIPTS = 20
MAX_COMMANDS = 25
HISTORY_LINES = 400
NOISE = {"export", "unset", "alias", "unalias", "source", "eval", "exit", "set", "history", "clear"}


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def children_map() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        stat = _read(f"/proc/{name}/stat")
        try:
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    return kids


def shells_under(pid: int, kids: dict[int, list[int]] | None = None) -> list[int]:
    kids = kids if kids is not None else children_map()
    out, todo, seen = [], [pid], set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        for c in kids.get(p, []):
            if _read(f"/proc/{c}/comm").strip() in SHELLS:
                out.append(c)
            else:
                todo.append(c)
    return out


def last_used(shells: list[int]) -> int | None:
    """The shell on the terminal written or read most recently."""
    best, when = None, -1.0
    for s in shells:
        try:
            tty = os.readlink(f"/proc/{s}/fd/0")
            st = os.stat(tty)
        except OSError:
            continue
        t = max(st.st_mtime, st.st_atime)
        if tty.startswith("/dev/pts/") and t > when:
            best, when = s, t
    return best


def git_branch(cwd: str) -> str:
    d = cwd
    while d and d != "/":
        head = os.path.join(d, ".git")
        if os.path.isfile(head):
            m = re.match(r"gitdir: (.+)", _read(head).strip())
            head = os.path.join(d, m.group(1)) if m else head
        head_file = os.path.join(head, "HEAD")
        if os.path.isfile(head_file):
            ref = _read(head_file).strip()
            return ref.rsplit("/", 1)[-1] if ref.startswith("ref:") else ref[:8]
        d = os.path.dirname(d)
    return ""


def names(cwd: str) -> list[str]:
    try:
        with os.scandir(cwd) as it:
            entries = sorted((e for e in it if not e.name.startswith(".")), key=lambda e: e.name.lower())
    except OSError:
        return []
    out = []
    for e in entries[:MAX_FILES]:
        try:
            out.append(e.name + ("/" if e.is_dir() else ""))
        except OSError:
            continue
    return out


def scripts(cwd: str) -> list[str]:
    out: list[str] = []
    try:
        pkg = json.loads(_read(os.path.join(cwd, "package.json")) or "{}")
        if isinstance(pkg.get("scripts"), dict):
            out += list(pkg["scripts"])
    except (ValueError, AttributeError):
        pass
    for name in ("Makefile", "makefile", "GNUmakefile"):
        out += re.findall(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", _read(os.path.join(cwd, name)), re.M)
    for name in ("justfile", "Justfile", ".justfile"):
        out += re.findall(r"^([A-Za-z0-9][A-Za-z0-9_-]*)(?:\s[^:\n]*)?:(?!=)", _read(os.path.join(cwd, name)), re.M)
    seen: list[str] = []
    for s in out:
        if s not in seen and s not in (".PHONY",):
            seen.append(s)
    return seen[:MAX_SCRIPTS]


def history_file(shell_pid: int | None = None) -> str | None:
    """The shell's history: $HISTFILE when exported, else the usual places (zsh under the shell's own
    ZDOTDIR first), the most recently written one."""
    if os.environ.get("HISTFILE"):
        return os.environ["HISTFILE"]
    home = os.path.expanduser("~")
    zdot = []
    if shell_pid:
        env = _read(f"/proc/{shell_pid}/environ").split("\0")
        zdot = [v.split("=", 1)[1] for v in env if v.startswith("ZDOTDIR=")]
    zdot.append(os.environ.get("ZDOTDIR") or os.path.join(home, ".config/zsh"))
    candidates = [os.path.join(z, ".zsh_history") for z in zdot] + [
        os.path.join(home, f) for f in (".zsh_history", ".histfile", ".bash_history", ".local/share/fish/fish_history")]
    found = [c for c in candidates if os.path.isfile(c)]
    return max(found, key=os.path.getmtime) if found else None


def recent_commands(history: str | None = None, shell_pid: int | None = None) -> list[str]:
    path = history or history_file(shell_pid)
    lines = _read(path).splitlines()[-HISTORY_LINES:] if path else []
    out: list[str] = []
    for line in reversed(lines):
        line = re.sub(r"^(: \d+:\d+;|- cmd: )", "", line).strip()
        word = line.split(maxsplit=1)[0] if line else ""
        if re.fullmatch(r"[a-z0-9][a-z0-9._+-]{1,40}", word) and word not in out and word not in NOISE:
            out.append(word)
        if len(out) >= MAX_COMMANDS:
            break
    return out


def describe(cwd: str, history: str | None = None, shell_pid: int | None = None) -> str:
    home = os.path.expanduser("~")
    shown = "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + "/") else cwd
    branch = git_branch(cwd)
    lines = [f"shell folder: {shown}" + (f" (git branch {branch})" if branch else "")]
    if files := names(cwd):
        lines.append("files here: " + " ".join(files))
    if s := scripts(cwd):
        lines.append("project scripts: " + " ".join(s))
    if c := recent_commands(history, shell_pid):
        lines.append("recent commands: " + " ".join(c))
    return "\n".join(lines)


MAX_TERMS = 48


def terms(cwd: str, history: str | None = None, shell_pid: int | None = None) -> list[str]:
    """Words worth hearing right at this prompt: command and script names, the branch's words, and
    file and folder names without their extensions."""
    out: list[str] = []
    branch = git_branch(cwd)
    words = recent_commands(history, shell_pid) + scripts(cwd) + re.split(r"[/_-]", branch)
    words += [re.sub(r"\.[A-Za-z0-9]{1,5}$", "", n.rstrip("/")) for n in names(cwd)]
    for w in words:
        w = w.strip()
        if 3 <= len(w) <= 30 and not w.isdigit() and w not in out:
            out.append(w)
    return out[:MAX_TERMS]


def main(argv: list[str]) -> int:
    as_terms = len(argv) > 1 and argv[1] == "--terms"
    if as_terms:
        argv = argv[1:]
    try:
        pid = int(argv[1])
    except (IndexError, ValueError):
        if as_terms:
            print("[]")
        return 1
    shell = last_used(shells_under(pid))
    try:
        cwd = os.readlink(f"/proc/{shell}/cwd") if shell is not None else ""
    except OSError:
        cwd = ""
    if as_terms:
        print(json.dumps(terms(cwd, shell_pid=shell) if cwd else []))
        return 0 if cwd else 1
    if not cwd:
        return 1
    print(describe(cwd, shell_pid=shell))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
