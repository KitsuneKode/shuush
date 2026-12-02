#!/usr/bin/env python3
"""A short take dictated at a terminal's shell that sounds like an installed command becomes that
command: "New fetch" / "Neo Fetch" -> "neofetch", "Lazy git" -> "lazygit", "Btop." -> "btop".

The words are joined and lowercased, then matched against the programs on PATH and the first words
of the shell's own history: exactly, or (when words were joined) one or two letters off, and only
when one candidate is clearly closest. Anything else is left for the cleanup.

    shuush_cmdfix.py CLASS TITLE < text     prints the command and exits 0, or prints nothing and exits 1
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_format  # noqa: E402

MAX_WORDS = 4
HISTORY_LINES = 5000


def is_shell(cls: str, title: str) -> bool:
    """A terminal whose front program is the shell, not an agent such as Claude Code or Codex."""
    c = shuush_format._app_name((cls or "").strip().lower())
    if not re.fullmatch(shuush_format._TERMINALS, c or "-"):
        return False
    return not re.search(shuush_format._AGENT_TITLE, (title or "").lower())


def executables(path: str | None = None) -> set[str]:
    names = set()
    for d in (path if path is not None else os.environ.get("PATH", "")).split(":"):
        try:
            with os.scandir(d or ".") as it:
                for e in it:
                    if e.is_file() and os.access(e.path, os.X_OK):
                        names.add(e.name.lower())
        except OSError:
            continue
    return names


def history_commands(path: str | None = None) -> set[str]:
    """First words of the shell's recent commands (zsh extended history, fish, or plain lines)."""
    import shuush_shell_ctx
    path = path or shuush_shell_ctx.history_file()
    if not path:
        return set()
    try:
        with open(path, "rb") as f:
            lines = f.read().decode("utf-8", "replace").splitlines()[-HISTORY_LINES:]
    except OSError:
        return set()
    out = set()
    for line in lines:
        line = re.sub(r"^(: \d+:\d+;|- cmd: )", "", line).strip()
        word = line.split(maxsplit=1)[0] if line else ""
        if re.fullmatch(r"[a-z0-9][a-z0-9._+-]{1,40}", word):
            out.add(word)
    return out


def distance(a: str, b: str, cap: int) -> int:
    """Damerau-Levenshtein (adjacent swaps count once), giving up past cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[-1]


def nearest(word: str, names: set[str]) -> str | None:
    cap = 2 if len(word) >= 10 else 1 if len(word) >= 6 else 0
    if not cap:
        return None
    scored = sorted((distance(word, n, cap), n) for n in names if abs(len(n) - len(word)) <= cap)
    scored = [s for s in scored if s[0] <= cap]
    if not scored or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return scored[0][1]


def fix(text: str, names: set[str]) -> str | None:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9._+-]*", text)
    if not 1 <= len(words) <= MAX_WORDS or re.search(r"[,;:?!]", text):
        return None
    if words[0].lower() in names and len(words) > 1:
        return None
    for k in range(len(words), 0, -1):
        joined = "".join(words[:k]).lower().rstrip(".")
        if len(joined) < 3:
            continue
        rest = [w.rstrip(".").lower() for w in words[k:]]
        if joined in names and (k > 1 or words[0] != joined or text.strip() != joined):
            return " ".join([joined] + rest)
        if k > 1:
            near = nearest(joined, names)
            if near:
                return " ".join([near] + rest)
    return None


def main(argv: list[str]) -> int:
    cls = argv[1] if len(argv) > 1 else ""
    title = argv[2] if len(argv) > 2 else ""
    if not is_shell(cls, title):
        return 1
    out = fix(sys.stdin.read().strip(), executables() | history_commands())
    if not out:
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
