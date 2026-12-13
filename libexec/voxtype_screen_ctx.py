#!/usr/bin/env python3
"""Read bounded, redacted screen & draft context from the active window via AT-SPI.

Called by voxtype-postprocess.sh with a hard wall-clock budget so dictation
never stalls. Prints a single JSON object:
  {"password": bool, "private": bool, "known": str, "why": str,
   "draft": str, "screen": str, "source": str}

A take is private unless the field it goes into is known to be an ordinary
text field: a focused editable AT-SPI node with a text-like role, a terminal
whose terminals are not at a no-echo prompt (tmux and zellij panes included),
or an editor that has no accessibility tree at all (PP_TEXT_APPS) and whose
window title does not ask for a secret. Anything else (no tree, no focused
field, an unknown role, a password field) is private: no model, no history.

Only visible/showing text in the target window is collected (skipping inactive
browser tabs), and secrets are redacted before output.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import termios
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voxtype_pp_gate as gate  # noqa: E402

EDITABLE_ROLES = {"entry", "text", "document-web", "document-frame", "document-text", "paragraph"}
# Roles a focused, editable field may have and still be an ordinary place for
# words: Chromium's contenteditable is a "section", VTE's widget a "terminal".
TEXT_FIELD_ROLES = EDITABLE_ROLES | {"section", "terminal", "editbar", "heading", "article", "block-quote",
                                     "form", "rich-text", "combo-box", "spin-button", "list-item", "table-cell"}
SKIP_SUBTREE_ROLES = {"page-tab-list", "menu-bar", "menu", "scroll-bar", "tool-bar"}
TERMINAL_CLASS = re.compile(r"(?i)^(kitty|ghostty|com\.mitchellh\.ghostty|alacritty|foot|footclient|wezterm"
                            r"|org\.wezfurlong\.wezterm|konsole|org\.kde\.konsole|xterm|.*terminal.*|tilix|terminator"
                            r"|ptyxis|org\.gnome\.ptyxis|urxvt|st|st-256color)$")
# Editors and agent apps whose windows have no accessibility tree to ask
# (Electron without forced accessibility, GPU-drawn editors): their fields
# count as ordinary text. PP_TEXT_APPS in postprocess.env replaces the list;
# an empty value means none, so such windows stay private.
DEFAULT_TEXT_APPS = (r"cursor|code|code-oss|codium|vscodium|zed|dev\.zed\..*|jetbrains-.*|obsidian"
                     r"|com\.t3tools\.t3code|t3code|devin-desktop.*|neovide")
CONF = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype"


def atspi_ready() -> bool:
    """Whether libatspi has an accessibility bus to talk to, asked without libatspi.

    With no bus, libatspi does not return an error: _atspi_bus() calls g_error() and the
    interpreter aborts (SIGABRT, a core dump and a "python crashed" alert on the desktop).
    So the bus is looked for first, through Gio, which fails with an exception instead:
    AT_SPI_BUS_ADDRESS when it is set, else the session bus's org.a11y.Bus.GetAddress, and
    a connection to the address it gives. SHUUSH_NO_ATSPI=1 says there is none."""
    if os.environ.get("SHUUSH_NO_ATSPI") == "1":
        return False
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        addr = os.environ.get("AT_SPI_BUS_ADDRESS", "").strip()
        if not addr:
            # No session bus to ask: Gio would try to autolaunch one.
            sess = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip()
            if not sess:
                return False
            conn = Gio.DBusConnection.new_for_address_sync(
                sess, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            try:
                res = conn.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
                                     GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 300, None)
                addr = res.unpack()[0]
            finally:
                conn.close_sync(None)
        if not addr:
            return False
        a11y = Gio.DBusConnection.new_for_address_sync(
            addr, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        a11y.close_sync(None)
        return True
    except Exception:
        return False


def _safe_text(node, atspi_text, max_chars: int = 800) -> str:
    try:
        tif = node.get_text_iface()
        if tif is None:
            return ""
        n = atspi_text.get_character_count(tif)
        if n <= 0:
            return ""
        caret = -1
        try:
            caret = atspi_text.get_caret_offset(tif)
        except Exception:
            caret = -1
        if 0 <= caret <= n:
            start = max(0, caret - max_chars)
            end = min(n, caret + 120)
        else:
            start = max(0, n - max_chars)
            end = n
        return atspi_text.get_text(tif, start, end) or ""
    except Exception:
        return ""


def _caret_split(node, atspi_text, before: int, after: int) -> tuple[str, str] | None:
    """(text before the caret, text after it), or None when the caret is unknown."""
    try:
        tif = node.get_text_iface()
        if tif is None:
            return None
        n = atspi_text.get_character_count(tif)
        caret = atspi_text.get_caret_offset(tif)
        if n < 0 or not 0 <= caret <= n:
            return None
        return (atspi_text.get_text(tif, max(0, caret - before), caret) or "",
                atspi_text.get_text(tif, caret, min(n, caret + after)) or "")
    except Exception:
        return None


def _role(node, Atspi) -> str:
    """The role as these sets spell it. AT-SPI names roles with spaces
    ("password text", "document web"); the hyphenated sets never matched,
    so password fields went unnoticed (2026-11-24)."""
    try:
        if node.get_role() == Atspi.Role.PASSWORD_TEXT:
            return "password-text"
    except Exception:
        pass
    return (node.get_role_name() or "").replace(" ", "-")


def _has_state(node, st) -> bool:
    try:
        ss = node.get_state_set()
        return bool(ss and ss.contains(st))
    except Exception:
        return False


def _roots(Atspi, pid: int, cls: str, title: str, deadline: float) -> list:
    """Top-level frames of the target app, best match first ([] when not found)."""
    try:
        desktop = Atspi.get_desktop(0)
        count = desktop.get_child_count()
    except Exception:
        return []
    cls_l = (cls or "").lower()
    title_l = (title or "").lower()
    target_app = None
    fallback_app = None

    for i in range(count):
        if time.monotonic() >= deadline:
            break
        try:
            app = desktop.get_child_at_index(i)
            if not app:
                continue
            if pid > 0 and app.get_process_id() == pid:
                target_app = app
                break
            aname = (app.get_name() or "").lower()
            if cls_l and aname and (aname in cls_l or cls_l in aname):
                fallback_app = fallback_app or app
        except Exception:
            continue

    app = target_app or fallback_app
    if not app:
        return []

    # Prefer the specific top-level frame matching the window title or active state.
    roots = []
    try:
        wcount = min(app.get_child_count(), 20)
        matched = []
        active_wins = []
        for i in range(wcount):
            w = app.get_child_at_index(i)
            if not w:
                continue
            wname = (w.get_name() or "").lower()
            if title_l and wname and (wname == title_l or title_l in wname or wname in title_l):
                matched.append(w)
            elif _has_state(w, Atspi.StateType.ACTIVE):
                active_wins.append(w)
        roots = matched or active_wins or [app]
    except Exception:
        roots = [app]
    return roots


def text_apps() -> re.Pattern | None:
    """PP_TEXT_APPS (environment, else postprocess.env), else the default list; None for none."""
    val = os.environ.get("PP_TEXT_APPS")
    if val is None:
        try:
            for line in (CONF / "postprocess.env").read_text(errors="replace").splitlines():
                m = re.match(r'\s*PP_TEXT_APPS=(.*)$', line)
                if m:
                    val = m.group(1).strip().strip('"\'')
        except OSError:
            pass
    if val is None:
        val = DEFAULT_TEXT_APPS
    if not val.strip():
        return None
    try:
        return re.compile(rf"(?i)^(?:{val})$")
    except re.error:
        return None


def _procs(proc: str) -> dict[int, tuple[int, str, int]]:
    """pid -> (parent pid, command name, controlling tty number) for every process."""
    out: dict[int, tuple[int, str, int]] = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"{proc}/{name}/stat", "rb") as f:
                stat = f.read().decode("utf-8", "replace")
            comm = stat[stat.index("(") + 1:stat.rindex(")")]
            fields = stat[stat.rindex(")") + 2:].split()
            out[int(name)] = (int(fields[1]), comm, int(fields[4]))
        except (OSError, ValueError, IndexError):
            continue
    return out


def _children(pid: int, proc: str) -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for child, (ppid, _comm, _tty) in _procs(proc).items():
        kids.setdefault(ppid, []).append(child)
    return kids


# A terminal multiplexer's panes are not under the terminal's process: they
# belong to the multiplexer's server, and its client holds the terminal in raw
# mode, so `sudo` in a tmux or zellij pane never showed as a no-echo prompt.
MUX_CLIENTS = frozenset({"tmux: client", "tmux", "zellij"})


def _mux_server(pid: int, comm: str, proc: str) -> bool:
    if comm == "tmux: server":
        return True
    if comm != "zellij":
        return False
    try:
        with open(f"{proc}/{pid}/cmdline", "rb") as f:
            return b"--server" in f.read().split(b"\0")
    except OSError:
        return False


def _tty_number(tty: str) -> int:
    try:
        return os.stat(tty).st_rdev
    except OSError:
        return -1


def _ptys_under(roots: list[int], kids: dict[int, list[int]], proc: str, depth: int) -> set[str]:
    ttys: set[str] = set()
    level = list(roots)
    for _ in range(depth):
        nxt = [k for p in level for k in kids.get(p, [])]
        for k in nxt:
            try:
                link = os.readlink(f"{proc}/{k}/fd/0")
            except OSError:
                continue
            if link.startswith("/dev/pts/") or link.startswith("/dev/tty"):
                ttys.add(link)
        level = nxt
    return ttys


def tty_state(pid: int, proc: str = "/proc", depth: int = 3,
              captured_tty: str | None = None) -> tuple[str, str]:
    """("password" | "text" | "unknown", why) for the terminals a terminal emulator runs.

    A program asking for a password turns echo off and keeps line editing on
    (sudo, ssh, passwd, `read -s`); a shell at its prompt or a full-screen
    program turns both off, an ordinary program leaves both on. Every pty of
    the window's process is looked at, so a prompt in another tab of the same
    process also counts: wrongly private costs one cleanup, wrongly public a
    password. A tmux or zellij client among them adds every pane of every
    multiplexer server, and a server that cannot be read leaves it unknown."""
    if pid <= 0:
        return "unknown", "no-pid"
    procs = _procs(proc)
    kids: dict[int, list[int]] = {}
    for child, (ppid, _comm, _tty) in procs.items():
        kids.setdefault(ppid, []).append(child)
    if captured_tty is not None:
        ttys = {captured_tty} if re.fullmatch(r"/dev/pts/[0-9]+", captured_tty) else set()
        number = _tty_number(captured_tty) if ttys else -1
        on_tty = [k for k, (_p, _c, t) in procs.items() if number > 0 and t == number]
    else:
        ttys = _ptys_under([pid], kids, proc, depth)
        on_tty = []
        level = [pid]
        for _ in range(depth):
            level = [k for p in level for k in kids.get(p, [])]
            on_tty += level
    if not ttys:
        return "unknown", "no-tty"
    if any(procs.get(k, (0, "", 0))[1] in MUX_CLIENTS for k in on_tty):
        servers = [k for k, (_p, comm, _t) in procs.items() if _mux_server(k, comm, proc)]
        panes = _ptys_under(servers, kids, proc, depth)
        if not panes:
            return "unknown", "multiplexer panes unreadable"
        ttys |= panes
    for tty in sorted(ttys)[:64]:
        try:
            fd = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return "unknown", "tty-unreadable"
        try:
            lflag = termios.tcgetattr(fd)[3]
        except termios.error:
            return "unknown", "tty-unreadable"
        finally:
            os.close(fd)
        if not lflag & termios.ECHO and lflag & termios.ICANON:
            return "password", "no-echo prompt"
    return "text", "tty"


def _attrs(node) -> dict:
    try:
        a = node.get_attributes()
        return {str(k).lower(): str(v).lower() for k, v in (a or {}).items()}
    except Exception:
        return {}


def _is_password(node, role: str) -> bool:
    """A password field by its role, or an entry whose input type says so
    (Chromium and Gecko keep role "entry" for some of them)."""
    if role == "password-text":
        return True
    a = _attrs(node)
    return a.get("text-input-type") == "password" or a.get("input-type") == "password"


def _focus_kind(node, role: str, ss, Atspi) -> str:
    """"password", "text", or "role:<role>" for a focused node."""
    if _is_password(node, role):
        return "password"
    editable = bool(ss) and ss.contains(Atspi.StateType.EDITABLE)
    if role in TEXT_FIELD_ROLES and (editable or role == "terminal"):
        return "text"
    return f"role:{role or 'none'}"


def _extents(node, Atspi) -> list[int] | None:
    """[x, y, w, h] of a node in its window's own pixels, or None."""
    try:
        e = node.get_extents(Atspi.CoordType.WINDOW)
        v = [int(getattr(e, k)) for k in ("x", "y", "width", "height")]
    except Exception:
        return None
    return v if v[2] > 0 and v[3] > 0 else None


def field_box(node, roots, Atspi) -> dict | None:
    """Where the focused field is, for the pill to sit just above it: its box in
    the window's pixels, and the window frame's size (a toolkit that draws its
    own shadow reports a frame larger than the window the compositor places;
    the host takes the margin off). No text, only numbers."""
    b = _extents(node, Atspi)
    if not b:
        return None
    out = {"x": b[0], "y": b[1], "w": b[2], "h": b[3]}
    for r in roots:
        f = _extents(r, Atspi)
        if f:
            out["frame"] = {"w": f[2], "h": f[3]}
            break
    return out


def write_field_box(path: str, address: str, box: dict) -> None:
    """$XDG_RUNTIME_DIR/voxtype/field_box.json, atomically: kuwai reads it the
    moment it changes and seats the pill above the field."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"address": address, **box}, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _focused_by_collection(roots, Atspi, deadline: float) -> list:
    """The focused nodes under roots, asked of the app in one call where it can
    answer (Gecko, Chromium); None when no root has the interface."""
    found, asked = [], False
    for root in roots:
        if time.monotonic() >= deadline:
            break
        try:
            coll = root.get_collection_iface()
            if coll is None:
                continue
            states = Atspi.StateSet.new([Atspi.StateType.FOCUSED])
            any_ = Atspi.CollectionMatchType.ALL
            rule = Atspi.MatchRule.new(states, any_, {}, Atspi.CollectionMatchType.ALL, [], Atspi.CollectionMatchType.ALL,
                                       [], Atspi.CollectionMatchType.ALL, False)
            found.extend(coll.get_matches(rule, Atspi.CollectionSortOrder.CANONICAL, 8, True) or [])
            asked = True
        except Exception:
            continue
    return found if asked else None


def _load_atspi():
    if not atspi_ready():
        return None
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except Exception:
        return None


# Words in a window title that say it asks for a secret. An editor with no
# accessibility tree (PP_TEXT_APPS, often Electron under XWayland, where the
# input method never sees a password purpose) has only its title to tell.
SECRET_TITLE = re.compile(
    r"(?i)(?<![a-z])(passwords?|passphrase|passcode|pin|sign[ -]?in|log[ -]?in|authenticat\w*|unlock\w*|sudo"
    r"|2fa|mfa|two[- ]factor|verification code|one[- ]time|otp|api[ -]?keys?|access token|tokens?|secrets?"
    r"|credentials?|keychain|keyring|vault)(?![a-z])")


def _decide(focus: str, app_found: bool, cls: str, tty: tuple[str, str] | None,
            atspi_up: bool, title: str = "") -> tuple[bool, str, str, bool]:
    """(private, known, why, password) from what was seen."""
    if focus == "password":
        return True, "", "password field", True
    if tty and tty[0] == "password":
        return True, "", "terminal " + tty[1], True
    if focus == "text":
        return False, "atspi", "", False
    if tty:
        if tty[0] == "text":
            return False, "terminal", "", False
        return True, "", "unknown: " + tty[1], False
    if not focus or focus == "none":
        apps = text_apps()
        if apps is not None and apps.match(cls or ""):
            if SECRET_TITLE.search(title or ""):
                return True, "", "unknown: window title asks for a secret", False
            return False, "app", "", False
        if not atspi_up:
            return True, "", "unknown: no accessibility bus", False
        return True, "", "unknown: " + ("no focused field" if app_found else "app not in the accessibility tree"), False
    return True, "", "unknown: " + focus, False


DOCUMENT_ROLES = {"document-web", "document-frame", "document-text"}
CONVERSATION_TEXT = {"article", "paragraph", "heading", "text", "static", "label", "list-item", "block-quote"}
CONVERSATION_GROUPS = {"article", "log", "feed", "list", "list-item", "paragraph", "block-quote"}
CONTEXT_EXCLUDED = SKIP_SUBTREE_ROLES | {
    "navigation", "menu-item", "push-button", "link", "banner", "status-bar",
    "notification", "entry", "password-text",
}


def _context_excluded(node, role: str) -> bool:
    if role in CONTEXT_EXCLUDED:
        return True
    if role != "landmark":
        return False
    attrs = _attrs(node)
    roles = set(str(attrs.get("xml-roles", "")).split())
    return bool(roles & {"navigation", "banner", "search", "complementary", "contentinfo"})


def _context_visible(node, Atspi) -> bool:
    states = node.get_state_set()
    return bool(states and states.contains(Atspi.StateType.SHOWING)
                and not states.contains(Atspi.StateType.DEFUNCT)
                and not states.contains(Atspi.StateType.EDITABLE))


def _conversation_lines(node, Atspi, deadline: float, remaining: list[int]) -> list[str]:
    """Read the nearby branch from newest child to oldest, without chrome."""
    stack = [node]
    lines = []
    while stack and remaining[0] and time.monotonic() < deadline and len(lines) < 8:
        child = stack.pop()
        remaining[0] -= 1
        try:
            role = _role(child, Atspi)
            if _context_excluded(child, role) or role in DOCUMENT_ROLES or not _context_visible(child, Atspi):
                continue
            count = child.get_child_count()
            if count and role not in ("paragraph", "text"):
                for ix in range(max(0, count - 16), count):
                    branch = child.get_child_at_index(ix)
                    if branch is not None:
                        stack.append(branch)
            elif role in CONVERSATION_TEXT:
                text = _safe_text(child, Atspi.Text, 240) or child.get_name() or ""
                text = " ".join(text.split())
                if len(text) >= 3:
                    lines.append(text[:240])
        except Exception:
            continue
    return lines


def nearby_conversation(focused, Atspi, deadline: float) -> str:
    """Find visible siblings of the editor and its ancestors inside one document."""
    branches = []
    node = focused
    for level in range(12):
        if time.monotonic() >= deadline:
            return ""
        try:
            parent = node.get_parent()
            if parent is None:
                return ""
            role = _role(parent, Atspi)
            index = node.get_index_in_parent()
            if index >= 0:
                branches.append((level, parent, index))
            if role in DOCUMENT_ROLES:
                break
            if role in {"application", "frame", "window"} or _context_excluded(parent, role):
                return ""
            node = parent
        except Exception:
            return ""
    else:
        return ""

    candidates = []
    for level, parent, index in branches:
        try:
            count = parent.get_child_count()
            for i in range(max(0, index - 4), min(count, index + 3)):
                if i == index or time.monotonic() >= deadline:
                    continue
                sibling = parent.get_child_at_index(i)
                role = _role(sibling, Atspi)
                if not _context_excluded(sibling, role) and role not in DOCUMENT_ROLES:
                    # Conversation containers outrank generic neighboring
                    # panels. Prior messages win ties over text below the field.
                    rank = (role not in CONVERSATION_GROUPS, i > index, level + abs(i - index))
                    candidates.append((rank, sibling))
        except Exception:
            continue

    remaining = [96]
    lines = {}
    for _, candidate in sorted(candidates, key=lambda item: item[0]):
        for line in _conversation_lines(candidate, Atspi, deadline, remaining):
            lines.setdefault(line, None)
        if len(lines) >= 8 or not remaining[0]:
            break
    return gate.screen_block("\n".join(reversed(list(lines)[:8])), lines=8, limit=1200)


def field_stamp(node, api, pid: int) -> dict | None:
    """An object identity and insertion point, never the field's contents."""
    try:
        if pid <= 0 or node.get_process_id() != pid or not node.app.bus_name or not node.path:
            return None
        states = node.get_state_set()
        if (not states.contains(api.StateType.FOCUSED) or not states.contains(api.StateType.EDITABLE)
                or states.contains(api.StateType.DEFUNCT) or _is_password(node, _role(node, api))):
            return None
        stamp = {"bus": node.app.bus_name, "path": node.path}
    except Exception:
        return None
    try:
        text = node.get_text_iface()
        count = api.Text.get_character_count(text)
        caret = api.Text.get_caret_offset(text)
        if 0 <= caret <= count and api.Text.get_n_selections(text) == 0:
            stamp.update(caret=caret, count=count)
    except Exception:
        pass
    return stamp


def collect(pid: int, cls: str, title: str, budget_s: float = 0.25, max_nodes: int = 500,
            sensitivity_only: bool = False, atspi=None, proc: str = "/proc",
            box_out: tuple[str, str] | None = None,
            captured_tty: str | None = None, field_out: list | None = None) -> dict | None:
    """What the field the take goes into is, and (unless sensitivity_only) the
    text around it. None when there is no accessibility bus and nothing else
    tells the field's kind; callers treat that as private. box_out (path,
    window address): the focused text field's box is written there the moment
    the field is found (write_field_box), before the rest of the walk."""
    terminal = captured_tty is not None or TERMINAL_CLASS.match(cls or "")
    tty = tty_state(pid, proc, captured_tty=captured_tty) if terminal else None
    if captured_tty is not None and tty[0] != "text":
        private, known, why, password = _decide("", False, cls, tty, False, title)
        return {"password": password, "private": private, "known": known, "why": why,
                "draft": "", "screen": "", "source": "none"}
    Atspi = atspi if atspi is not None else _load_atspi()
    focus = ""
    if Atspi is None:
        private, known, why, password = _decide("", False, cls, tty, False, title)
        if private and not password:
            return None
        return {"password": password, "private": private, "known": known, "why": why,
                "draft": "", "screen": "", "source": "none"}

    deadline = time.monotonic() + budget_s
    roots = _roots(Atspi, pid, cls, title, deadline)
    if not roots:
        private, known, why, password = _decide("", False, cls, tty, True, title)
        return {"password": password, "private": private, "known": known, "why": why,
                "draft": "", "screen": "", "source": "none"}

    boxed = False
    focused = None

    def note(node, role, ss):
        nonlocal focus, boxed, focused
        kind = _focus_kind(node, role, ss, Atspi)
        if kind == "password" or focus in ("", "none") or (kind == "text" and focus.startswith("role:")):
            focus = kind
            focused = node if kind == "text" else None
        if box_out and not boxed and kind == "text":
            b = field_box(node, roots, Atspi)
            if b:
                write_field_box(box_out[0], box_out[1], b)
                boxed = True

    # The focus first, in one call where the app can answer it: a large page
    # can use up the walk's budget before the walk reaches the field.
    for node in _focused_by_collection(roots, Atspi, deadline) or []:
        try:
            note(node, _role(node, Atspi), node.get_state_set())
        except Exception:
            continue
        if focus == "password":
            break

    visited = 0
    stack = list(reversed(roots)) if focus not in ("password", "text") else []
    while stack and visited < max_nodes and time.monotonic() < deadline:
        node = stack.pop()
        visited += 1
        try:
            role = _role(node, Atspi)
            if role in SKIP_SUBTREE_ROLES:
                continue
            states = node.get_state_set()
            if states and states.contains(Atspi.StateType.DEFUNCT):
                continue
            if states and states.contains(Atspi.StateType.FOCUSED):
                note(node, role, states)
                if focus in ("password", "text"):
                    break
            for i in range(min(node.get_child_count(), 60) - 1, -1, -1):
                child = node.get_child_at_index(i)
                if child is not None:
                    stack.append(child)
        except Exception:
            continue

    private, known, why, password = _decide(focus, True, cls, tty, True, title)
    if private:
        return {"password": password, "private": True, "known": "", "why": why,
                "draft": "", "screen": "", "source": "atspi" if password else "none"}

    field = field_stamp(focused, Atspi, pid) if focused is not None and not terminal else None
    if field and field_out is not None:
        field_out.append(focused)
    draft = screen = before_caret = ""
    if focused is not None and not sensitivity_only:
        raw_draft = _safe_text(focused, Atspi.Text, 450)
        if raw_draft.strip():
            draft = gate.screen_block(raw_draft, lines=6, limit=400)
        split = _caret_split(focused, Atspi.Text, 80, 0)
        if split is not None:
            before_caret = split[0]
        screen = nearby_conversation(focused, Atspi, deadline)
    return {
        "password": False,
        "private": False,
        "known": known,
        "why": "",
        "field": field,
        "draft": draft,
        "screen": screen,
        "source": "atspi" if (draft or screen) else "none",
        # Raw, never sent to a model: emit() only reads its last character(s).
        "before_caret": before_caret,
    }


def focused_field(pid: int, cls: str, title: str, budget_s: float = 0.4,
                  max_nodes: int = 800, max_chars: int = 4000) -> dict | None:
    """Text of the focused editable field in the target window.

    {"password": True} for a password field, {"text": ...} otherwise, None when
    no focused editable field was found within the budget.
    """
    if not atspi_ready():
        return None
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception:
        return None
    deadline = time.monotonic() + budget_s
    stack = list(reversed(_roots(Atspi, pid, cls, title, deadline)))
    visited = 0
    while stack and visited < max_nodes and time.monotonic() < deadline:
        node = stack.pop()
        visited += 1
        try:
            role = _role(node, Atspi)
            if role in SKIP_SUBTREE_ROLES:
                continue
            ss = node.get_state_set()
            if ss and ss.contains(Atspi.StateType.DEFUNCT):
                continue
            if ss and ss.contains(Atspi.StateType.FOCUSED):
                if _is_password(node, role):
                    return {"password": True}
                if ss.contains(Atspi.StateType.EDITABLE) or role in EDITABLE_ROLES:
                    split = _caret_split(node, Atspi.Text, max_chars // 2, max_chars // 2)
                    if split is None:
                        text = _safe_text(node, Atspi.Text, max_chars)
                    else:
                        text = split[0] + split[1]
                    return {"password": False, "text": text}
            if ss and not ss.contains(Atspi.StateType.SHOWING) and role not in (
                    "application", "frame", "window", "panel", "filler", "scroll-pane",
                    "document-web", "document-frame"):
                continue
            for c in range(min(node.get_child_count(), 60) - 1, -1, -1):
                ch = node.get_child_at_index(c)
                if ch:
                    stack.append(ch)
        except Exception:
            continue
    return None


def check_destination(folder: Path, expected: str | None = None, atspi=None) -> bool:
    """Recheck a captured pane/field. Scratch only via that object's own range edit."""
    try:
        win = json.loads((folder / "target_window").read_text())
        pid = int(win["pid"])
        if pid <= 0:
            return False
        if (folder / "kitty_pane").exists():
            if expected is not None:
                return False
            sock = folder.parents[2] / f"mykitty-{pid}"
            p = subprocess.run(["kitten", "@", "--to", f"unix:{sock}", "ls", "--match", "state:focused"],
                               capture_output=True, check=True, timeout=0.25)
            panes = [str(w["id"]) for o in json.loads(p.stdout) for t in o["tabs"] for w in t["windows"]]
            return panes == [(folder / "kitty_pane").read_text().strip()]
        stamp = json.loads((folder / "target_field").read_text())
        api = atspi or _load_atspi()
        if not api:
            return False
        nodes = []
        doc = collect(pid, win["class"], win.get("title", ""), sensitivity_only=True, atspi=api, field_out=nodes)
        if not nodes or not doc or doc["private"]:
            return False
        current = doc["field"]
        if any(current[k] != stamp[k] for k in ("bus", "path")):
            return False
        if expected is None:
            return True
        node = nodes[0]
        start = stamp["caret"]
        end = start + len(expected)
        text, edit = node.get_text_iface(), node.get_editable_text_iface()
        rt = folder.parent.parent
        keys = rt.parent / "kuwai/keys"
        if (not edit or not expected.strip() or current["caret"] != end
                or current["count"] != stamp["count"] + len(expected)
                or api.Text.get_text(text, start, end) != expected
                or field_stamp(node, api, pid) != current or (folder / "pp_private").exists()
                or (rt / "sensitive_field").exists() or (keys.exists() and keys.read_text().strip() == "panel")
                or (rt / "current_capture").read_text().strip() != folder.name):
            return False
        return bool(api.EditableText.delete_text(edit, start, end) and field_stamp(node, api, pid) == stamp)
    except Exception:
        return False


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] in ("--check-field", "--scratch"):
        expected = sys.stdin.read() if argv[1] == "--scratch" else None
        return 0 if check_destination(Path(argv[2]), expected) else 1
    pid = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0
    cls = argv[2] if len(argv) > 2 else ""
    title = argv[3] if len(argv) > 3 else ""
    budget = float(os.environ.get("PP_SCREEN_BUDGET_S", "0.25"))
    rest = argv[4:]
    box_out = None
    if "--field-box" in rest and "--address" in rest:
        i, j = rest.index("--field-box"), rest.index("--address")
        if i + 1 < len(rest) and j + 1 < len(rest) and rest[i + 1] and rest[j + 1]:
            box_out = (rest[i + 1], rest[j + 1])
    tty = rest[rest.index("--tty") + 1] if "--tty" in rest and rest[-1] != "--tty" else None
    res = collect(pid, cls, title, budget_s=budget, sensitivity_only="--sensitivity-only" in rest,
                  box_out=box_out, captured_tty=tty)
    if res is None:
        return 3          # no accessibility bus: no answer, which the privacy guard reads as "unknown"
    sys.stdout.write(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
