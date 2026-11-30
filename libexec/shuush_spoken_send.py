#!/usr/bin/env python3
"""A spoken "send" at the very end of a dictation: typed without it, then Enter.

    shuush_spoken_send.py decide TAKE_DIR    stdin: the take's text (cleaned)
                                             stdout: "send" or "keep", a newline, the text to type

Like Wispr Flow: "…I'm not sure about this. Send." types "…I'm not sure about this." and
presses Enter, as a tap of the Do key would (shuush_do.send_after: once, only into the
window the take went into while it still has focus, in kitty only into the take's own pane).

The trigger is the take's last sentence and nothing else, after a full stop, a question
mark, an exclamation mark or an ellipsis, with words before it: "Send.", "Send it.", "Send
that.", "Press enter.", "Hit enter.". Everything else is words: "Please send.", "Did you
send?", "Click send.", "Send the report.", "Send. Then wait.", "the word “send.”", "Send."
alone (a tap of the Do key sends a take already typed).

Never active (the words are typed as they are) when PP_SPOKEN_SEND=0, in a field that may
be private (the take's privacy is not known, or it was marked private), or in a terminal
unless an agent runs in front of the take's pane (Enter at a shell prompt runs a command,
and over any other running command it answers it).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TRIGGER = re.compile(
    r"^(?P<keep>.*?\S[.!?…])[\"”’')\]]*\s+(?P<said>send(?:\s+(?:it|that))?|(?:press|hit)\s+(?:enter|return))\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL)


def split(text: str) -> tuple[str, bool]:
    """(the text without a trailing spoken send, whether there was one)."""
    t = text or ""
    m = TRIGGER.match(t.rstrip())
    if not m:
        return t, False
    keep = t[:m.end("keep")]
    tail = t[m.end("keep"):m.start("said")]
    keep += re.sub(r"\s+$", "", tail)
    if not re.search(r"[A-Za-z0-9]", keep):
        return t, False
    return keep, True


def setting_on() -> bool:
    import shuush_speed
    return shuush_speed.setting("PP_SPOKEN_SEND", "1").strip() != "0"


def privacy_known(take_dir: Path) -> bool:
    if (take_dir / "pp_private").exists():
        return False
    try:
        return (take_dir / "privacy").read_text(encoding="utf-8").strip().startswith("known")
    except OSError:
        return False


def decide(text: str, take_dir: Path) -> tuple[str, str]:
    """("send" | "keep", the text to type)."""
    kept, said = split(text)
    if not said or not setting_on() or not take_dir.is_dir() or not privacy_known(take_dir):
        return "keep", text
    import shuush_do
    import shuush_reliability as rel
    win = rel._take_window(take_dir)
    cls = str(win.get("class") or "")
    if not cls or not win.get("address"):
        return "keep", text
    if shuush_do.is_terminal(cls):
        pane = shuush_do._read(take_dir / "kitty_pane")
        if not shuush_do.agent_in(win, pane or None):
            return "keep", text
    return "send", kept


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "decide":
        verdict, out = decide(sys.stdin.read(), Path(argv[1]))
        sys.stdout.write(verdict + "\n" + out)
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
