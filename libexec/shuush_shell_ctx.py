#!/usr/bin/env python3
"""What a terminal's shell is working on, for a take dictated into it: its folder and git branch,
the names in that folder, the project's script names and the names of recently run commands.

Any terminal (Ghostty has no way to read its screen): the shell is found under the window's process
in /proc. Kitty supplies the captured pane's process and PTY. For terminals without a pane
identity, the most recently active shell remains the fallback. Never the commands' arguments (they can hold
secrets), never file contents.

    shuush_shell_ctx.py WINDOW_PID           prints a few short lines, or nothing
    shuush_shell_ctx.py --terms WINDOW_PID   prints the same names as a JSON list, for the speech
                                             model's vocabulary ([] when no shell is found)
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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


def shell_in_pane(root: int, tty: str) -> int | None:
    """Resolve a shell only inside the snapshotted pane and on its exact PTY."""
    from voxtype_screen_ctx import tty_state

    if not re.fullmatch(r"/dev/pts/[0-9]+", tty) or tty_state(root, captured_tty=tty)[0] != "text":
        return None
    try:
        if os.readlink(f"/proc/{root}/fd/0") != tty:
            return None
    except OSError:
        return None
    candidates = [root] if _read(f"/proc/{root}/comm").strip() in SHELLS else shells_under(root)
    for candidate in candidates:
        try:
            if os.readlink(f"/proc/{candidate}/fd/0") == tty:
                return candidate
        except OSError:
            continue
    return None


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


def pane_history(pid: int) -> str:
    """Use only the captured shell's exported history path, if any."""
    env = _read(f"/proc/{pid}/environ").split("\0")
    path = next((item.partition("=")[2] for item in env if item.startswith("HISTFILE=")), "")
    return path if os.path.isabs(path) else ""


def history_file(shell_pid: int | None = None) -> str | None:
    """The shell's history: $HISTFILE when exported, else the usual places (zsh under the shell's own
    ZDOTDIR first), the most recently written one."""
    if os.environ.get("HISTFILE"):
        return os.environ["HISTFILE"]
    home = os.path.expanduser("~")
    zdot = []
    if shell_pid:
        env = _read(f"/proc/{shell_pid}/environ").split("\0")
        histfile = next((v.partition("=")[2] for v in env if v.startswith("HISTFILE=")), "")
        if histfile and os.path.isabs(histfile):
            return histfile
        zdot = [v.split("=", 1)[1] for v in env if v.startswith("ZDOTDIR=")]
    zdot.append(os.environ.get("ZDOTDIR") or os.path.join(home, ".config/zsh"))
    candidates = [os.path.join(z, ".zsh_history") for z in zdot] + [
        os.path.join(home, f) for f in (".zsh_history", ".histfile", ".bash_history", ".local/share/fish/fish_history")]
    found = [c for c in candidates if os.path.isfile(c)]
    return max(found, key=os.path.getmtime) if found else None


def recent_commands(history: str | None = None, shell_pid: int | None = None) -> list[str]:
    path = history_file(shell_pid) if history is None else history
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
    pinned = len(argv) == 5 and argv[2] == "--pane"
    if pinned:
        shell = shell_in_pane(int(argv[3]), argv[4]) if argv[3].isdigit() else None
    else:
        shell = last_used(shells_under(pid))
    try:
        cwd = os.readlink(f"/proc/{shell}/cwd") if shell is not None else ""
    except OSError:
        cwd = ""
    history = pane_history(shell) if pinned and shell is not None else None
    if as_terms:
        print(json.dumps(terms(cwd, history=history, shell_pid=shell) if cwd else []))
        return 0 if cwd else 1
    if not cwd:
        return 1
    print(describe(cwd, history=history, shell_pid=shell))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
