#!/usr/bin/env python3
"""Edit the highlighted text by voice from the Do key: hold it and say "make this more
formal", "shorter", "fix the grammar", "translate this to Hindi", "turn this into bullets".

A grammar module of shuush_do's router (asked after the agents, before the desktop). The
words go through the same edit as the Super+Ctrl+E command take: voxtype-postprocess.sh
in command mode, the highlighted text (the primary selection) as its <selection>, and the
result typed over the selection in the window the take began in.

Never without a selection ("Select something first"), never in a terminal (typing there
replaces nothing), never over a field that may be private, and only while that window
still has focus. "Shorter" is also a window command: it is an edit only when something
is selected.
"""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_command as grammar  # noqa: E402

SELECTION_MAX = 12000
REAL = ("hyprland", "sway", "niri")
EDIT_TIMEOUT_S = 14
PASTE_OVER_CHARS = 300

LANGS = ("hindi english bengali assamese marathi tamil telugu kannada malayalam gujarati punjabi urdu odia "
         "nepali sanskrit spanish french german italian portuguese dutch russian japanese chinese mandarin "
         "korean arabic turkish persian indonesian vietnamese thai polish swedish greek hebrew").split()
_LANG = "(?:" + "|".join(LANGS) + ")"
_DEIX = (r"(?:this|it|that|these|those|the (?:selection|selected text|text|paragraph|sentence|message|email|reply|"
         r"line|lines|list|bit|part|section|draft|note)|(?:this|that) (?:text|paragraph|sentence|message|email|reply|"
         r"line|bit|part|section|draft|note|one))")
_STYLE = (r"(?:formal|casual|informal|professional|polite|friendly|concise|direct|confident|clear|simple|"
          r"detailed|persuasive|neutral|diplomatic|cheerful|warm|serious|playful|positive|assertive|humble|"
          r"natural|fluent|readable|specific|technical)")
_COMPARE = (r"(?:shorter|longer|simpler|clearer|friendlier|nicer|politer|warmer|tighter|punchier|crisper|briefer|"
            r"smoother|stronger|softer|kinder|calmer|better)")
_DEGREE = r"(?:(?:a (?:bit|little|lot)|much|way|slightly|even) )?"
_ADJ = rf"(?:{_DEGREE}(?:more|less) {_STYLE}(?: and (?:more |less )?{_STYLE})?|{_DEGREE}{_COMPARE}(?: and {_COMPARE})?)"
_SHAPE = (r"(?:a (?:list|bulleted list|bullet list|numbered list|table|paragraph|single paragraph|tweet|"
          r"summary|haiku|title|heading|checklist|to do list)|an (?:email|outline|update)|(?:bullets|bullet points|"
          r"one paragraph|two paragraphs|lowercase|uppercase|title case|sentence case|plain english|simple english|"
          r"plain text|full sentences|points|steps))")
_FREE = r"(?: [a-z0-9']+){1,8}"

# Whole utterances only (after shuush_command.normalise). Each: (pattern, kind).
PATTERNS: list[tuple[re.Pattern, str]] = [(re.compile(p), k) for p, k in [
    (rf"(?:make|keep|get) (?:{_DEIX} )?{_ADJ}", "style"),
    (rf"(?:make|turn|convert|change|format|rewrite|put|reformat) {_DEIX} (?:into|to|as|in|in to) {_SHAPE}", "shape"),
    (rf"(?:make|turn) {_DEIX} {_SHAPE}", "shape"),
    (rf"(?:bulletize|bullet|listify) {_DEIX}", "shape"),
    (rf"(?:translate|convert|change|turn|put|rewrite|write)(?: {_DEIX})?(?: (?:to|into|in|in to))? {_LANG}", "translate"),
    (rf"say (?:{_DEIX} )?in {_LANG}", "translate"),
    (r"fix (?:the |my |any )?(?:grammar|spelling|typos?|punctuation|wording|tone|capitali[sz]ation|"
     r"grammar and spelling|spelling and grammar|grammar and punctuation)"
     rf"(?: (?:in|of) {_DEIX}| here)?", "fix"),
    (rf"fix {_DEIX}(?: up)?", "fix"),
    (rf"(?:correct|check) (?:the )?(?:grammar|spelling)(?: (?:in|of) {_DEIX})?", "fix"),
    (rf"(?:proofread|polish|tidy up|clean up|tighten up|tighten|simplify|shorten|condense|expand on|expand|"
     rf"summari[sz]e|rephrase|reword|rewrite|paraphrase|soften|improve|edit) {_DEIX}(?: up)?(?:{_FREE})?", "rewrite"),
    (rf"(?:tidy|clean|tighten|smooth|punch) {_DEIX} up", "rewrite"),
    (rf"(?:tone|dial) {_DEIX} (?:down|up)", "style"),
    (rf"(?:say|write|put|phrase|word) {_DEIX} (?:more |less )?(?:politely|formally|casually|nicely|kindly|"
     rf"professionally|simply|clearly|briefly|differently|better|diplomatically)", "style"),
    (r"(?:proofread|rephrase|reword|summari[sz]e|simplify|paraphrase)", "rewrite"),
    (rf"{_ADJ}", "style"),
]]
# Bare words the desktop also says ("shorter": the window): an edit only over a selection.
SHARED = frozenset({"shorter", "longer", "better"})


def parse(text: str) -> dict | None:
    """{"verb": "edit", "kind", "instruction"} when the whole utterance asks to edit the
    selection, else None."""
    t = grammar.normalise(text)
    if not t or len(t.split()) > 14:
        return None
    for pat, kind in PATTERNS:
        if pat.fullmatch(t):
            return {"verb": "edit", "kind": kind, "instruction": instruction(text, t), "shared": t in SHARED}
    return None


def instruction(text: str, t: str) -> str:
    """What the edit is asked: the words as said (a language keeps its capital), as a request."""
    words = t.split()
    out = " ".join(w.capitalize() if w in LANGS else w for w in words)
    if out in SHARED or re.fullmatch(_ADJ, t):
        out = "make this " + out
    return out[:1].upper() + out[1:]


def read_selection() -> str:
    """The highlighted text (the primary selection), never a password manager's."""
    try:
        types = subprocess.run(["wl-paste", "--primary", "--list-types"], capture_output=True, text=True,
                               timeout=0.4)
        if types.returncode != 0 or "x-kde-passwordManagerHint" in types.stdout.split():
            return ""
        p = subprocess.run(["wl-paste", "--primary", "--no-newline"], capture_output=True, timeout=0.4)
    except (OSError, subprocess.SubprocessError):
        return ""
    if p.returncode != 0:
        return ""
    return p.stdout[:SELECTION_MAX * 4].decode("utf-8", errors="replace")[:SELECTION_MAX]


def run_edit(instruction_text: str, selection: str, d: Path, take: str) -> str:
    """The Super+Ctrl+E edit, without the recording: the cleanup's command mode, in this
    take's directory (its window, and the selection as command_selection)."""
    try:
        d.mkdir(parents=True, exist_ok=True)
        f = d / "command_selection"
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(selection)
    except OSError:
        return ""
    env = dict(os.environ, PP_WORKER_CLEANUP="1", PP_TAKE_DIR_OVERRIDE=str(d), PP_TAKE_ID_OVERRIDE=take,
               VOXTYPE_STREAM_OUTPUT="0")
    script = Path(__file__).with_name("voxtype-postprocess.sh")
    try:
        p = subprocess.run(["bash", str(script), "command"], input=instruction_text, capture_output=True,
                           text=True, timeout=EDIT_TIMEOUT_S, env=env)
    except (OSError, subprocess.SubprocessError):
        return ""
    finally:
        with contextlib.suppress(OSError):
            (d / "command_selection").unlink()
    return p.stdout if p.returncode == 0 else ""


def type_over(text: str, rt: Path) -> bool:
    """Typed (a long result pasted) into the focused field, replacing the selection."""
    import shuush_deliver as dl
    env = dl.load_pp_env()
    if len(text) > PASTE_OVER_CHARS:
        keep = env.get("PP_KEEP_ON_CLIPBOARD", "1") != "0"
        ok, _, _ = dl.paste_text(text, rt, env, app_family="", toml_doc=dl.read_voxtype_toml(),
                                 keep_on_clipboard=keep)
        return ok
    return dl.type_text(text, env)[0]


def route(text: str, ctx: dict) -> dict | None:
    p = parse(text)
    if p is None:
        return None
    do = ctx["do"]
    rt, ad, win, take = ctx["rt"], ctx["ad"], ctx["win"] or {}, ctx["take"]
    cls = str(win.get("class") or "")
    addr = str(win.get("address") or "")
    say = "Edit" if p["kind"] != "translate" else "Translate"
    if ctx["private"]:
        return None if p["shared"] else do.emit("not", take, cls, rt=rt, verb="edit", say="Can’t edit in this field")
    if do.is_terminal(cls):
        return None if p["shared"] else do.emit("not", take, cls, rt=rt, verb="edit", say="Not in a terminal")
    # A desk that reads no selection (a test's) has none.
    reader = getattr(ad, "selection", None) or (read_selection if ad.name in REAL else (lambda: ""))
    selection = reader()
    if not selection.strip():
        return None if p["shared"] else do.emit("not", take, cls, rt=rt, verb="edit", say="Select something first")
    if not addr or not ad.valid(addr):
        return do.emit("not", take, cls, rt=rt, verb="edit", say="Not done · no window had focus")
    do.emit("hearing", take, cls, rt=rt, verb="edit", say="Editing…" if say == "Edit" else "Translating…")
    d = rt / "takes" / take if take.isdigit() else rt / "takes" / "edit"
    out = run_edit(p["instruction"], selection, d, take)
    if not out.strip():
        return do.emit("failed", take, cls, "no edit came back", rt=rt, verb="edit", say="Edit didn’t run · text unchanged")
    if ad.focused() != addr:
        return do.emit("not", take, cls, rt=rt, verb="edit", say="Not typed · focus moved")
    if not type_over(out, rt):
        return do.emit("failed", take, cls, "typing failed", rt=rt, verb="edit", say="Couldn’t type the edit")
    return do.emit("did", take, cls, rt=rt, verb="edit", say="Edited" if say == "Edit" else "Translated")


def act(plan: dict, rt: Path, ad, take: str = "", do=None) -> dict | None:
    """Cards and plans are answered by the module that made them: this one makes none."""
    return None


TERMS = ("make this more formal", "shorter", "fix the grammar", "translate this to Hindi", "turn this into bullets",
         "more casual", "more concise", "rephrase", "proofread", "summarize this", "Hindi", "bullets", "formal")


def terms(ctx: dict | None = None) -> list[str]:
    return list(TERMS)


def groups() -> list[tuple[str, list[tuple[str, str]]]]:
    return [("Edit the selection", [
        ("make this more formal", "rewrites the highlighted text (also: more casual, more polite, shorter)"),
        ("fix the grammar", "corrects grammar and spelling in it"),
        ("translate this to Hindi", "translates it (any language)"),
        ("turn this into bullets", "makes it a list (or a table, one paragraph, an email)"),
        ("rephrase this", "says it another way (also: summarize this, proofread this)"),
    ])]


def phrases(ad=None) -> list[str]:
    return ["make this more formal", "make this shorter", "fix the grammar", "translate this to hindi",
            "turn this into bullets", "rephrase this", "summarize this", "proofread this"]
