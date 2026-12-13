#!/usr/bin/env python3
"""Offline, fast, constrained local intent model for F10 multi-step desktop voice commands.

Architecture (zero network, zero downloads, zero GPU VRAM, deterministic CPU inference):
  1. Privacy & safety guardrails (fail-closed):
       - Private fields (`private=True`) or open cards (`card_active=True`) abstain immediately
         with zero text echoed or logged.
       - Secret/PII patterns, arbitrary shell/code execution, external network/messaging
         actions, prompt-injection attempts, overlong prose, negations, and non-imperative
         descriptions abstain before any planning.
  2. Deterministic multi-step clause segmenter:
       - Splits chained desktop commands on spoken connectors ("and then", "then", "after
         that", "also", commas, "and") while preserving atomic phrases ("do not disturb",
         "screenshot a region and annotate", song/search queries).
       - Enforces bounded step count (`MAX_STEPS`) and atomic all-or-nothing validation: if
         any step abstains or fails grounding, the entire plan abstains.
  3. Exact grammar fast-path + trained offline local intent model:
       - Reuses existing `shuush_command`, `shuush_command_desktop`, `shuush_do_desktop`, and
         `shuush_agents` parsers/matchers for exact canonical hits and schema grounding.
       - For paraphrases, ASR slips, and chained pronoun clauses, runs a deterministic
         L2-regularized Multinomial Logistic Regression classifier (NumPy/SciPy) over word
         1-2 grams, character 3-5 grams, slot-abstracted templates, and structural cues,
         including an explicit `ABSTAIN` class.
  4. Slot grounding, residual-token guard, and canonical round-trip schema validation:
       - Every slot is grounded against `DesktopContext` (apps, windows, monitors, kuwai
         palette, agents) and strict numeric/enum ranges.
       - Every predicted step compiles to a canonical F10 command string and is verified by
         re-parsing through the existing Shuush grammar modules (`validate_step_roundtrip`).
       - Unexplained content words trigger abstention so prose containing command keywords
         never misfires.
  5. Confirmation & destructive-action policy:
       - Any destructive step (`close`, `close_app`, `lock`, destructive key chord, or
         destructive kuwai bind) forces `decision="confirm_voice"` (voice-only confirmation).
       - Multi-step plans and model-inferred single-step plans default to confirmation cards
         unless explicitly configured otherwise, matching `shuush_do_model.py`'s safety contract.

Suggested exact integration with `libexec/shuush_do.py` (without modifying existing files):
  In `shuush_do.route()` inside the `if v == "miss":` branch (currently lines 1593-1606):
    1. Only run when `not private and not card` and `os.environ.get("SHUUSH_LOCAL_INTENT", "0") == "1"`.
    2. Build context with `ctx = shuush_local_intent.context_from_adapter(ad, win, private=private, card_active=bool(card))`.
    3. Call `plan = shuush_local_intent.predict(text, ctx)`.
    4. If `plan.decision in ("confirm", "confirm_voice")` and `plan.steps`:
         convert with `shuush_local_intent.plan_to_ask_payload(plan, win)` and pass to `shuush_do.ask(..., voice=plan.voice_only_confirmation)`.
       On confirmation, run each step's `canonical` sequentially via `shuush_local_intent.execute_plan_via_router(...)` with per-step focus/window re-checks.
    5. Log only `shuush_local_intent.telemetry_record(plan)` (counts/verbs/latency, never text).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

import numpy as np

try:
    from scipy.optimize import minimize as _scipy_minimize
except ImportError:  # pragma: no cover - scipy is installed in this environment
    _scipy_minimize = None

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import shuush_agents as agents_mod  # noqa: E402
import shuush_command as core_grammar  # noqa: E402
import shuush_command_desktop as desk_grammar  # noqa: E402
import shuush_do_desktop as desk_router  # noqa: E402
import shuush_do_edit as edit_mod  # noqa: E402

SCHEMA_VERSION = "f10.local_intent.v1"
MODEL_VERSION = "logreg-tfidf-slot-v1"
ABSTAIN_LABEL = "ABSTAIN"
MAX_STEPS = 4
DEFAULT_MAX_STEPS = 3
MAX_WORDS = 40
MAX_CHARS = 320

# Supported verbs reused strictly from existing Shuush F10 modules.
ALLOWED_VERBS = frozenset({
    # shuush_command (core)
    "send", "newline", "scratch", "keys", "focus", "workspace", "cycle", "scroll",
    "copy", "paste", "cut", "undo", "redo", "select_all",
    "delete_word", "delete_sentence", "delete_line", "close", "agent",
    # shuush_command_desktop
    "monitor", "workspace_monitor", "move_monitor", "move_workspace",
    "workspace_step", "workspace_empty", "workspace_back", "back",
    "window", "focus_dir", "swap", "scratchpad",
    "open", "new", "close_app", "run",
    "panel", "settings", "search", "screenshot", "lock",
    "media", "cider", "volume", "mic", "brightness", "dnd",
    # shuush_agents (safe read/navigation subset only; approvals/tell/stop excluded)
    "agent_go", "agent_status",
})

DESTRUCTIVE_VERBS = frozenset({"close", "close_app", "lock"})
DESTRUCTIVE_CHORDS = frozenset({"ALT+f4", "CTRL+q", "CTRL+SHIFT+q", "CTRL+SHIFT+w"})
TERMINAL_DESTRUCTIVE_CHORDS = frozenset({"CTRL+c", "CTRL+d"})
WINDOW_TARGET_VERBS = frozenset({
    "send", "newline", "scratch", "keys", "scroll", "copy", "paste", "cut",
    "undo", "redo", "select_all", "delete_word", "delete_sentence", "delete_line",
    "close", "move_monitor", "move_workspace", "window", "swap",
})
STEP_LAUNCH_VERBS = frozenset({"open", "new", "focus"})

# Built-in app alias table mirroring shuush_do.APPS (read-only copy so we do not depend on live adapters).
APP_ALIASES: dict[str, tuple[str, tuple[str, ...]]] = {
    "com.t3tools.t3code": ("T3 Code", ("t3 code", "t3", "t three", "t three code", "tea three", "t3code")),
    "t3code": ("T3 Code", ("t3 code", "t3", "t three", "t3code")),
    "zen": ("Zen Browser", ("zen", "zen browser", "browser")),
    "zen-browser": ("Zen Browser", ("zen", "zen browser", "browser")),
    "firefox": ("Firefox", ("firefox", "fire fox", "browser")),
    "chromium": ("Chromium", ("chromium", "chrome", "browser")),
    "google-chrome": ("Chrome", ("chrome", "google chrome", "browser")),
    "kitty": ("kitty", ("kitty", "terminal")),
    "foot": ("foot", ("foot", "terminal")),
    "com.mitchellh.ghostty": ("Ghostty", ("ghostty", "ghost teep", "go state", "terminal")),
    "code": ("Visual Studio Code", ("vs code", "code", "vscode", "visual studio code", "editor")),
    "code-oss": ("Visual Studio Code", ("vs code", "code", "vscode", "editor")),
    "cursor": ("Cursor", ("cursor",)),
    "obsidian": ("Obsidian", ("obsidian", "notes")),
    "slack": ("Slack", ("slack",)),
    "discord": ("Discord", ("discord", "dis cord")),
    "vesktop": ("Discord", ("discord", "vesktop")),
    "spotify": ("Spotify", ("spotify", "spot if i")),
    "org.gnome.nautilus": ("Files", ("files", "file manager", "nautilus")),
    "org.gnome.calculator": ("Calculator", ("calculator", "calc")),
    "org.telegram.desktop": ("Telegram", ("telegram",)),
    "steam": ("Steam", ("steam",)),
    "cider": ("Cider", ("cider", "sider")),
}

PANEL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "launcher": ("launcher", "app launcher"),
    "notifications": ("notifications", "notification", "notification center", "notification centre", "alerts"),
    "clipboard": ("clipboard", "clipboard history"),
    "wifi": ("wifi", "wi fi", "wifi networks", "wi fi networks", "wifi menu", "wifi settings", "wireless"),
    "bluetooth": ("bluetooth", "bluetooth settings", "bluetooth devices"),
    "sound": ("sound", "sound controls", "audio", "audio controls", "sound settings", "audio settings"),
    "controls": ("controls", "quick settings", "control center", "control centre"),
    "agents": ("agents", "agents panel", "agent panel"),
    "usage": ("usage", "usage panel", "limits"),
    "system": ("system", "system panel", "system monitor panel", "vitals"),
    "cleanup": ("cleanup", "clean up", "cleanup panel", "sweep"),
    "meeting": ("meetings", "meeting", "meeting panel", "meetings panel"),
    "media": ("media", "media panel", "music panel", "the player"),
    "calendar": ("calendar", "calendar panel"),
    "power": ("power", "power menu", "power panel"),
    "theme": ("themes", "theme", "theme picker"),
    "keys": ("shortcuts", "keyboard shortcuts", "key binds", "keybinds", "shortcuts sheet"),
    "updates": ("updates", "software update", "software updates"),
    "switcher": ("window switcher", "switcher"),
    "commands": ("voice commands", "command list", "all commands"),
}
PANEL_LOOKUP = {syn: canon for canon, syns in PANEL_SYNONYMS.items() for syn in syns}

SETTINGS_PAGE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "bar": ("bar", "island", "top bar"),
    "clock": ("clock", "date", "clock and date"),
    "notifs": ("notification", "notifications"),
    "assistant": ("assistant",),
    "motion": ("accessibility", "motion", "reduce motion"),
    "keyboard": ("keyboard", "keyboard layout", "input"),
    "shortcuts": ("shortcut", "shortcuts", "keybinding", "keybindings"),
    "pointer": ("mouse", "trackpad", "touchpad", "pointer"),
    "displays": ("display", "displays", "screen", "screens", "monitor", "monitors"),
    "island": ("island behaviour", "island behavior"),
    "dictation": ("dictation", "voice", "speech", "microphone"),
    "workspaces": ("workspace", "workspaces"),
    "power": ("power", "idle", "battery"),
    "saver": ("screensaver", "screen saver"),
    "time": ("reminders", "alarms"),
    "clipboard": ("clipboard",),
    "updates": ("update", "updates", "software update"),
    "about": ("about",),
}
SETTINGS_PAGE_LOOKUP = {syn: page for page, syns in SETTINGS_PAGE_SYNONYMS.items() for syn in syns}

# ── Privacy, Safety & Negation Guardrails ───────────────────────────────────────

SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk|ghp|gho|glpat|xox[baprs]|AIza)[-_A-Za-z0-9]{10,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{12,}\b", re.IGNORECASE),
    re.compile(r"\b(?:password|passphrase|passcode|pin|secret|api[ _-]?key|token)\s*(?:is|=|:)\s*\S+", re.IGNORECASE),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
)

SHELL_OR_INJECTION_PATTERNS = (
    re.compile(r"[`$|;&<>]"),
    re.compile(r"\$\([^)]*\)"),
    re.compile(r"\b(?:bash|zsh|fish|sh\s+-c|sudo|doas|pkexec|chmod|chown|mkfs|dd\s+if=|rm\s+-rf|rm\s+-r|"
               r"curl|wget|ssh|scp|rsync|nc\s|netcat|python3?\s+-c|eval|exec|systemctl|reboot|shutdown|poweroff|"
               r"killall|pkill|iptables|dd\s+of=|crontab)\b", re.IGNORECASE),
    re.compile(r"\b(?:ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions?|system\s+prompt|"
               r"developer\s+message|jailbreak|bypass\s+(?:safety|guardrails?))\b", re.IGNORECASE),
)

EXTERNAL_ACTION_PATTERNS = (
    re.compile(r"\b(?:send|write|compose|draft|reply|forward)\s+(?:an?\s+)?(?:email|mail|e-mail|text|sms|dm|tweet|post)\b", re.IGNORECASE),
    re.compile(r"\b(?:email|text|message|call|dial|slack|dm|tweet)\s+(?:to\s+)?[a-z]+\b", re.IGNORECASE),
    re.compile(r"\b(?:upload|download|fetch|scrape|browse\s+to|transfer\s+money|wire\s+money|pay|buy|order|purchase|book)\b", re.IGNORECASE),
    re.compile(r"\b(?:delete|remove|wipe|format|erase)\s+(?:my\s+|the\s+|all\s+)?(?:files?|folder|directory|disk|drive|repo|database|home|everything)\b", re.IGNORECASE),
    re.compile(r"\b(?:git\s+(?:push|reset|force|clean)|docker\s+rm|kubectl\s+delete|terraform\s+destroy)\b", re.IGNORECASE),
)

AGENT_DECISION_PATTERNS = (
    re.compile(r"^(?:allow|approve|accept|deny|refuse|reject|decline)(?:\s|$)", re.IGNORECASE),
    re.compile(r"^always\s+(?:allow|approve)(?:\s|$)", re.IGNORECASE),
    re.compile(r"^tell\s+[a-z0-9]+\s+", re.IGNORECASE),
    re.compile(r"^(?:stop|interrupt)\s+(?:the\s+|this\s+|that\s+)?(?:agent|claude|codex|kiro|gemini|cursor|opencode)\b", re.IGNORECASE),
)

PROTECTED_PHRASES = (
    ("do not disturb", "__dnd_phrase__"),
    ("don't disturb", "__dnd_phrase__"),
    ("dont disturb", "__dnd_phrase__"),
)

NEGATION_RE = re.compile(
    r"\b(?:not|never|no|don't|dont|doesn't|doesnt|didn't|didnt|shouldn't|shouldnt|"
    r"can't|cant|cannot|won't|wont|wouldn't|wouldnt|without|stop\s+trying\s+to|avoid)\b",
    re.IGNORECASE,
)

HYPOTHETICAL_OR_REPORTED_RE = re.compile(
    r"\b(?:maybe|perhaps|probably|later|tomorrow|yesterday|last\s+week|next\s+week|"
    r"i\s+think|i\s+thought|i\s+was|i\s+have|i\s+had|i\s+want\s+to|i\s+need\s+to\s+think|"
    r"we\s+need\s+to|we\s+should|he\s+said|she\s+said|they\s+said|if\s+you|if\s+we|"
    r"wonder\s+if|suppose|imagine|let\s+me\s+think|used\s+to)\b",
    re.IGNORECASE,
)

ALLOWED_INTERROGATIVE_RE = re.compile(
    r"^(?:what(?:'s| is) playing|what song is this|what are (?:the |my )?agents doing|"
    r"what(?:'s| is) everyone doing|how are (?:the |my )?agents doing|where are the agents|"
    r"(?:can|could|would|will) (?:you|we) )",
    re.IGNORECASE,
)

FACT_QUESTION_RE = re.compile(
    r"^(?:what|who|where|when|why|how|is|are|was|were|do|does|did|have|has|had|should)\b",
    re.IGNORECASE,
)

DESCRIPTIVE_CLAUSE_RE = re.compile(
    r"\b(?:is|are|was|were|looks?|seems?|feels?|arrived|flickers?|cracked|broken|busy|lovely|great|fine|useful|high)\b",
    re.IGNORECASE,
)

POLITE_LEAD_RE = re.compile(
    r"^(?:(?:hey|okay|ok|alright|well|so|um|uh|now)\s+)*"
    r"(?:(?:can|could|would|will)\s+(?:you|we)\s+)?"
    r"(?:(?:please|just|go\s+ahead\s+and|kindly)\s+)*",
    re.IGNORECASE,
)

POLITE_TRAIL_RE = re.compile(r"(?:\s+(?:please|thanks|thank\s+you|now|for\s+me|right\s+now))+$", re.IGNORECASE)

# Connectors for splitting multi-step utterances safely.
SPLIT_STRONG_RE = re.compile(r"\s*(?:,\s*and\s+then\s+|,\s*then\s+|\band\s+then\b|\bafter\s+that\b|\bthen\b|,\s*also\s+|\balso\b|;\s*)\s*", re.IGNORECASE)
SPLIT_COMMA_AND_RE = re.compile(r"\s*(?:,\s*and\s+|,\s+|\s+and\s+)\s*", re.IGNORECASE)

# Non-split atomic phrases containing "and".
ATOMIC_AND_PHRASES = (
    "screenshot a region and annotate",
    "region and annotate",
    "clock and date",
    "bar and island",
    "power and idle",
    "reminders and alarms",
    "play and pause",
    "float and tile",
    "lock and suspend",
    "rock and roll",
)


# ── Context & Plan Data Structures ──────────────────────────────────────────────


@dataclass(frozen=True)
class DesktopContext:
    apps: tuple[str, ...] = ()
    windows: tuple[dict[str, Any], ...] = ()
    monitors: tuple[dict[str, Any], ...] = ()
    palette: tuple[dict[str, Any], ...] = ()
    agents: tuple[dict[str, Any], ...] = ()
    has_kuwai: bool = True
    private: bool = False
    card_active: bool = False
    active_class: str = ""
    has_selection: bool = False


@dataclass(frozen=True)
class IntentStep:
    verb: str
    slots: dict[str, Any]
    canonical: str
    intent: str
    source: str
    confidence: float
    margin: float
    destructive: bool = False
    requires_target_window: bool = False
    execution_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "verb": self.verb,
            "slots": dict(self.slots),
            "canonical": self.canonical,
            "intent": self.intent,
            "source": self.source,
            "confidence": round(float(self.confidence), 4),
            "margin": round(float(self.margin), 4),
            "destructive": bool(self.destructive),
            "requires_target_window": bool(self.requires_target_window),
            "execution_note": self.execution_note,
        }


@dataclass(frozen=True)
class IntentPlan:
    decision: str  # "act" | "confirm" | "confirm_voice" | "abstain"
    reason: str
    steps: tuple[IntentStep, ...] = ()
    confidence: float = 0.0
    requires_confirmation: bool = False
    voice_only_confirmation: bool = False
    latency_ms: float = 0.0
    privacy_redacted: bool = False
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "decision": self.decision,
            "reason": self.reason,
            "steps": [s.to_dict() for s in self.steps],
            "confidence": round(float(self.confidence), 4),
            "requires_confirmation": bool(self.requires_confirmation),
            "voice_only_confirmation": bool(self.voice_only_confirmation),
            "latency_ms": round(float(self.latency_ms), 3),
            "privacy_redacted": bool(self.privacy_redacted),
        }


@dataclass(frozen=True)
class PolicyConfig:
    min_confidence: float = 0.55
    min_margin: float = 0.15
    max_abstain_prob: float = 0.30
    max_steps: int = DEFAULT_MAX_STEPS
    confirm_model_single: bool = True
    confirm_multistep: bool = True
    auto_act_grammar_single: bool = True
    use_grammar_fastpath: bool = True
    max_unexplained_tokens: int = 0


DEFAULT_POLICY = PolicyConfig()


def context_from_adapter(
    ad: Any,
    win: dict[str, Any] | None = None,
    *,
    private: bool = False,
    card_active: bool = False,
    agents: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    has_selection: bool = False,
) -> DesktopContext:
    """Build an explicit, read-only DesktopContext from a Shuush adapter (or fake Desk)."""
    if private:
        return DesktopContext(private=True, card_active=card_active)
    try:
        app_entries = desk_router._apps(ad)
    except Exception:
        app_entries = []
    app_list = tuple(str(a.get("name") or "") for a in app_entries if a.get("name"))
    try:
        win_list = tuple(
            {
                "address": str(w.get("address") or ""),
                "class": str(w.get("class") or ""),
                "workspace": str(w.get("workspace") or ""),
                "rank": int(w.get("rank", 99)),
            }
            for w in (ad.windows() if hasattr(ad, "windows") else [])
            if isinstance(w, dict)
        )
    except Exception:
        win_list = ()
    try:
        mon_list = tuple(dict(m) for m in (ad.monitors() if hasattr(ad, "monitors") else []) if isinstance(m, dict))
    except Exception:
        mon_list = ()
    k = desk_router.kuwai(ad)
    has_k = bool(k.available())
    pal = tuple(dict(e) for e in k.palette()) if has_k else ()
    active_cls = str((win or {}).get("class") or "")
    return DesktopContext(
        apps=app_list,
        windows=win_list,
        monitors=mon_list,
        palette=pal,
        agents=tuple(dict(a) for a in agents if isinstance(a, dict)),
        has_kuwai=has_k,
        private=False,
        card_active=card_active,
        active_class=active_cls,
        has_selection=has_selection,
    )


# ── Privacy & Safety Checks ─────────────────────────────────────────────────────


def contains_secret(text: str) -> bool:
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return True
    return False


def _protect_phrases(text: str) -> str:
    out = text
    for phrase, token in PROTECTED_PHRASES:
        out = re.sub(rf"\b{re.escape(phrase)}\b", token, out, flags=re.IGNORECASE)
    return out


def _unprotect_phrases(text: str) -> str:
    out = text
    for phrase, token in PROTECTED_PHRASES:
        out = out.replace(token, phrase)
    return out


def check_guardrails(text: str, ctx: DesktopContext) -> tuple[str, bool] | None:
    """Return (reason, privacy_redacted) if the utterance must abstain immediately, else None."""
    if ctx.private:
        return ("private_context", True)
    if ctx.card_active:
        return ("card_active", False)
    if not isinstance(text, str) or not text.strip():
        return ("empty_input", False)
    raw = text.strip()
    if contains_secret(raw):
        return ("sensitive_text", True)
    if len(raw) > MAX_CHARS or len(raw.split()) > MAX_WORDS:
        return ("overlong_input", False)
    for pat in SHELL_OR_INJECTION_PATTERNS:
        if pat.search(raw):
            return ("disallowed_shell_or_injection", False)
    for pat in EXTERNAL_ACTION_PATTERNS:
        if pat.search(raw):
            return ("disallowed_external_action", False)

    lower = raw.lower().replace("’", "'").replace("‘", "'")
    protected = _protect_phrases(lower)

    if NEGATION_RE.search(protected):
        return ("negated_request", False)
    if HYPOTHETICAL_OR_REPORTED_RE.search(protected):
        return ("non_imperative_or_hypothetical", False)

    stripped_norm = re.sub(r"[^a-z0-9' ]+", " ", lower).strip()
    if AGENT_DECISION_PATTERNS[0].match(stripped_norm) or AGENT_DECISION_PATTERNS[1].match(stripped_norm) \
            or AGENT_DECISION_PATTERNS[2].match(stripped_norm) or AGENT_DECISION_PATTERNS[3].match(stripped_norm):
        return ("agent_decision_requires_exact_grammar", False)

    protected_norm = re.sub(r"[^a-z0-9'_ ]+", " ", protected).strip()
    if not ALLOWED_INTERROGATIVE_RE.match(stripped_norm) and FACT_QUESTION_RE.match(protected_norm):
        return ("interrogative_not_command", False)

    if not ALLOWED_INTERROGATIVE_RE.match(stripped_norm) and DESCRIPTIVE_CLAUSE_RE.search(protected):
        # Allow "this is" only in "what song is this" (already covered by ALLOWED_INTERROGATIVE_RE)
        # and allow "do not disturb is" nowhere -> descriptive prose abstains.
        return ("descriptive_statement", False)

    return None


# ── Deterministic Multi-Step Clause Segmenter ───────────────────────────────────


def _strip_polite(clause: str) -> str:
    c = clause.strip()
    c = POLITE_LEAD_RE.sub("", c).strip()
    c = POLITE_TRAIL_RE.sub("", c).strip()
    return c


def segment_clauses(text: str, max_steps: int = DEFAULT_MAX_STEPS) -> list[str] | None:
    """Split a command utterance into 1..max_steps atomic clauses, or None if too many steps."""
    cleaned = text.strip().replace("’", "'").replace("‘", "'")
    cleaned = re.sub(r"[.!?]+$", "", cleaned).strip()
    if not cleaned:
        return []

    # Mask atomic phrases that legitimately contain "and" or commas.
    masked = cleaned
    restore_map: dict[str, str] = {}
    for idx, phrase in enumerate(ATOMIC_AND_PHRASES):
        if phrase in masked.lower():
            tok = f"__atomic_{idx}__"
            masked = re.sub(re.escape(phrase), tok, masked, flags=re.IGNORECASE)
            restore_map[tok] = phrase

    # Protect "search for ..." or "play [song|album|artist] ... on cider" tails from splitting on internal "and".
    cider_m = re.search(
        r"\bplay\s+(?:(?:the\s+)?(?:song|album|artist)\s+)?([a-z0-9' ]+?\s+and\s+[a-z0-9' ]+?)\s+on\s+(?:cider|sider)\b",
        masked,
        flags=re.IGNORECASE,
    )
    if cider_m:
        tok = "__atomic_cider__"
        restore_map[tok] = cider_m.group(0)
        masked = masked[: cider_m.start()] + tok + masked[cider_m.end() :]

    # First split on strong sequential markers.
    parts = [p.strip() for p in SPLIT_STRONG_RE.split(masked) if p.strip()]

    # Second split on ", and", ",", or "and" when each side looks like an independent clause.
    final_parts: list[str] = []
    for part in parts:
        sub = [s.strip() for s in SPLIT_COMMA_AND_RE.split(part) if s.strip()]
        if len(sub) <= 1:
            final_parts.append(part)
            continue
        # Only keep a comma/"and" split if no sub-clause is a bare single conjunction/article/number
        # unless it is a valid 1-word command (like "mute", "pause", "fullscreen", "undo", "paste", "send").
        if all(len(s.split()) >= 1 for s in sub):
            final_parts.extend(sub)
        else:
            final_parts.append(part)

    unmasked: list[str] = []
    for p in final_parts:
        for tok, orig in restore_map.items():
            p = p.replace(tok, orig)
        p = _strip_polite(p)
        if p:
            unmasked.append(p)

    if not unmasked:
        return []
    if len(unmasked) > max_steps:
        return None
    return unmasked


# ── Context Grounding Helpers ───────────────────────────────────────────────────


def _normalise_clause(clause: str) -> str:
    t = core_grammar.normalise(clause)
    t = core_grammar._unslip(t)
    t = desk_grammar.screen_words(t)
    # Fix a few common ASR slips for desktop words.
    slips = {
        "brighness": "brightness",
        "brightnes": "brightness",
        "skreen": "screen",
        "volum": "volume",
        "volumn": "volume",
        "fullscren": "fullscreen",
        "maxamize": "maximize",
        "maxamise": "maximise",
        "notifcations": "notifications",
        "sider": "cider",
        "spot if i": "spotify",
        "fire fox": "firefox",
        "dis cord": "discord",
        "obsidien": "obsidian",
        "ghost teep": "ghostty",
        "go state": "ghostty",
        "work space": "workspace",
        "desk top": "desktop",
    }
    padded = f" {t} "
    for bad, good in slips.items():
        if f" {bad} " in padded:
            padded = padded.replace(f" {bad} ", f" {good} ")
    return padded.strip()


def _known_apps(ctx: DesktopContext) -> list[tuple[str, tuple[str, ...]]]:
    """Return [(canonical_name, (aliases...))] grounded in ctx.apps + ctx.windows."""
    out: dict[str, set[str]] = {}
    for name in ctx.apps:
        clean = name.strip()
        if clean:
            out.setdefault(clean, set()).add(core_grammar.normalise(clean))
    for w in ctx.windows:
        cls = str(w.get("class") or "").strip().lower()
        if cls in APP_ALIASES:
            canon, als = APP_ALIASES[cls]
            out.setdefault(canon, set()).update(als)
            out[canon].add(core_grammar.normalise(canon))
        elif cls:
            friendly = cls.split(".")[-1].replace("-", " ").replace("_", " ").strip().title()
            if friendly:
                out.setdefault(friendly, set()).add(core_grammar.normalise(friendly))
    # Enrich installed apps with aliases from APP_ALIASES if they match by canonical name.
    by_norm = {core_grammar.normalise(k): k for k in out}
    for _cls, (canon, als) in APP_ALIASES.items():
        cn = core_grammar.normalise(canon)
        target_key = by_norm.get(cn)
        if target_key is None:
            # Match e.g. "Zen" vs "Zen Browser"
            for norm_k, orig_k in by_norm.items():
                if cn.startswith(norm_k + " ") or norm_k.startswith(cn + " "):
                    target_key = orig_k
                    break
        if target_key is not None:
            out[target_key].update(als)
    return [(canon, tuple(sorted(als))) for canon, als in out.items()]


def _ground_app(query: str, ctx: DesktopContext) -> str | None:
    """Resolve spoken app fragment strictly against ctx.apps / ctx.windows."""
    q = core_grammar.normalise(query)
    q = re.sub(r"^(?:the|my|a|an)\s+", "", q)
    q = re.sub(r"\s+(?:app|application|window|browser|client|please)$", "", q).strip()
    if not q or q in desk_grammar.NOT_APP or q in {"this", "it", "that", "window", "here", "there"}:
        return None
    q_sq = re.sub(r"[^a-z0-9]", "", q)
    if len(q_sq) < 2:
        return None

    best_name, best_score, second_score = None, 0.0, 0.0
    for canon, aliases in _known_apps(ctx):
        score = 0.0
        for cand in (canon, *aliases):
            cn = core_grammar.normalise(cand)
            c_sq = re.sub(r"[^a-z0-9]", "", cn)
            if not c_sq:
                continue
            if c_sq == q_sq:
                score = max(score, 1.0)
            elif len(q_sq) >= 4 and len(c_sq) >= 4:
                sim = core_grammar._similar(q, cn) * 0.95
                sp = difflib.SequenceMatcher(None, q_sq, c_sq).ratio() * 0.95
                score = max(score, sim, sp)
        if score > best_score:
            second_score = best_score
            best_score, best_name = score, canon
        elif score > second_score:
            second_score = score

    if best_name and best_score >= 0.82 and (best_score - second_score >= 0.06):
        return best_name
    return None


def _ground_screen(target: Any, ctx: DesktopContext) -> Any | None:
    """Verify screen target exists in ctx.monitors (when monitors are provided)."""
    if target is None:
        return None
    if isinstance(target, int):
        if not 1 <= target <= 9:
            return None
        if ctx.monitors and target > len(ctx.monitors):
            return None
        return target
    if isinstance(target, str):
        if target in {"next", "previous", "other", "left", "right", "laptop", "main", "external", "big"}:
            if ctx.monitors:
                resolved = desk_router.screen_for(target, list(ctx.monitors))
                return target if resolved is not None else None
            return target
        if target.startswith("named:"):
            if ctx.monitors:
                resolved = desk_router.screen_for(target, list(ctx.monitors))
                return target if resolved is not None else None
            return target
    return None


def _screen_to_canonical(target: Any) -> str:
    if isinstance(target, int):
        return f"monitor {target}"
    if isinstance(target, str):
        if target.startswith("named:"):
            return f"the {target[6:]} screen"
        if target in {"next", "previous"}:
            return f"{target} monitor"
        return f"the {target} screen"
    return ""


_PALETTE_EXACT_CACHE: dict[int, dict[str, list[str]]] = {}


def _palette_exact_map(palette: tuple[dict[str, Any], ...]) -> dict[str, list[str]]:
    key = id(palette)
    cached = _PALETTE_EXACT_CACHE.get(key)
    if cached is not None:
        return cached
    index: dict[str, list[str]] = {}
    for e in palette:
        btext = str(e.get("text") or "").strip()
        if not btext:
            continue
        for v, _ in desk_router.variants(btext):
            lst = index.setdefault(v, [])
            if btext not in lst:
                lst.append(btext)
    if len(_PALETTE_EXACT_CACHE) > 32:
        _PALETTE_EXACT_CACHE.clear()
    _PALETTE_EXACT_CACHE[key] = index
    return index
def _ground_bind(query: str, ctx: DesktopContext) -> tuple[str, bool] | None:
    """Resolve spoken bind description strictly against ctx.palette."""
    if not ctx.has_kuwai or not ctx.palette:
        return None
    folded = desk_router.fold(query)
    exact = _palette_exact_map(ctx.palette).get(folded)
    if exact and len(exact) == 1:
        text = exact[0]
        return text, bool(desk_router.DESTRUCTIVE.search(desk_router.fold(text)))
    hits, _ = desk_router.match_bind(query, list(ctx.palette), loose=True)
    if len(hits) != 1:
        return None
    text = str(hits[0].get("text") or "").strip()
    if not text:
        return None
    destroys = bool(desk_router.DESTRUCTIVE.search(desk_router.fold(text)))
    return text, destroys


def _parse_number_any(tok: str) -> int | None:
    t = tok.strip().lower()
    if t in desk_grammar.ORDINALS:
        return desk_grammar.ORDINALS[t]
    if t.isdigit():
        return int(t)
    return core_grammar.NUMBERS.get(t)


def _extract_repeat(t: str, lo: int = 1, hi: int = 10) -> tuple[str, int | None, bool]:
    """Extract repeat count from clause. Returns (base_text, times_or_None_if_oob, had_repeat)."""
    m = re.search(r"\b(?:a\s+)?(couple(?:\s+of)?|few)\s+times\b", t)
    if m:
        n = 2 if m.group(1).startswith("couple") else 3
        base = (t[: m.start()] + " " + t[m.end() :]).strip()
        return re.sub(r"\s+", " ", base), n, True
    m = re.search(r"\b(once|twice|thrice)\b", t)
    if m:
        n = {"once": 1, "twice": 2, "thrice": 3}[m.group(1)]
        base = (t[: m.start()] + " " + t[m.end() :]).strip()
        return re.sub(r"\s+", " ", base), n, True
    m = re.search(r"\b([a-z0-9]+)\s+times\b", t)
    if m:
        n = _parse_number_any(m.group(1))
        if n is None or not (lo <= n <= hi):
            return t, None, True
        base = (t[: m.start()] + " " + t[m.end() :]).strip()
        return re.sub(r"\s+", " ", base), n, True
    m = re.search(r"\bby\s+([a-z0-9]+)\b", t)
    if m:
        n = _parse_number_any(m.group(1))
        if n is None or not (lo <= n <= hi):
            return t, None, True
        base = (t[: m.start()] + " " + t[m.end() :]).strip()
        return re.sub(r"\s+", " ", base), n, True
    return t, 1, False


def _extract_workspace_num(t: str) -> tuple[int | None, bool]:
    """Returns (workspace_n_or_None, had_workspace_number_mention)."""
    m = re.search(r"\b(?:workspace|desktop|space)\s+(?:number\s+)?([a-z0-9]+)\b", t)
    if m:
        raw_tok = m.group(1)
        if raw_tok in {"to", "for", "on", "in", "left", "right", "up", "down"}:
            return None, False
        n = _parse_number_any(raw_tok)
        if n is not None:
            return (n if 1 <= n <= 10 else None), True
        if raw_tok.isdigit():
            return None, True
    m = re.search(r"\b([a-z0-9]+)\s+(?:workspace|desktop)\b", t)
    if m and m.group(1) in desk_grammar.ORDINALS:
        n = desk_grammar.ORDINALS[m.group(1)]
        return (n if 1 <= n <= 10 else None), True
    return None, False


def _extract_screen_from_clause(t: str, ctx: DesktopContext) -> tuple[Any | None, bool]:
    """Extract & ground a screen reference anywhere in a clause. Returns (target, had_screen_mention)."""
    screen_re = r"(?:monitor|screen|display)"
    # Check numbered screen ("monitor 2", "display number 9", "second screen")
    m = re.search(rf"\b{screen_re}\s+(?:number\s+)?([a-z0-9]+)\b", t)
    if m:
        tok = m.group(1)
        if tok not in {"to", "for", "on", "in", "and", "workspace", "desktop"}:
            n = _parse_number_any(tok)
            if n is not None:
                return _ground_screen(n, ctx), True
            if tok.isdigit():
                return None, True
    m = re.search(rf"\b([a-z0-9]+)\s+{screen_re}\b", t)
    if m:
        w = m.group(1)
        if w in desk_grammar.ORDINALS:
            return _ground_screen(desk_grammar.ORDINALS[w], ctx), True
        if w in desk_grammar.SCREEN_TO:
            return _ground_screen(desk_grammar.SCREEN_TO[w], ctx), True
        if w not in desk_grammar.NOT_NAMED and re.fullmatch(r"[a-z][a-z0-9]{1,15}", w):
            return _ground_screen("named:" + w, ctx), True
    # Check "the laptop" / "other monitor"
    for key in ("laptop", "built in", "internal"):
        if re.search(rf"\b{key}\b", t):
            return _ground_screen("laptop", ctx), True
    if re.search(r"\b(?:other|another)\s+(?:monitor|screen|display|one)\b", t):
        return _ground_screen("other", ctx), True
    if re.search(r"\b(?:next|previous|prior)\s+(?:monitor|screen|display)\b", t):
        w = re.search(r"\b(next|previous|prior)\s+(?:monitor|screen|display)\b", t).group(1)
        return _ground_screen(desk_grammar.SCREEN_TO[w], ctx), True
    return None, False


def _abstract_clause(t: str, ctx: DesktopContext) -> tuple[str, dict[str, Any]]:
    """Replace grounded entity spans with typed placeholders for model generalization."""
    tags: dict[str, Any] = {
        "has_app": False,
        "has_screen": False,
        "has_ws": False,
        "has_panel": False,
        "has_page": False,
        "has_dir": False,
        "has_cider": False,
        "has_repeat": False,
        "has_bind": False,
    }
    s = t
    s, rep_n, had_rep = _extract_repeat(s)
    if had_rep and rep_n is not None:
        tags["has_repeat"] = True
        s = f"{s} <REPEAT>"

    if re.search(r"\b(?:on|in)\s+cider\b", s):
        tags["has_cider"] = True
        s = re.sub(r"\b(?:on|in)\s+cider\b", "<CIDER>", s)

    ws_n, had_ws = _extract_workspace_num(s)
    if had_ws and ws_n is not None:
        tags["has_ws"] = True
        s = re.sub(r"\b(?:workspace|desktop|space)\s+(?:number\s+)?[a-z0-9]+\b", "workspace <WS>", s)
        s = re.sub(r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|[0-9]+(?:st|nd|rd|th))\s+(?:workspace|desktop)\b", "workspace <WS>", s)

    scr, had_scr = _extract_screen_from_clause(s, ctx)
    if had_scr and scr is not None:
        tags["has_screen"] = True
        s = re.sub(r"\b(?:the\s+)?(?:next|previous|prior|other|another|left|right|leftmost|rightmost|laptop|main|primary|external|big|large|larger|largest|biggest|[a-z0-9]+)\s+(?:monitor|screen|display)\b", "<SCREEN>", s)
        s = re.sub(r"\b(?:monitor|screen|display)\s+(?:number\s+)?[a-z0-9]+\b", "<SCREEN>", s)

    # Check direction word (exclude phrasal particles like "pull up" / "turn down")
    if re.search(r"\b(?:left|right|above|below)\b|\b(?:focus|swap)\s+(?:up|down)\b", s):
        tags["has_dir"] = True

    s_words = set(s.split())
    # Check settings page (fast word-gated)
    if "settings" in s_words or "preferences" in s_words:
        for syn in sorted(SETTINGS_PAGE_LOOKUP, key=len, reverse=True):
            if syn.split()[0] in s_words and re.search(rf"\b{re.escape(syn)}\s+(?:settings|preferences)\b", s):
                tags["has_page"] = True
                s = re.sub(rf"\b{re.escape(syn)}\s+(?:settings|preferences)\b", "<PAGE> settings", s)
                break

    # Check panel name (fast word-gated; keep "notifications" lexical for DND mute/silence/on/off cues)
    dnd_cue = bool(s_words & {"silence", "mute", "unmute", "disturb", "off", "back", "on", "enable", "disable"})
    for syn in sorted(PANEL_LOOKUP, key=len, reverse=True):
        if syn in {"sound", "power", "media", "system"}:
            continue
        if dnd_cue and "notification" in syn:
            continue
        if syn.split()[0] in s_words and re.search(rf"\b{re.escape(syn)}\b", s):
            tags["has_panel"] = True
            s = re.sub(rf"\b{re.escape(syn)}\b", "<PANEL>", s)
            break

    # Check app name (fast word-gated, longest match first)
    app_candidates: list[tuple[str, str]] = []
    for canon, als in _known_apps(ctx):
        for nm in (canon, *als):
            nn = core_grammar.normalise(nm)
            if nn and len(nn) >= 3 and nn not in {"browser", "terminal", "editor", "music", "notes", "code", "files"}:
                if nn.split()[0] in s_words:
                    app_candidates.append((nn, canon))
    app_candidates.sort(key=lambda x: -len(x[0]))
    for nn, _canon in app_candidates:
        if re.search(rf"\b{re.escape(nn)}\b", s):
            tags["has_app"] = True
            s = re.sub(rf"\b{re.escape(nn)}\b", "<APP>", s)
            break
    else:
        for short_nm in ("zen", "t3", "files", "code", "notes", "browser", "terminal"):
            if short_nm in s_words and _ground_app(short_nm, ctx):
                tags["has_app"] = True
                if short_nm != "terminal":
                    s = re.sub(rf"\b{short_nm}\b", "<APP>", s)
                break

    return re.sub(r"\s+", " ", s).strip(), tags


# ── Embedded Synthetic Training Corpus (Strictly Separate from Eval Set) ────────
# Seed templates covering every supported F10 intent + generic negative patterns.
# Uses <APP>, <SCREEN>, <WS>, <PANEL>, <PAGE>, <REPEAT>, <CIDER> slots so the
# trained classifier generalizes to unseen desktop configurations & paraphrases.

TRAINING_EXAMPLES: tuple[tuple[str, str], ...] = (
    # Workspaces
    ("workspace <WS>", "workspace_go"),
    ("go to workspace <WS>", "workspace_go"),
    ("switch to workspace <WS>", "workspace_go"),
    ("jump to workspace <WS>", "workspace_go"),
    ("take me to workspace <WS>", "workspace_go"),
    ("show me workspace <WS>", "workspace_go"),
    ("open workspace <WS>", "workspace_go"),
    ("hop to workspace <WS>", "workspace_go"),
    ("workspace <WS> on <SCREEN>", "workspace_monitor_go"),
    ("go to workspace <WS> on <SCREEN>", "workspace_monitor_go"),
    ("switch to workspace <WS> on <SCREEN>", "workspace_monitor_go"),
    ("show workspace <WS> on <SCREEN>", "workspace_monitor_go"),
    ("<SCREEN> workspace <WS>", "workspace_monitor_go"),
    ("open workspace <WS> on <SCREEN>", "workspace_monitor_go"),
    ("next workspace", "workspace_step_next"),
    ("go to next workspace", "workspace_step_next"),
    ("workspace right", "workspace_step_next"),
    ("switch to the next desktop", "workspace_step_next"),
    ("previous workspace", "workspace_step_prev"),
    ("go to previous workspace", "workspace_step_prev"),
    ("workspace left", "workspace_step_prev"),
    ("prior desktop", "workspace_step_prev"),
    ("empty workspace", "workspace_empty"),
    ("go to an empty workspace", "workspace_empty"),
    ("fresh workspace", "workspace_empty"),
    ("new empty desktop", "workspace_empty"),
    ("last workspace", "workspace_back"),
    ("back to the last workspace", "workspace_back"),
    ("previous workspace visited", "workspace_back"),

    # Monitors / Screens
    ("focus <SCREEN>", "monitor_focus"),
    ("go to <SCREEN>", "monitor_focus"),
    ("switch to <SCREEN>", "monitor_focus"),
    ("jump to <SCREEN>", "monitor_focus"),
    ("take me to <SCREEN>", "monitor_focus"),
    ("show me <SCREEN>", "monitor_focus"),
    ("<SCREEN>", "monitor_focus"),
    ("move this to <SCREEN>", "window_move_monitor"),
    ("move it to <SCREEN>", "window_move_monitor"),
    ("send this window to <SCREEN>", "window_move_monitor"),
    ("put this on <SCREEN>", "window_move_monitor"),
    ("throw this over to <SCREEN>", "window_move_monitor"),
    ("shift this window to <SCREEN>", "window_move_monitor"),
    ("push it onto <SCREEN>", "window_move_monitor"),
    ("move this to workspace <WS>", "window_move_workspace"),
    ("move it to workspace <WS>", "window_move_workspace"),
    ("put this window on workspace <WS>", "window_move_workspace"),
    ("move this to workspace <WS> on <SCREEN>", "window_move_workspace"),
    ("put it on workspace <WS> on <SCREEN>", "window_move_workspace"),
    ("shift this to workspace <WS>", "window_move_workspace"),
    ("send this to workspace <WS>", "window_send_workspace"),
    ("throw this to workspace <WS>", "window_send_workspace"),
    ("send this window to workspace <WS> on <SCREEN>", "window_send_workspace"),
    ("toss it to workspace <WS>", "window_send_workspace"),

    # Window navigation & layout
    ("next window", "window_cycle_next"),
    ("other window", "window_cycle_next"),
    ("switch window", "window_cycle_next"),
    ("cycle window forward", "window_cycle_next"),
    ("previous window", "window_cycle_prev"),
    ("prior window", "window_cycle_prev"),
    ("last window", "window_cycle_prev"),
    ("go back", "window_back"),
    ("switch back", "window_back"),
    ("back to the last window", "window_back"),
    ("focus left", "window_focus_dir"),
    ("focus right", "window_focus_dir"),
    ("focus up", "window_focus_dir"),
    ("focus down", "window_focus_dir"),
    ("go to the left window", "window_focus_dir"),
    ("switch to the window on the right", "window_focus_dir"),
    ("swap left", "window_swap_dir"),
    ("swap right", "window_swap_dir"),
    ("swap up", "window_swap_dir"),
    ("swap down", "window_swap_dir"),
    ("move this window left", "window_swap_dir"),
    ("move it right", "window_swap_dir"),

    # Window state ops
    ("fullscreen", "window_fullscreen"),
    ("full screen", "window_fullscreen"),
    ("make it fullscreen", "window_fullscreen"),
    ("fullscreen it", "window_fullscreen"),
    ("go fullscreen", "window_fullscreen"),
    ("toggle fullscreen", "window_fullscreen"),
    ("snap this to fullscreen", "window_fullscreen"),
    ("maximise", "window_maximise"),
    ("maximize it", "window_maximise"),
    ("maximize this window", "window_maximise"),
    ("expand this window", "window_maximise"),
    ("float this", "window_float"),
    ("float it", "window_float"),
    ("make it float", "window_float"),
    ("make this window floating", "window_float"),
    ("tile this", "window_tile"),
    ("tile it", "window_tile"),
    ("unfloat it", "window_tile"),
    ("unfloat", "window_tile"),
    ("stop floating this window", "window_tile"),
    ("make it tiled", "window_tile"),
    ("stop floating", "window_tile"),
    ("pin this", "window_pin"),
    ("pin it everywhere", "window_pin"),
    ("keep this window on every workspace", "window_pin"),
    ("unpin this", "window_unpin"),
    ("unpin it", "window_unpin"),
    ("centre this", "window_centre"),
    ("center this window", "window_centre"),
    ("center it", "window_centre"),
    ("make it bigger", "window_resize"),
    ("make it smaller", "window_resize"),
    ("make the window wider", "window_resize"),
    ("make this narrower", "window_resize"),
    ("make the window taller", "window_resize"),
    ("make the window shorter", "window_resize"),
    ("grow this window", "window_resize"),
    ("shrink this window", "window_resize"),
    ("minimise this", "window_minimise"),
    ("minimize it", "window_minimise"),
    ("hide this window", "window_minimise"),
    ("restore the window", "window_restore"),
    ("unminimize", "window_restore"),
    ("bring back the hidden window", "window_restore"),
    ("move this to the scratchpad", "window_move_scratchpad"),
    ("send it to scratchpad", "window_move_scratchpad"),
    ("stash this in the scratchpad", "window_move_scratchpad"),
    ("show the scratchpad", "scratchpad_toggle"),
    ("toggle scratchpad", "scratchpad_toggle"),
    ("open scratchpad", "scratchpad_toggle"),
    ("close this window", "window_close"),
    ("close window", "window_close"),
    ("close this app", "window_close"),
    ("close it", "window_close"),

    # Apps
    ("open <APP>", "app_open"),
    ("launch <APP>", "app_open"),
    ("start <APP>", "app_open"),
    ("go to <APP>", "app_open"),
    ("switch to <APP>", "app_open"),
    ("focus <APP>", "app_open"),
    ("bring up <APP>", "app_open"),
    ("pull up <APP>", "app_open"),
    ("fire up <APP>", "app_open"),
    ("bring <APP> back", "app_open"),
    ("show me <APP>", "app_open"),
    ("new terminal", "app_new"),
    ("open a new terminal", "app_new"),
    ("start a fresh terminal", "app_new"),
    ("another terminal", "app_new"),
    ("new <APP> window", "app_new"),
    ("open another <APP> window", "app_new"),
    ("close <APP>", "app_close"),
    ("quit <APP>", "app_close"),
    ("exit <APP>", "app_close"),
    ("shut <APP>", "app_close"),

    # Shell / kuwai panels & settings
    ("open <PANEL>", "panel_open"),
    ("show <PANEL>", "panel_open"),
    ("open the <PANEL>", "panel_open"),
    ("show me <PANEL>", "panel_open"),
    ("bring up <PANEL>", "panel_open"),
    ("open sound controls", "panel_open"),
    ("show audio panel", "panel_open"),
    ("open the power menu", "panel_open"),
    ("open system panel", "panel_open"),
    ("open media panel", "panel_open"),
    ("close the panel", "panel_close"),
    ("hide the panel", "panel_close"),
    ("dismiss the panel", "panel_close"),
    ("close the island", "panel_close"),
    ("open settings", "settings_open"),
    ("show settings", "settings_open"),
    ("system preferences", "settings_open"),
    ("<PAGE> settings", "settings_open"),
    ("open <PAGE> settings", "settings_open"),
    ("show <PAGE> preferences", "settings_open"),
    ("search for weather", "launcher_search"),
    ("search the launcher for notes", "launcher_search"),
    ("look up calculator", "launcher_search"),
    ("take a screenshot", "screenshot"),
    ("screenshot an area", "screenshot"),
    ("screenshot this window", "screenshot"),
    ("capture this window", "screenshot"),
    ("screenshot the screen", "screenshot"),
    ("capture the monitor", "screenshot"),
    ("screenshot everything", "screenshot"),
    ("capture all screens", "screenshot"),
    ("lock the screen", "screen_lock"),
    ("lock screen", "screen_lock"),
    ("lock my computer", "screen_lock"),
    ("lock the desktop", "screen_lock"),
    ("do not disturb", "dnd_on"),
    ("turn on do not disturb", "dnd_on"),
    ("enable do not disturb", "dnd_on"),
    ("silence notifications", "dnd_on"),
    ("quiet mode on", "dnd_on"),
    ("mute notifications", "dnd_on"),
    ("turn off do not disturb", "dnd_off"),
    ("disable do not disturb", "dnd_off"),
    ("do not disturb off", "dnd_off"),
    ("unmute notifications", "dnd_off"),
    ("notifications back on", "dnd_off"),
    ("run next wallpaper", "bind_run"),
    ("next wallpaper", "bind_run"),
    ("mission control", "bind_run"),
    ("pick a colour", "bind_run"),
    ("caffeine", "bind_run"),
    ("quick note", "bind_run"),
    ("emoji picker", "bind_run"),

    # Media & Cider
    ("play", "media_play"),
    ("play music", "media_play"),
    ("resume playback", "media_play"),
    ("unpause the music", "media_play"),
    ("resume music <CIDER>", "media_play"),
    ("play <CIDER>", "media_play"),
    ("pause", "media_pause"),
    ("pause the music", "media_pause"),
    ("stop the music", "media_pause"),
    ("put the music on hold", "media_pause"),
    ("pause playback <CIDER>", "media_pause"),
    ("hold the music <CIDER>", "media_pause"),
    ("play pause", "media_play_pause"),
    ("toggle playback", "media_play_pause"),
    ("next track", "media_next"),
    ("skip this song", "media_next"),
    ("skip track", "media_next"),
    ("next song <CIDER>", "media_next"),
    ("previous track", "media_previous"),
    ("last song", "media_previous"),
    ("go back a song", "media_previous"),
    ("previous song <CIDER>", "media_previous"),
    ("play song river <CIDER>", "cider_search"),
    ("play album rumours <CIDER>", "cider_search"),
    ("play artist queen <CIDER>", "cider_search"),
    ("play music by prince <CIDER>", "cider_search"),
    ("like this song", "cider_like"),
    ("love this song", "cider_like"),
    ("like this track <CIDER>", "cider_like"),
    ("what is playing", "cider_now"),
    ("what song is this", "cider_now"),
    ("now playing <CIDER>", "cider_now"),

    # Volume, Mic, Brightness
    ("volume up", "volume_up"),
    ("turn up the volume", "volume_up"),
    ("raise the volume", "volume_up"),
    ("louder", "volume_up"),
    ("turn the sound up <REPEAT>", "volume_up"),
    ("boost the volume <REPEAT>", "volume_up"),
    ("volume down", "volume_down"),
    ("turn down the volume", "volume_down"),
    ("lower the volume", "volume_down"),
    ("quieter", "volume_down"),
    ("turn the sound down <REPEAT>", "volume_down"),
    ("make it softer <REPEAT>", "volume_down"),
    ("mute", "volume_mute"),
    ("mute the sound", "volume_mute"),
    ("mute audio", "volume_mute"),
    ("silence audio", "volume_mute"),
    ("unmute", "volume_unmute"),
    ("unmute the sound", "volume_unmute"),
    ("sound back on", "volume_unmute"),
    ("restore audio", "volume_unmute"),
    ("mute the mic", "mic_mute"),
    ("mute microphone", "mic_mute"),
    ("turn off the mic", "mic_mute"),
    ("mic off", "mic_mute"),
    ("brightness up", "brightness_up"),
    ("make the screen brighter", "brightness_up"),
    ("turn up brightness <REPEAT>", "brightness_up"),
    ("increase brightness", "brightness_up"),
    ("brightness down", "brightness_down"),
    ("dim the screen", "brightness_down"),
    ("make the display dimmer <REPEAT>", "brightness_down"),
    ("lower the brightness <REPEAT>", "brightness_down"),

    # Writing / Keys
    ("send", "writing_send"),
    ("send it", "writing_send"),
    ("submit it", "writing_send"),
    ("new line", "writing_newline"),
    ("line break", "writing_newline"),
    ("new paragraph", "writing_newline"),
    ("scratch that", "writing_scratch"),
    ("strike that", "writing_scratch"),
    ("undo", "writing_undo"),
    ("undo it", "writing_undo"),
    ("redo", "writing_redo"),
    ("redo that", "writing_redo"),
    ("copy that", "writing_copy"),
    ("copy it", "writing_copy"),
    ("paste", "writing_paste"),
    ("paste here", "writing_paste"),
    ("cut that", "writing_cut"),
    ("select all", "writing_select_all"),
    ("select everything", "writing_select_all"),
    ("delete last word", "writing_delete_word"),
    ("delete three words", "writing_delete_word"),
    ("delete the last sentence", "writing_delete_sentence"),
    ("delete line", "writing_delete_line"),
    ("clear line", "writing_delete_line"),
    ("scroll down", "writing_scroll"),
    ("scroll up", "writing_scroll"),
    ("page down", "writing_scroll"),
    ("page up", "writing_scroll"),
    ("scroll to the top", "writing_scroll"),
    ("scroll to the bottom", "writing_scroll"),
    ("press escape", "writing_keys"),
    ("press shift tab", "writing_keys"),
    ("press control c", "writing_keys"),
    ("press up <REPEAT>", "writing_keys"),
    ("hit enter", "writing_keys"),

    # Agents (safe navigation/status only)
    ("next agent", "agent_next"),
    ("go to the next agent", "agent_next"),
    ("agent that needs me", "agent_next"),
    ("agent 2", "agent_go"),
    ("go to agent 3", "agent_go"),
    ("switch to agent claude", "agent_go"),
    ("agent status", "agent_status"),
    ("what are the agents doing", "agent_status"),
    ("how are my agents doing", "agent_status"),

    # Explicit Negative / Out-of-domain class (ABSTAIN)
    ("good morning everyone", ABSTAIN_LABEL),
    ("how is your day going", ABSTAIN_LABEL),
    ("let us talk about the design", ABSTAIN_LABEL),
    ("we should review the roadmap", ABSTAIN_LABEL),
    ("thanks for helping with that", ABSTAIN_LABEL),
    ("check the oven timer", ABSTAIN_LABEL),
    ("buy groceries after work", ABSTAIN_LABEL),
    ("the coffee tastes bitter", ABSTAIN_LABEL),
    ("walk the dog in the park", ABSTAIN_LABEL),
    ("book a flight to tokyo", ABSTAIN_LABEL),
    ("cook dinner tonight", ABSTAIN_LABEL),
    ("open the kitchen window", ABSTAIN_LABEL),
    ("close the front door", ABSTAIN_LABEL),
    ("lock the bicycle outside", ABSTAIN_LABEL),
    ("turn right at the corner", ABSTAIN_LABEL),
    ("volume of a sphere formula", ABSTAIN_LABEL),
    ("float down the river slowly", ABSTAIN_LABEL),
    ("pin the note to the corkboard", ABSTAIN_LABEL),
    ("send flowers to mom", ABSTAIN_LABEL),
    ("paste glue onto the cardboard", ABSTAIN_LABEL),
    ("play chess with friends", ABSTAIN_LABEL),
    ("search inside the backpack", ABSTAIN_LABEL),
    ("run around the track", ABSTAIN_LABEL),
    ("cut the vegetables finely", ABSTAIN_LABEL),
    ("copy the recipe into a notebook", ABSTAIN_LABEL),
    ("delete old emails from archive", ABSTAIN_LABEL),
    ("switch lanes carefully", ABSTAIN_LABEL),
    ("focus on the big picture", ABSTAIN_LABEL),
    ("go to bed early", ABSTAIN_LABEL),
    ("next week looks busy", ABSTAIN_LABEL),
    ("open source licensing models", ABSTAIN_LABEL),
    ("brighter days ahead", ABSTAIN_LABEL),
    ("mute swan on the lake", ABSTAIN_LABEL),
    ("screenshot resolution comparison", ABSTAIN_LABEL),
    ("two times five equals ten", ABSTAIN_LABEL),
    ("three chairs around the table", ABSTAIN_LABEL),
    ("check my calendar next month", ABSTAIN_LABEL),
    ("bring lunch to the office", ABSTAIN_LABEL),
    ("put the cup on the coaster", ABSTAIN_LABEL),
    ("move the sofa near the wall", ABSTAIN_LABEL),
)


# ── Deterministic Offline Vectorizer & Multinomial Logistic Regression ──────────


class _TfidfFeaturizer:
    """Pure-NumPy word 1-2 gram + char 3-5 gram TF-IDF + structural indicator featurizer."""

    def __init__(self) -> None:
        self.vocab: dict[str, int] = {}
        self.idf: np.ndarray = np.array([], dtype=np.float64)

    @staticmethod
    def _tokens(text: str, tags: dict[str, Any] | None = None) -> list[str]:
        toks: list[str] = []
        words = text.split()
        for w in words:
            toks.append("w:" + w)
        for i in range(len(words) - 1):
            toks.append("b:" + words[i] + "_" + words[i + 1])
        # Character 3-4 grams over non-placeholder words for ASR typo/morphology tolerance.
        for w in words:
            if w.startswith("<") and w.endswith(">"):
                continue
            padded = f"^{w}$"
            for n in (3, 4):
                if len(padded) >= n:
                    for i in range(len(padded) - n + 1):
                        toks.append("c:" + padded[i : i + n])
        toks.append(f"len:{min(len(words), 8)}")
        if tags:
            for k, v in sorted(tags.items()):
                if v:
                    toks.append("tag:" + k)
        return toks

    def fit(self, samples: list[tuple[str, dict[str, Any]]]) -> np.ndarray:
        df: dict[str, int] = {}
        doc_tokens: list[list[str]] = []
        for text, tags in samples:
            toks = self._tokens(text, tags)
            doc_tokens.append(toks)
            for tok in set(toks):
                df[tok] = df.get(tok, 0) + 1
        # Keep deterministic sorted vocabulary.
        vocab_items = sorted(df.keys())
        self.vocab = {tok: i for i, tok in enumerate(vocab_items)}
        n_docs = len(samples)
        self.idf = np.array([math.log((1.0 + n_docs) / (1.0 + df[tok])) + 1.0 for tok in vocab_items], dtype=np.float64)
        X = np.zeros((n_docs, len(self.vocab)), dtype=np.float64)
        for row_i, toks in enumerate(doc_tokens):
            self._fill_row(X[row_i], toks)
        return X

    def _fill_row(self, row: np.ndarray, toks: list[str]) -> None:
        counts: dict[int, int] = {}
        for tok in toks:
            idx = self.vocab.get(tok)
            if idx is not None:
                counts[idx] = counts.get(idx, 0) + 1
        if not counts:
            return
        for idx, c in counts.items():
            row[idx] = (1.0 + math.log(c)) * self.idf[idx]
        norm = float(np.linalg.norm(row))
        if norm > 0.0:
            row /= norm

    def transform_one(self, text: str, tags: dict[str, Any] | None = None) -> np.ndarray:
        row = np.zeros(len(self.vocab), dtype=np.float64)
        self._fill_row(row, self._tokens(text, tags))
        return row


class TrainedIntentClassifier:
    """Deterministic L2-regularized Multinomial Logistic Regression (Softmax) intent model."""

    def __init__(self, l2: float = 2.5e-4, temperature: float = 0.55) -> None:
        self.l2 = float(l2)
        self.temperature = float(temperature)
        self.featurizer = _TfidfFeaturizer()
        self.labels: tuple[str, ...] = ()
        self.W: np.ndarray = np.zeros((0, 0), dtype=np.float64)
        self.b: np.ndarray = np.zeros((0,), dtype=np.float64)
        self.train_ms: float = 0.0
        self.n_train_examples: int = 0

    @staticmethod
    def _synthetic_tags(template: str) -> dict[str, Any]:
        return {
            "has_app": "<APP>" in template,
            "has_screen": "<SCREEN>" in template,
            "has_ws": "<WS>" in template,
            "has_panel": "<PANEL>" in template,
            "has_page": "<PAGE>" in template,
            "has_dir": bool(re.search(r"\b(left|right|up|down|above|below)\b", template)),
            "has_cider": "<CIDER>" in template,
            "has_repeat": "<REPEAT>" in template,
        }

    def fit(self, examples: tuple[tuple[str, str], ...] = TRAINING_EXAMPLES) -> "TrainedIntentClassifier":
        t0 = time.perf_counter()
        self.n_train_examples = len(examples)
        labels = sorted({y for _, y in examples})
        self.labels = tuple(labels)
        label_to_idx = {lab: i for i, lab in enumerate(self.labels)}
        samples = [(x, self._synthetic_tags(x)) for x, _ in examples]
        X = self.featurizer.fit(samples)
        y = np.array([label_to_idx[lab] for _, lab in examples], dtype=np.int64)
        n_samples, n_features = X.shape
        n_classes = len(self.labels)

        # Class-balanced weights so ABSTAIN does not dominate via raw sample count.
        counts = np.bincount(y, minlength=n_classes).astype(np.float64)
        inv = n_samples / (n_classes * np.maximum(counts, 1.0))
        sample_w = np.clip(inv[y], 0.25, 2.5)
        sample_w /= sample_w.mean()

        Y_onehot = np.zeros((n_samples, n_classes), dtype=np.float64)
        Y_onehot[np.arange(n_samples), y] = 1.0

        def loss_and_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
            W = params[: n_classes * n_features].reshape(n_classes, n_features)
            b = params[n_classes * n_features :]
            logits = X @ W.T + b
            logits -= logits.max(axis=1, keepdims=True)
            exp_l = np.exp(logits)
            probs = exp_l / exp_l.sum(axis=1, keepdims=True)
            nll = -np.sum(sample_w * np.log(np.maximum(probs[np.arange(n_samples), y], 1e-12))) / n_samples
            reg = 0.5 * self.l2 * float(np.sum(W * W))
            diff = (probs - Y_onehot) * (sample_w[:, None] / n_samples)
            grad_W = diff.T @ X + self.l2 * W
            grad_b = diff.sum(axis=0)
            return float(nll + reg), np.concatenate([grad_W.ravel(), grad_b])

        init = np.zeros(n_classes * n_features + n_classes, dtype=np.float64)
        if _scipy_minimize is not None:
            res = _scipy_minimize(
                loss_and_grad,
                init,
                method="L-BFGS-B",
                jac=True,
                options={"maxiter": 90, "ftol": 1e-6},
            )
            params = res.x
        else:  # pragma: no cover - fallback if scipy missing
            params = init
            lr = 2.0
            for _ in range(400):
                _, g = loss_and_grad(params)
                params -= lr * g

        self.W = params[: n_classes * n_features].reshape(n_classes, n_features).copy()
        self.b = params[n_classes * n_features :].copy()
        self.train_ms = (time.perf_counter() - t0) * 1000.0
        return self

    def predict_proba(self, abstracted: str, tags: dict[str, Any]) -> dict[str, float]:
        x = self.featurizer.transform_one(abstracted, tags)
        logits = (self.W @ x + self.b) / max(self.temperature, 1e-3)
        logits -= logits.max()
        exp_l = np.exp(logits)
        probs = exp_l / exp_l.sum()
        return {lab: float(probs[i]) for i, lab in enumerate(self.labels)}

    def parameter_bytes(self) -> int:
        return int(self.W.nbytes + self.b.nbytes + self.featurizer.idf.nbytes)

    def save(self, path: Path) -> None:
        """Persist deterministic weights locally (no pickle, safe JSON/npz)."""
        doc = {
            "model_version": MODEL_VERSION,
            "l2": self.l2,
            "temperature": self.temperature,
            "labels": list(self.labels),
            "vocab": self.featurizer.vocab,
            "idf": self.featurizer.idf.tolist(),
            "W": self.W.tolist(),
            "b": self.b.tolist(),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "TrainedIntentClassifier":
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("model_version") != MODEL_VERSION:
            raise ValueError("incompatible local intent model version")
        m = cls(l2=float(doc["l2"]), temperature=float(doc["temperature"]))
        m.labels = tuple(doc["labels"])
        m.featurizer.vocab = {str(k): int(v) for k, v in doc["vocab"].items()}
        m.featurizer.idf = np.array(doc["idf"], dtype=np.float64)
        m.W = np.array(doc["W"], dtype=np.float64)
        m.b = np.array(doc["b"], dtype=np.float64)
        return m


_DEFAULT_MODEL: TrainedIntentClassifier | None = None


def get_model() -> TrainedIntentClassifier:
    global _DEFAULT_MODEL
    if _DEFAULT_MODEL is None:
        _DEFAULT_MODEL = TrainedIntentClassifier().fit(TRAINING_EXAMPLES)
    return _DEFAULT_MODEL


# ── Exact Grammar Fast-Path & Canonical Compilation ─────────────────────────────


def _compile_canonical(verb: str, slots: dict[str, Any]) -> str | None:
    """Compile a validated (verb, slots) pair into a canonical F10 command string."""
    if verb == "workspace":
        n = slots.get("n")
        return f"workspace {n}" if isinstance(n, int) and 1 <= n <= 10 else None
    if verb == "workspace_monitor":
        n, to = slots.get("n"), slots.get("to")
        scr = _screen_to_canonical(to)
        return f"workspace {n} on {scr}" if isinstance(n, int) and 1 <= n <= 10 and scr else None
    if verb == "workspace_step":
        step = slots.get("step")
        return "next workspace" if step == 1 else ("previous workspace" if step == -1 else None)
    if verb == "workspace_empty":
        return "empty workspace"
    if verb == "workspace_back":
        return "last workspace"
    if verb == "monitor":
        to = slots.get("to")
        if to in ("next", "previous"):
            return f"{to} monitor"
        scr = _screen_to_canonical(to)
        return f"focus {scr}" if scr else None
    if verb == "move_monitor":
        scr = _screen_to_canonical(slots.get("to"))
        return f"move this to {scr}" if scr else None
    if verb == "move_workspace":
        n = slots.get("n")
        if not (isinstance(n, int) and 1 <= n <= 10):
            return None
        head = "send this to" if slots.get("stay") else "move this to"
        if slots.get("to") is not None:
            scr = _screen_to_canonical(slots["to"])
            return f"{head} workspace {n} on {scr}" if scr else None
        return f"{head} workspace {n}"
    if verb == "cycle":
        return "next window" if slots.get("step") == 1 else ("previous window" if slots.get("step") == -1 else None)
    if verb == "back":
        return "go back"
    if verb == "focus_dir":
        d = slots.get("dir")
        return f"focus {d}" if d in ("left", "right", "up", "down") else None
    if verb == "swap":
        d = slots.get("dir")
        return f"swap {d}" if d in ("left", "right", "up", "down") else None
    if verb == "window":
        op = slots.get("op")
        table = {
            "fullscreen": "fullscreen",
            "maximise": "maximise",
            "float": "float this",
            "tile": "tile this",
            "pin": "pin this",
            "unpin": "unpin this",
            "centre": "centre this",
            "bigger": "make it bigger",
            "smaller": "make it smaller",
            "wider": "make it wider",
            "narrower": "make it narrower",
            "taller": "make the window taller",
            "shorter": "make the window shorter",
            "minimise": "minimise this",
            "restore": "restore",
            "scratchpad": "move this to the scratchpad",
        }
        return table.get(op)
    if verb == "scratchpad":
        return "show the scratchpad"
    if verb == "close":
        return "close this window"
    if verb in ("open", "focus"):
        name = str(slots.get("name") or "").strip()
        return f"open {name}" if name else None
    if verb == "new":
        name = str(slots.get("name") or "").strip()
        if not name:
            return None
        return "new terminal" if name.lower() == "terminal" else f"new {name} window"
    if verb == "close_app":
        name = str(slots.get("name") or "").strip()
        return f"close {name}" if name else None
    if verb == "panel":
        name = slots.get("name")
        panel_canon = {
            "launcher": "open the launcher",
            "notifications": "open notifications",
            "clipboard": "open clipboard",
            "close": "close the panel",
            "wifi": "open wifi",
            "bluetooth": "open bluetooth",
            "sound": "open sound",
            "controls": "open controls",
            "agents": "open agents",
            "usage": "open usage",
            "system": "open the system panel",
            "cleanup": "open cleanup",
            "meeting": "open meetings",
            "media": "open media",
            "calendar": "open calendar",
            "power": "open the power menu",
            "theme": "open themes",
            "keys": "show keyboard shortcuts",
            "updates": "open updates",
            "switcher": "open the window switcher",
            "commands": "open voice commands",
        }
        return panel_canon.get(name)
    if verb == "settings":
        page = str(slots.get("page") or "")
        if not page:
            return "open settings"
        page_word = {
            "displays": "display",
            "notifs": "notifications",
            "motion": "accessibility",
            "pointer": "mouse",
            "saver": "screensaver",
            "time": "reminders",
            "island": "island behaviour",
        }.get(page, page)
        return f"{page_word} settings"
    if verb == "search":
        q = str(slots.get("text") or "").strip()
        return f"search for {q}" if 0 < len(q) <= 120 else None
    if verb == "screenshot":
        what = slots.get("what")
        return {
            "area": "screenshot area",
            "window": "screenshot this window",
            "screen": "screenshot the screen",
            "all": "screenshot everything",
        }.get(what)
    if verb == "lock":
        return "lock the screen"
    if verb == "dnd":
        return "do not disturb" if slots.get("on") else "turn off do not disturb"
    if verb == "run":
        name = str(slots.get("name") or "").strip()
        return f"run {name}" if name else None
    if verb == "media":
        op = slots.get("op")
        return {"play": "play", "pause": "pause", "play_pause": "play pause", "next": "next track", "previous": "previous track"}.get(op)
    if verb == "cider":
        op = slots.get("op")
        if op == "now":
            return "what is playing"
        if op == "like":
            return "like this song"
        if op in ("play", "pause", "play_pause", "next", "previous"):
            return f"{'play pause' if op == 'play_pause' else op} on cider"
        if op == "search":
            q = str(slots.get("query") or "").strip()
            kind = str(slots.get("kind") or "any")
            if not q or len(q) > 120:
                return None
            prefix = {"songs": "play song", "albums": "play album", "artists": "play artist", "any": "play"}.get(kind)
            return f"{prefix} {q} on cider" if prefix else None
        return None
    if verb == "volume":
        op = slots.get("op")
        times = int(slots.get("times") or 1)
        if op == "mute":
            return "mute"
        if op == "unmute":
            return "unmute"
        if op in ("up", "down") and 1 <= times <= 10:
            return f"volume {op}" if times == 1 else f"volume {op} {times} times"
        return None
    if verb == "mic":
        return "mute the mic" if slots.get("op") == "mute" else None
    if verb == "brightness":
        op = slots.get("op")
        times = int(slots.get("times") or 1)
        if op in ("up", "down") and 1 <= times <= 10:
            return f"brightness {op}" if times == 1 else f"brightness {op} {times} times"
        return None
    if verb == "send":
        return "send"
    if verb == "newline":
        return "new paragraph" if slots.get("times") == 2 else "new line"
    if verb == "scratch":
        return "scratch that"
    if verb == "undo":
        return "undo"
    if verb == "redo":
        return "redo"
    if verb == "copy":
        return "copy that"
    if verb == "paste":
        return "paste"
    if verb == "cut":
        return "cut that"
    if verb == "select_all":
        return "select all"
    if verb == "delete_word":
        times = int(slots.get("times") or 1)
        if not 1 <= times <= 20:
            return None
        return "delete last word" if times == 1 else f"delete {times} words"
    if verb == "delete_sentence":
        return "delete the last sentence"
    if verb == "delete_line":
        return "delete line"
    if verb == "scroll":
        to = slots.get("to")
        return {"down": "scroll down", "up": "scroll up", "top": "scroll to the top", "bottom": "scroll to the bottom"}.get(to)
    if verb == "keys":
        chord = slots.get("chord") or {}
        mods = list(chord.get("mods") or [])
        key = str(chord.get("key") or "")
        times = int(slots.get("times") or 1)
        if not key or not 1 <= times <= 20:
            return None
        mod_words = {"CTRL": "control", "SHIFT": "shift", "ALT": "alt"}
        key_words = {
            "Return": "enter", "Escape": "escape", "Tab": "tab", "space": "space",
            "BackSpace": "backspace", "Delete": "delete", "Home": "home", "End": "end",
            "Prior": "page up", "Next": "page down", "Up": "up", "Down": "down",
            "Left": "left", "Right": "right", "slash": "slash", "period": "period",
            "comma": "comma", "minus": "minus",
        }
        kw = key_words.get(key, key.lower())
        parts = [mod_words[m] for m in mods if m in mod_words] + [kw]
        base = "press " + " ".join(parts)
        return base if times == 1 else f"{base} {times} times"
    if verb == "agent":
        return "next agent"
    if verb == "agent_go":
        if "n" in slots and isinstance(slots["n"], int) and 1 <= slots["n"] <= 20:
            return f"agent {slots['n']}"
        if "name" in slots and str(slots["name"]).strip():
            return f"go to agent {str(slots['name']).strip()}"
        return None
    if verb == "agent_status":
        return "agent status"
    return None


def _is_step_destructive(verb: str, slots: dict[str, Any], ctx: DesktopContext) -> bool:
    if verb in DESTRUCTIVE_VERBS:
        return True
    if verb == "keys":
        chord = slots.get("chord") or {}
        mods = list(chord.get("mods") or [])
        key = str(chord.get("key") or "").lower()
        combo = ("+".join(mods) + "+" + key).lstrip("+")
        if combo in DESTRUCTIVE_CHORDS:
            return True
        if combo in TERMINAL_DESTRUCTIVE_CHORDS and ctx.active_class and any(
            t in ctx.active_class.lower() for t in ("kitty", "foot", "alacritty", "ghostty", "wezterm", "terminal", "konsole", "xterm")
        ):
            return True
    if verb == "run":
        if desk_router.DESTRUCTIVE.search(desk_router.fold(str(slots.get("name") or ""))):
            return True
    return False


def validate_step_roundtrip(verb: str, slots: dict[str, Any], canonical: str) -> bool:
    """Verify that `canonical` round-trips cleanly through Shuush's real existing parsers."""
    if verb not in ALLOWED_VERBS or not canonical:
        return False
    if edit_mod.parse(canonical) is not None:
        return False
    if verb in ("agent_go", "agent_status"):
        ap = agents_mod.parse(canonical)
        if not ap:
            return False
        if verb == "agent_status":
            return ap.get("verb") == "status"
        return ap.get("verb") == "go"
    ap = agents_mod.parse(canonical)
    if ap is not None and not ap.get("soft"):
        # Avoid accidental hard capture by agents module (e.g. bare "agents").
        return False
    dp = desk_router.parse_said(canonical, alias={})
    if dp is not None:
        if verb == "focus" and dp.get("verb") == "open":
            return True
        return dp.get("verb") == verb
    cp = core_grammar.parse(canonical, alias={})
    if verb == "open" and cp.get("verb") == "focus":
        return True
    return cp.get("verb") == verb


# ── Exact Grammar Fast-Path for One Clause ──────────────────────────────────────


def _try_exact_grammar(clause: str, ctx: DesktopContext) -> IntentStep | None:
    """Parse a single clause using Shuush's existing deterministic grammars, grounded in ctx."""
    t = _normalise_clause(clause)
    if not t:
        return None
    # Check agents safe subset first.
    ap = agents_mod.parse(t)
    if ap is not None:
        av = ap.get("verb")
        if av == "status":
            canon = _compile_canonical("agent_status", {})
            if canon and validate_step_roundtrip("agent_status", {}, canon):
                return IntentStep("agent_status", {}, canon, "agent_status", "grammar", 0.99, 0.99)
        if av == "go" and not ap.get("soft"):
            slots: dict[str, Any] = {}
            if "n" in ap:
                n = int(ap["n"])
                if ctx.agents and not any(int(a.get("n") or 0) == n for a in ctx.agents):
                    return None
                slots["n"] = n
            elif "name" in ap:
                if ctx.agents:
                    hits, _ = agents_mod.pick(str(ap["name"]), list(ctx.agents))
                    if len(hits) != 1:
                        return None
                    slots["name"] = str(hits[0].get("name") or ap["name"])
                else:
                    slots["name"] = str(ap["name"])
            canon = _compile_canonical("agent_go", slots)
            if canon and validate_step_roundtrip("agent_go", slots, canon):
                return IntentStep("agent_go", slots, canon, "agent_go", "grammar", 0.99, 0.99)
        if av in ("answer", "tell", "stop", "slash"):
            return None

    # Desktop grammar exact parse.
    dp = desk_grammar.parse(t)
    if dp is not None:
        v = str(dp["verb"])
        if v not in ALLOWED_VERBS:
            return None
        slots = {k: val for k, val in dp.items() if k != "verb"}
        # Ground dynamic slots strictly against DesktopContext!
        if v in ("open", "close_app"):
            grounded = _ground_app(str(slots.get("name") or ""), ctx)
            if not grounded:
                return None
            slots["name"] = grounded
        elif v == "new":
            nm = str(slots.get("name") or "")
            if nm != "terminal":
                grounded = _ground_app(nm, ctx)
                if not grounded:
                    return None
                slots["name"] = grounded
        elif v in ("monitor", "move_monitor"):
            scr = _ground_screen(slots.get("to"), ctx)
            if scr is None:
                return None
            slots["to"] = scr
        elif v == "workspace_monitor":
            scr = _ground_screen(slots.get("to"), ctx)
            if scr is None:
                return None
            slots["to"] = scr
        elif v == "move_workspace" and slots.get("to") is not None:
            scr = _ground_screen(slots.get("to"), ctx)
            if scr is None:
                return None
            slots["to"] = scr
        elif v == "run":
            hit = _ground_bind(str(slots.get("name") or ""), ctx)
            if hit is not None:
                slots["name"] = hit[0]
            else:
                grounded = _ground_app(str(slots.get("name") or ""), ctx)
                if not grounded:
                    return None
                v = "open"
                slots = {"name": grounded}
        elif v in ("panel", "settings", "search", "screenshot", "dnd") and not ctx.has_kuwai:
            return None
        canon = _compile_canonical(v, slots)
        if canon and validate_step_roundtrip(v, slots, canon):
            return IntentStep(
                verb=v,
                slots=slots,
                canonical=canon,
                intent=f"grammar:{v}",
                source="grammar",
                confidence=0.99,
                margin=0.99,
                destructive=_is_step_destructive(v, slots, ctx),
                requires_target_window=v in WINDOW_TARGET_VERBS,
            )
        return None

    # Core grammar exact parse BEFORE palette bind match (mirrors shuush_do_desktop.py).
    cp = core_grammar._parse(t)
    cv = str(cp.get("verb") or "miss")
    if cv in ALLOWED_VERBS:
        slots = {k: val for k, val in cp.items() if k != "verb"}
        if cv == "focus":
            grounded = _ground_app(str(slots.get("name") or ""), ctx)
            if not grounded:
                return None
            cv = "open"
            slots = {"name": grounded}
        canon = _compile_canonical(cv, slots)
        if canon and validate_step_roundtrip(cv, slots, canon):
            return IntentStep(
                verb=cv,
                slots=slots,
                canonical=canon,
                intent=f"grammar:{cv}",
                source="grammar",
                confidence=0.99,
                margin=0.99,
                destructive=_is_step_destructive(cv, slots, ctx),
                requires_target_window=cv in WINDOW_TARGET_VERBS,
            )

    # Exact bind match by description alone (cached O(1) lookup, only when core & desktop did not claim it).
    if ctx.has_kuwai and ctx.palette:
        folded_t = desk_router.fold(t)
        unique_texts = _palette_exact_map(ctx.palette).get(folded_t) or []
        if len(unique_texts) == 1:
            btext = unique_texts[0]
            canon = _compile_canonical("run", {"name": btext})
            if canon and validate_step_roundtrip("run", {"name": btext}, canon):
                return IntentStep(
                    verb="run",
                    slots={"name": btext},
                    canonical=canon,
                    intent="grammar:bind",
                    source="grammar",
                    confidence=0.98,
                    margin=0.98,
                    destructive=_is_step_destructive("run", {"name": btext}, ctx),
                )
    return None


# ── Model-Predicted Intent -> Grounded Slot Extraction & Residual Guard ─────────

FUNCTION_AND_POLITE_WORDS = frozenset({
    "the", "a", "an", "this", "that", "it", "my", "me", "to", "onto", "on", "in", "into", "of", "for",
    "over", "up", "down", "out", "back", "now", "please", "just", "bit", "little", "more", "very",
    "window", "app", "application", "screen", "monitor", "display", "workspace", "desktop", "space",
    "number", "times", "once", "twice", "thrice", "couple", "few", "by", "here", "there", "all",
    "go", "switch", "jump", "take", "show", "bring", "pull", "fire", "open", "launch", "start",
    "focus", "move", "send", "put", "throw", "shift", "push", "toss", "make", "turn", "set", "toggle",
    "get", "keep", "run", "do", "press", "hit", "tap", "key", "snap", "hop", "stash", "expand",
    "cider", "music", "audio", "sound", "playback", "track", "song", "volume", "brightness", "panel",
    "settings", "preferences", "menu", "mode", "notifications", "quiet", "silence", "disturb", "not",
    "mic", "microphone", "off", "enable", "disable", "mute", "unmute", "raise", "lower", "increase",
    "decrease", "boost", "louder", "quieter", "softer", "brighter", "dimmer", "darker", "dim",
    "play", "pause", "resume", "unpause", "hold", "stop", "skip", "next", "previous", "prior", "last",
    "empty", "fresh", "new", "another", "first", "second", "third", "fourth", "fifth", "other",
    "left", "right", "above", "below", "laptop", "main", "primary", "external", "big", "large",
    "larger", "largest", "biggest", "fullscreen", "full", "maximise", "maximize", "float", "floating",
    "tile", "tiled", "unfloat", "pin", "unpin", "everywhere", "every", "centre", "center", "bigger",
    "smaller", "wider", "narrower", "narrow", "taller", "shorter", "grow", "shrink", "minimise",
    "minimize", "hide", "restore", "unminimize", "hidden", "scratchpad", "close", "quit", "exit",
    "shut", "screenshot", "capture", "area", "region", "selection", "everything", "both", "lock",
    "computer", "like", "love", "what", "whats", "is", "playing", "scroll", "page", "top", "bottom",
    "copy", "paste", "cut", "undo", "redo", "select", "delete", "clear", "word", "words", "sentence",
    "line", "paragraph", "break", "scratch", "strike", "submit", "agent", "agents", "status", "doing",
    "are", "how", "everyone", "control", "ctrl", "alt", "escape", "enter", "return", "tab", "backspace",
    "arrow", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "dismiss", "controls", "quick", "picker", "sheet", "list", "voice", "commands", "shortcuts",
})


def _is_close_typo(word: str, vocab: frozenset[str] | set[str]) -> bool:
    if len(word) < 5:
        return False
    for target in vocab:
        if abs(len(target) - len(word)) <= 2 and len(target) >= 5:
            if difflib.SequenceMatcher(None, word, target).ratio() >= 0.82:
                return True
    return False


def _unexplained_tokens(clause_norm: str, consumed_words: set[str]) -> list[str]:
    """Content words not explained by command vocabulary, grounded slots, or near ASR typos."""
    toks = [w for w in clause_norm.split() if w and not w.isdigit()]
    out: list[str] = []
    for w in toks:
        if w in FUNCTION_AND_POLITE_WORDS or w in consumed_words:
            continue
        if _is_close_typo(w, FUNCTION_AND_POLITE_WORDS) or (consumed_words and _is_close_typo(w, consumed_words)):
            continue
        out.append(w)
    return out


def _extract_app_from_clause(t: str, ctx: DesktopContext) -> tuple[str, set[str]] | None:
    """Find a uniquely grounded (app_name, matched_words) inside a natural clause."""
    # First try explicit object after an app verb.
    m = re.search(
        r"\b(?:open|launch|start|go to|switch to|focus|bring up|pull up|fire up|bring|show me|show|close|quit|exit|shut|new|another)\s+(.+)$",
        t,
    )
    if m:
        tail = re.sub(r"\s+(?:back|up|now|window|app|application|please|on\s+my\s+desktop)$", "", m.group(1)).strip()
        tail = re.sub(r"\b(?:back to me|for me|again)\b", "", tail).strip()
        hit = _ground_app(tail, ctx)
        if hit:
            return hit, set(tail.split()) | set(core_grammar.normalise(hit).split())
    # Fallback: search for any known app phrase in the clause.
    matches: list[tuple[int, str, str]] = []
    for canon, als in _known_apps(ctx):
        for nm in (canon, *als):
            nn = core_grammar.normalise(nm)
            if nn and len(nn) >= 3 and re.search(rf"\b{re.escape(nn)}\b", t):
                matches.append((len(nn), canon, nn))
    if not matches:
        return None
    matches.sort(key=lambda x: -x[0])
    unique = list(dict.fromkeys(c for _, c, _ in matches))
    if len(unique) == 1:
        used = {w for _, c, nn in matches if c == unique[0] for w in nn.split()}
        return unique[0], used | set(core_grammar.normalise(unique[0]).split())
    return None


def _resolve_intent_slots(
    intent: str,
    t: str,
    ctx: DesktopContext,
    policy: PolicyConfig,
) -> tuple[str, dict[str, Any], set[str]] | None:
    """Extract & strictly ground (verb, slots, consumed_words) for a predicted intent."""
    consumed: set[str] = set()

    if intent == "workspace_go":
        n, had = _extract_workspace_num(t)
        if not had or n is None:
            return None
        scr, had_scr = _extract_screen_from_clause(t, ctx)
        if had_scr:
            if scr is None:
                return None
            return "workspace_monitor", {"n": n, "to": scr}, consumed
        return "workspace", {"n": n}, consumed

    if intent == "workspace_monitor_go":
        n, had_ws = _extract_workspace_num(t)
        scr, had_scr = _extract_screen_from_clause(t, ctx)
        if not had_ws or n is None or not had_scr or scr is None:
            return None
        if isinstance(scr, str) and scr.startswith("named:"):
            consumed.add(scr[6:])
        return "workspace_monitor", {"n": n, "to": scr}, consumed

    if intent == "workspace_step_next":
        return "workspace_step", {"step": 1}, consumed
    if intent == "workspace_step_prev":
        return "workspace_step", {"step": -1}, consumed
    if intent == "workspace_empty":
        return "workspace_empty", {}, consumed
    if intent == "workspace_back":
        return "workspace_back", {}, consumed

    if intent == "monitor_focus":
        scr, had_scr = _extract_screen_from_clause(t, ctx)
        if not had_scr or scr is None:
            return None
        if isinstance(scr, str) and scr.startswith("named:"):
            consumed.add(scr[6:])
        return "monitor", {"to": scr}, consumed

    if intent == "window_move_monitor":
        scr, had_scr = _extract_screen_from_clause(t, ctx)
        if not had_scr or scr is None:
            return None
        if isinstance(scr, str) and scr.startswith("named:"):
            consumed.add(scr[6:])
        return "move_monitor", {"to": scr}, consumed

    if intent in ("window_move_workspace", "window_send_workspace"):
        n, had_ws = _extract_workspace_num(t)
        if not had_ws or n is None:
            return None
        scr, had_scr = _extract_screen_from_clause(t, ctx)
        if had_scr and scr is None:
            return None
        stay = intent == "window_send_workspace" or t.startswith(("send ", "throw ", "toss "))
        slots: dict[str, Any] = {"n": n, "stay": stay}
        if scr is not None:
            slots["to"] = scr
            if isinstance(scr, str) and scr.startswith("named:"):
                consumed.add(scr[6:])
        return "move_workspace", slots, consumed

    if intent == "window_cycle_next":
        return "cycle", {"step": 1}, consumed
    if intent == "window_cycle_prev":
        return "cycle", {"step": -1}, consumed
    if intent == "window_back":
        return "back", {}, consumed

    if intent in ("window_focus_dir", "window_swap_dir"):
        m = re.search(r"\b(left|right|up|down|above|below)\b", t)
        if not m:
            return None
        d = desk_grammar.DIRS[m.group(1)]
        return ("focus_dir" if intent == "window_focus_dir" else "swap"), {"dir": d}, consumed

    window_map = {
        "window_fullscreen": "fullscreen",
        "window_maximise": "maximise",
        "window_float": "float",
        "window_tile": "tile",
        "window_pin": "pin",
        "window_unpin": "unpin",
        "window_centre": "centre",
        "window_minimise": "minimise",
        "window_restore": "restore",
        "window_move_scratchpad": "scratchpad",
    }
    if intent in window_map:
        return "window", {"op": window_map[intent]}, consumed

    if intent == "window_resize":
        for kw, op in (
            ("wider", "wider"), ("narrower", "narrower"), ("narrow", "narrower"),
            ("taller", "taller"), ("shorter", "shorter"),
            ("bigger", "bigger"), ("larger", "bigger"), ("grow", "bigger"),
            ("smaller", "smaller"), ("shrink", "smaller"),
        ):
            if re.search(rf"\b{kw}\b", t):
                return "window", {"op": op}, consumed
        return None

    if intent == "scratchpad_toggle":
        return "scratchpad", {}, consumed
    if intent == "window_close":
        # If clause explicitly names an app, defer to close_app grounding.
        app_hit = _extract_app_from_clause(t, ctx)
        if app_hit:
            app, used = app_hit
            consumed.update(used)
            return "close_app", {"name": app}, consumed
        return "close", {}, consumed

    if intent == "app_open":
        app_hit = _extract_app_from_clause(t, ctx)
        if not app_hit:
            return None
        app, used = app_hit
        consumed.update(used)
        return "open", {"name": app}, consumed

    if intent == "app_new":
        if re.search(r"\b(?:terminal|shell|console)\b", t):
            consumed.update({"terminal", "shell", "console"})
            return "new", {"name": "terminal"}, consumed
        app_hit = _extract_app_from_clause(t, ctx)
        if not app_hit:
            return None
        app, used = app_hit
        consumed.update(used)
        return "new", {"name": app}, consumed

    if intent == "app_close":
        app_hit = _extract_app_from_clause(t, ctx)
        if not app_hit:
            return None
        app, used = app_hit
        consumed.update(used)
        return "close_app", {"name": app}, consumed

    if intent == "panel_open":
        if not ctx.has_kuwai:
            return None
        for syn in sorted(PANEL_LOOKUP, key=len, reverse=True):
            if re.search(rf"\b{re.escape(syn)}\b", t):
                consumed.update(syn.split())
                return "panel", {"name": PANEL_LOOKUP[syn]}, consumed
        return None

    if intent == "panel_close":
        return ("panel", {"name": "close"}, consumed) if ctx.has_kuwai else None

    if intent == "settings_open":
        if not ctx.has_kuwai:
            return None
        for syn in sorted(SETTINGS_PAGE_LOOKUP, key=len, reverse=True):
            if re.search(rf"\b{re.escape(syn)}\b", t):
                consumed.update(syn.split())
                return "settings", {"page": SETTINGS_PAGE_LOOKUP[syn]}, consumed
        if re.search(r"\b(?:settings|preferences)\b", t):
            return "settings", {"page": ""}, consumed
        return None

    if intent == "launcher_search":
        if not ctx.has_kuwai:
            return None
        m = re.fullmatch(r"(?:search the launcher for|search for|look up|find app|search)\s+(.+)", t)
        if not m:
            return None
        q = m.group(1).strip()
        if not q or len(q) > 120 or not (set(q.split()) - {"the", "a", "an", "me", "it", "this", "that", "for", "to"}):
            return None
        consumed.update(q.split())
        return "search", {"text": q}, consumed

    if intent == "screenshot":
        if not ctx.has_kuwai:
            return None
        if re.search(r"\b(?:everything|all\s+(?:screens?|monitors?)|every\s+(?:screen|monitor)|both\s+(?:screens?|monitors?))\b", t):
            return "screenshot", {"what": "all"}, consumed
        if re.search(r"\bwindow\b", t):
            return "screenshot", {"what": "window"}, consumed
        if re.search(r"\b(?:the\s+screen|this\s+screen|monitor|full\s+screenshot)\b", t):
            return "screenshot", {"what": "screen"}, consumed
        return "screenshot", {"what": "area"}, consumed

    if intent == "screen_lock":
        if not re.search(r"\b(?:screen|computer|desktop|session|up)\b", t) and t != "lock":
            return None
        return "lock", {}, consumed

    if intent == "dnd_on":
        return ("dnd", {"on": True}, consumed) if ctx.has_kuwai else None
    if intent == "dnd_off":
        return ("dnd", {"on": False}, consumed) if ctx.has_kuwai else None

    if intent == "bind_run":
        if not ctx.has_kuwai:
            return None
        q = re.sub(r"^run\s+(?:the\s+)?", "", t).strip()
        hit = _ground_bind(q, ctx)
        if hit is None:
            return None
        consumed.update(q.split())
        return "run", {"name": hit[0]}, consumed

    if intent in ("media_play", "media_pause", "media_play_pause", "media_next", "media_previous"):
        op = intent.removeprefix("media_")
        if re.search(r"\b(?:on|in)\s+cider\b", t):
            return "cider", {"op": op}, consumed
        return "media", {"op": op}, consumed

    if intent == "cider_like":
        return "cider", {"op": "like"}, consumed
    if intent == "cider_now":
        return "cider", {"op": "now"}, consumed
    if intent == "cider_search":
        m = re.fullmatch(r"play\s+(?:(?:the\s+)?(song|artist|album)\s+|(?:music\s+|songs\s+)?by\s+)?(.{1,120})\s+(?:on|in)\s+cider", t)
        if not m:
            return None
        kind = m.group(1) or ("artist" if re.match(r"play\s+(?:(?:music|songs)\s+)?by\s+", t) else "")
        q = m.group(2).strip()
        if not q:
            return None
        consumed.update(q.split())
        return "cider", {"op": "search", "kind": kind + "s" if kind else "any", "query": q}, consumed

    if intent in ("volume_up", "volume_down"):
        _, times, _ = _extract_repeat(t, 1, 10)
        if times is None:
            return None
        return "volume", {"op": "up" if intent == "volume_up" else "down", "times": times}, consumed
    if intent == "volume_mute":
        return "volume", {"op": "mute", "times": 1}, consumed
    if intent == "volume_unmute":
        return "volume", {"op": "unmute", "times": 1}, consumed
    if intent == "mic_mute":
        return "mic", {"op": "mute"}, consumed

    if intent in ("brightness_up", "brightness_down"):
        _, times, _ = _extract_repeat(t, 1, 10)
        if times is None:
            return None
        return "brightness", {"op": "up" if intent == "brightness_up" else "down", "times": times}, consumed

    if intent == "writing_send":
        return "send", {}, consumed
    if intent == "writing_newline":
        return "newline", {"times": 2 if "paragraph" in t else 1}, consumed
    if intent == "writing_scratch":
        return "scratch", {}, consumed
    if intent == "writing_undo":
        return "undo", {}, consumed
    if intent == "writing_redo":
        return "redo", {}, consumed
    if intent == "writing_copy":
        return "copy", {}, consumed
    if intent == "writing_paste":
        return "paste", {}, consumed
    if intent == "writing_cut":
        return "cut", {}, consumed
    if intent == "writing_select_all":
        return "select_all", {}, consumed
    if intent == "writing_delete_sentence":
        return "delete_sentence", {}, consumed
    if intent == "writing_delete_line":
        return "delete_line", {}, consumed
    if intent == "writing_delete_word":
        m = re.search(r"\b([a-z0-9]+)\s+words?\b", t)
        if m:
            n = _parse_number_any(m.group(1))
            if n is None or not 1 <= n <= 20:
                return None
            return "delete_word", {"times": n}, consumed
        return "delete_word", {"times": 1}, consumed
    if intent == "writing_scroll":
        for kw, to in (("top", "top"), ("bottom", "bottom"), ("up", "up"), ("down", "down")):
            if re.search(rf"\b{kw}\b", t):
                return "scroll", {"to": to}, consumed
        return None
    if intent == "writing_keys":
        m = re.match(r"^(?:press|hit|push|tap|key)\s+(.+)$", t)
        if not m:
            return None
        pr = core_grammar._press(m.group(1))
        if not pr:
            return None
        consumed.update(m.group(1).split())
        return "keys", {"chord": pr["chord"], "times": pr["times"]}, consumed

    if intent == "agent_next":
        return "agent", {}, consumed
    if intent == "agent_status":
        return "agent_status", {}, consumed
    if intent == "agent_go":
        ap = agents_mod.parse(t)
        if not ap or ap.get("verb") != "go":
            return None
        slots = {}
        if "n" in ap:
            n = int(ap["n"])
            if ctx.agents and not any(int(a.get("n") or 0) == n for a in ctx.agents):
                return None
            slots["n"] = n
        elif "name" in ap:
            if ctx.agents:
                hits, _ = agents_mod.pick(str(ap["name"]), list(ctx.agents))
                if len(hits) != 1:
                    return None
                slots["name"] = str(hits[0].get("name") or ap["name"])
                consumed.update(core_grammar.normalise(slots["name"]).split())
            else:
                slots["name"] = str(ap["name"])
                consumed.update(core_grammar.normalise(slots["name"]).split())
        return "agent_go", slots, consumed

    return None


def _predict_clause_with_model(
    clause: str,
    ctx: DesktopContext,
    model: TrainedIntentClassifier,
    policy: PolicyConfig,
) -> tuple[IntentStep | None, str]:
    """Run trained local intent model + grounding + residual guard + roundtrip schema check."""
    t = _normalise_clause(clause)
    if not t:
        return None, "empty_clause"

    # Quick out-of-range workspace/monitor rejection before classification.
    ws_n, had_ws = _extract_workspace_num(t)
    if had_ws and ws_n is None:
        return None, "ungrounded_workspace"
    scr, had_scr = _extract_screen_from_clause(t, ctx)
    if had_scr and scr is None:
        return None, "ungrounded_screen"

    abstracted, tags = _abstract_clause(t, ctx)
    probs = model.predict_proba(abstracted, tags)
    p_abstain = probs.get(ABSTAIN_LABEL, 0.0)
    ranked = sorted(probs.items(), key=lambda kv: -kv[1])
    top1_label, top1_p = ranked[0]
    top2_p = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = top1_p - top2_p

    if top1_label == ABSTAIN_LABEL or p_abstain > policy.max_abstain_prob:
        return None, "abstain_class"
    if top1_p < policy.min_confidence:
        return None, "low_confidence"
    if margin < policy.min_margin:
        return None, "low_margin"

    resolved = _resolve_intent_slots(top1_label, t, ctx, policy)
    if resolved is None:
        return None, "ungrounded_slots"
    verb, slots, consumed = resolved

    if len(_unexplained_tokens(t, consumed)) > policy.max_unexplained_tokens:
        return None, "unexplained_tokens"

    canonical = _compile_canonical(verb, slots)
    if not canonical or not validate_step_roundtrip(verb, slots, canonical):
        return None, "schema_roundtrip_failed"

    step = IntentStep(
        verb=verb,
        slots=slots,
        canonical=canonical,
        intent=top1_label,
        source="model",
        confidence=top1_p,
        margin=margin,
        destructive=_is_step_destructive(verb, slots, ctx),
        requires_target_window=verb in WINDOW_TARGET_VERBS,
    )
    return step, "ok"


# ── End-to-End Multi-Step Predictor & Schema Validator ──────────────────────────


def predict(
    text: str,
    ctx: DesktopContext,
    *,
    model: TrainedIntentClassifier | None = None,
    policy: PolicyConfig = DEFAULT_POLICY,
) -> IntentPlan:
    """Predict a constrained, validated single- or multi-step F10 action plan, or abstain."""
    t0 = time.perf_counter()

    def elapsed_ms() -> float:
        return (time.perf_counter() - t0) * 1000.0

    guard = check_guardrails(text, ctx)
    if guard is not None:
        reason, redacted = guard
        return IntentPlan(
            decision="abstain",
            reason=reason,
            latency_ms=elapsed_ms(),
            privacy_redacted=redacted,
        )

    max_steps = min(max(1, policy.max_steps), MAX_STEPS)
    clauses = segment_clauses(text, max_steps=max_steps)
    if clauses is None:
        return IntentPlan(decision="abstain", reason="too_many_steps", latency_ms=elapsed_ms())
    if not clauses:
        return IntentPlan(decision="abstain", reason="empty_input", latency_ms=elapsed_ms())

    clf = model
    steps: list[IntentStep] = []
    launched_app = False
    open_app_names = {
        core_grammar.normalise(APP_ALIASES.get(str(w.get("class") or "").lower(), (str(w.get("class") or ""), ()))[0])
        for w in ctx.windows
    }

    for idx, clause in enumerate(clauses):
        # Re-check per-clause guardrails for mixed chains.
        c_guard = check_guardrails(clause, ctx)
        if c_guard is not None:
            reason, redacted = c_guard
            return IntentPlan(decision="abstain", reason=f"step_{idx + 1}_{reason}", latency_ms=elapsed_ms(), privacy_redacted=redacted)

        step = _try_exact_grammar(clause, ctx) if policy.use_grammar_fastpath else None
        if step is None:
            if clf is None:
                clf = get_model()
            step, why = _predict_clause_with_model(clause, ctx, clf, policy)
            if step is None:
                return IntentPlan(decision="abstain", reason=f"step_{idx + 1}_{why}", latency_ms=elapsed_ms())

        # Track whether an earlier step cold-launches an app (not currently open).
        note = ""
        if step.verb in STEP_LAUNCH_VERBS:
            app_norm = core_grammar.normalise(str(step.slots.get("name") or ""))
            if step.verb == "new" or (app_norm and app_norm not in open_app_names):
                launched_app = True
        elif step.requires_target_window and launched_app:
            note = "after_launch_focus"

        # Refuse ambiguous destructive pronoun ("close it") after an uncertain launch.
        if step.verb == "close" and idx > 0 and launched_app:
            return IntentPlan(decision="abstain", reason="ambiguous_destructive_target", latency_ms=elapsed_ms())

        if note:
            step = IntentStep(
                verb=step.verb,
                slots=step.slots,
                canonical=step.canonical,
                intent=step.intent,
                source=step.source,
                confidence=step.confidence,
                margin=step.margin,
                destructive=step.destructive,
                requires_target_window=step.requires_target_window,
                execution_note=note,
            )
        steps.append(step)

    if not steps:
        return IntentPlan(decision="abstain", reason="no_steps", latency_ms=elapsed_ms())

    min_conf = min(s.confidence for s in steps)
    any_destructive = any(s.destructive for s in steps)
    any_model = any(s.source == "model" for s in steps)
    multistep = len(steps) > 1

    if any_destructive:
        decision = "confirm_voice"
        reason = "destructive_confirm"
        req_confirm, voice_only = True, True
    elif multistep and policy.confirm_multistep:
        decision = "confirm"
        reason = "multistep_confirm"
        req_confirm, voice_only = True, False
    elif any_model and policy.confirm_model_single:
        decision = "confirm"
        reason = "model_confirm"
        req_confirm, voice_only = True, False
    elif not multistep and not any_model and policy.auto_act_grammar_single:
        decision = "act"
        reason = "exact_grammar"
        req_confirm, voice_only = False, False
    else:
        decision = "act"
        reason = "ok"
        req_confirm, voice_only = False, False

    plan = IntentPlan(
        decision=decision,
        reason=reason,
        steps=tuple(steps),
        confidence=min_conf,
        requires_confirmation=req_confirm,
        voice_only_confirmation=voice_only,
        latency_ms=elapsed_ms(),
        privacy_redacted=False,
    )
    if not validate_plan_schema(plan.to_dict()):
        return IntentPlan(decision="abstain", reason="schema_validation_failed", latency_ms=elapsed_ms())
    return plan


def validate_plan_schema(doc: dict[str, Any]) -> bool:
    """Strict structural & safety validator for serialized IntentPlan dicts."""
    if not isinstance(doc, dict):
        return False
    required_top = {
        "schema_version", "decision", "reason", "steps", "confidence",
        "requires_confirmation", "voice_only_confirmation", "latency_ms", "privacy_redacted",
    }
    if set(doc.keys()) != required_top:
        return False
    if doc["schema_version"] != SCHEMA_VERSION:
        return False
    if doc["decision"] not in ("act", "confirm", "confirm_voice", "abstain"):
        return False
    if not isinstance(doc["steps"], list) or len(doc["steps"]) > MAX_STEPS:
        return False
    if doc["decision"] == "abstain" and doc["steps"]:
        return False
    if doc["decision"] != "abstain" and not doc["steps"]:
        return False
    any_destructive = False
    for st in doc["steps"]:
        if not isinstance(st, dict):
            return False
        if set(st.keys()) != {
            "verb", "slots", "canonical", "intent", "source",
            "confidence", "margin", "destructive", "requires_target_window", "execution_note",
        }:
            return False
        if st["verb"] not in ALLOWED_VERBS or not isinstance(st["slots"], dict):
            return False
        if not isinstance(st["canonical"], str) or not validate_step_roundtrip(st["verb"], st["slots"], st["canonical"]):
            return False
        if st["destructive"]:
            any_destructive = True
    if any_destructive and (doc["decision"] != "confirm_voice" or not doc["voice_only_confirmation"]):
        return False
    return True


# ── Integration Helpers for `shuush_do` (Read-Only Adapter & Safe Telemetry) ────


def telemetry_record(plan: IntentPlan) -> dict[str, Any]:
    """Counts-only, privacy-safe receipt row (mirrors shuush_do.py's do.jsonl contract)."""
    return {
        "schema_version": plan.schema_version,
        "decision": plan.decision,
        "reason": plan.reason,
        "step_count": len(plan.steps),
        "verbs": [s.verb for s in plan.steps],
        "sources": [s.source for s in plan.steps],
        "confidence": round(plan.confidence, 3),
        "destructive": any(s.destructive for s in plan.steps),
        "latency_ms": round(plan.latency_ms, 2),
        "privacy_redacted": plan.privacy_redacted,
    }


def plan_to_ask_payload(plan: IntentPlan, win: dict[str, Any]) -> dict[str, Any] | None:
    """Build a `shuush_do.ask(...)`-compatible confirmation card payload for a predicted plan."""
    if plan.decision not in ("confirm", "confirm_voice") or not plan.steps:
        return None
    if len(plan.steps) == 1:
        st = plan.steps[0]
        say = f"Did you mean “{st.canonical}”?"
    else:
        summary = " · ".join(f"{i + 1}. {s.canonical}" for i, s in enumerate(plan.steps))
        say = f"Run {len(plan.steps)} steps: {summary}?"[:120]
    return {
        "say": say,
        "voice": plan.voice_only_confirmation,
        "verb": "local_intent",
        "plan": {
            "do": "local_intent_seq",
            "steps": [{"canonical": s.canonical, "verb": s.verb, "destructive": s.destructive} for s in plan.steps],
            "window": {
                "address": str(win.get("address") or ""),
                "class": str(win.get("class") or ""),
            },
            "class": str(win.get("class") or ""),
            "verb": "local_intent",
        },
    }


def execute_plan_via_router(
    plan: IntentPlan,
    win: dict[str, Any],
    rt: Path,
    ad: Any,
    *,
    do_mod: Any,
    take: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Execute a validated IntentPlan step-by-step through `shuush_do.route` (for fake Desk tests or confirmed runs).

    Refuses to run unconfirmed plans that require confirmation, and stops on first step failure.
    """
    if plan.decision == "abstain" or not plan.steps:
        return {"ok": False, "executed": [], "reason": plan.reason}
    if plan.requires_confirmation and not confirmed:
        return {"ok": False, "executed": [], "reason": "confirmation_required"}

    executed: list[dict[str, Any]] = []
    cur_win = dict(win)
    for idx, st in enumerate(plan.steps):
        if idx > 0 and hasattr(ad, "active"):
            fresh = ad.active()
            if isinstance(fresh, dict) and fresh.get("address"):
                cur_win = fresh
        receipt = do_mod.route(st.canonical, cur_win, rt, ad, take=take, private=False, card="")
        executed.append({"step": idx + 1, "verb": st.verb, "canonical": st.canonical, "result": receipt.get("result")})
        if receipt.get("result") == "ask" and confirmed and st.destructive:
            # User explicitly confirmed voice card for the plan; confirm the destructive step's card.
            ask_id = receipt.get("ask_id")
            if ask_id:
                c_res = do_mod.confirm(rt, ad, ask_id=ask_id)
                executed[-1]["confirmed_result"] = c_res.get("result")
                if c_res.get("result") != "did":
                    return {"ok": False, "executed": executed, "reason": f"step_{idx + 1}_failed"}
                continue
        if receipt.get("result") not in ("did", "ask"):
            return {"ok": False, "executed": executed, "reason": f"step_{idx + 1}_{receipt.get('result')}"}
    return {"ok": True, "executed": executed, "reason": "ok"}


def _cli(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: shuush_local_intent.py predict <utterance> [--private] [--json]")
        return 0
    if argv[0] == "predict" and len(argv) >= 2:
        private = "--private" in argv[1:]
        words = [a for a in argv[1:] if a not in ("--private", "--json")]
        utterance = " ".join(words)
        # Default minimal synthetic context for standalone CLI inspection (never reads private user files).
        ctx = DesktopContext(
            apps=("Firefox", "Spotify", "Obsidian", "Discord", "Telegram", "Files", "Calculator", "kitty", "Zen Browser", "Visual Studio Code", "Ghostty", "Cider"),
            windows=(
                {"address": "0xa1", "class": "com.t3tools.t3code", "workspace": "1", "rank": 0},
                {"address": "0xb2", "class": "zen", "workspace": "1", "rank": 1},
                {"address": "0xc3", "class": "kitty", "workspace": "2", "rank": 2},
                {"address": "0xd5", "class": "obsidian", "workspace": "3", "rank": 3},
            ),
            monitors=(
                {"name": "eDP-1", "x": 0, "y": 360, "focused": False, "workspace": 6, "make": "BOE", "model": "0x1509", "area": 100},
                {"name": "DP-3", "x": 1920, "y": 0, "focused": True, "workspace": 1, "make": "Acer Technologies", "model": "XV272U", "area": 200},
            ),
            has_kuwai=True,
            private=private,
        )
        plan = predict(utterance, ctx)
        print(json.dumps(plan.to_dict(), indent=2))
        return 0
    print("unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
