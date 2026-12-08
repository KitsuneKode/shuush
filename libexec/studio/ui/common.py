"""Small widgets every page shares: badges that never rely on colour alone,
text in the four type sizes, background work, app icons."""
from __future__ import annotations

import threading
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

MARKS = {"success": "✓", "warning": "!", "error": "×", "accent": "•", "neutral": "·"}
SIZES = {"caption": "t-caption", "body": "t-body", "heading": "t-heading", "kpi": "t-kpi"}


def label(text: str = "", size: str = "body", *, dim: bool = False, wrap: bool = False,
          xalign: float = 0.0, ellipsize: bool = False, selectable: bool = False, num: bool = False) -> Gtk.Label:
    lbl = Gtk.Label(label=text, xalign=xalign, wrap=wrap, selectable=selectable)
    lbl.add_css_class(SIZES[size])
    if wrap:
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
    if dim:
        lbl.add_css_class("dim-label")
    if num:
        lbl.add_css_class("t-num")
    return lbl


def badge(text: str, variant: str = "neutral") -> Gtk.Label:
    """A status word with a mark in front, so the state reads without colour."""
    lbl = Gtk.Label(label=f"{MARKS.get(variant, '·')} {text}", valign=Gtk.Align.CENTER)
    lbl.add_css_class("t-caption")
    if variant in ("success", "warning", "error", "accent"):
        lbl.add_css_class(variant)
    else:
        lbl.add_css_class("dim-label")
    return lbl


def set_badge(lbl: Gtk.Label, text: str, variant: str) -> None:
    for c in ("success", "warning", "error", "accent", "dim-label"):
        lbl.remove_css_class(c)
    lbl.set_text(f"{MARKS.get(variant, '·')} {text}")
    lbl.add_css_class(variant if variant in ("success", "warning", "error", "accent") else "dim-label")


def clear(box: Gtk.Widget) -> None:
    while (child := box.get_first_child()) is not None:
        box.remove(child)


def button(text: str = "", icon: str = "", *, tooltip: str = "", style: str = "",
           on: Callable | None = None) -> Gtk.Button:
    b = Gtk.Button(valign=Gtk.Align.CENTER)
    if icon:
        b.set_icon_name(icon)
    if text:
        b.set_label(text)
    if tooltip:
        b.set_tooltip_text(tooltip)
    for c in style.split():
        b.add_css_class(c)
    if on is not None:
        b.connect("clicked", lambda *_: on())
    return b


def text_row(title: str = "", subtitle: str = "", **kw) -> Adw.ActionRow:
    """An action row that shows its text as text: dictated words, app names
    and rules may hold & or <, never markup."""
    r = Adw.ActionRow(use_markup=False, **kw)
    r.set_title(title)
    if subtitle:
        r.set_subtitle(subtitle)
    return r


def group(title: str = "", description: str = "") -> Adw.PreferencesGroup:
    return Adw.PreferencesGroup(title=GLib.markup_escape_text(title),
                                description=GLib.markup_escape_text(description))


def run_bg(work: Callable[[], object], done: Callable[[object], None]) -> None:
    """Run `work` off the main loop and hand its result to `done` on it."""
    def go() -> None:
        try:
            res = work()
        except Exception as exc:  # noqa: BLE001 - reported to the page, never raised into GTK
            res = exc
        GLib.idle_add(lambda: (done(res), False)[1])
    threading.Thread(target=go, daemon=True).start()


_ICONS: dict[str, str] = {}


def app_icon(app_class: str) -> str:
    """An icon name for a window class, from its desktop entry when there is one."""
    cls = (app_class or "").strip()
    if not cls:
        return "input-keyboard-symbolic"
    if cls in _ICONS:
        return _ICONS[cls]
    found = "application-x-executable-symbolic"
    low = cls.lower()
    for info in Gio.AppInfo.get_all():
        if not isinstance(info, Gio.DesktopAppInfo):
            continue
        wm = (info.get_startup_wm_class() or "").lower()
        did = (info.get_id() or "").lower().removesuffix(".desktop")
        if low in (wm, did) or did.endswith("." + low):
            icon = info.get_icon()
            if isinstance(icon, Gio.ThemedIcon) and icon.get_names():
                found = icon.get_names()[0]
            break
    _ICONS[cls] = found
    return found


def scrolled(child: Gtk.Widget, clamp: int | None = 920) -> Gtk.ScrolledWindow:
    sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
    if clamp:
        cl = Adw.Clamp(maximum_size=clamp, tightening_threshold=clamp - 120)
        cl.set_child(child)
        sc.set_child(cl)
    else:
        sc.set_child(child)
    return sc


def section(title: str) -> Gtk.Label:
    lbl = Gtk.Label(label=title, xalign=0, accessible_role=Gtk.AccessibleRole.HEADING)
    lbl.add_css_class("t-heading")
    return lbl


class TakeItem(GObject.Object):
    """One history row in a Gio.ListStore."""

    def __init__(self, entry: dict) -> None:
        super().__init__()
        self.entry = entry
        self.day = (entry.get("ts") or "")[:10]
        self.ts = entry.get("ts") or ""


class Page:
    """A view: `widget`, `title`, `refresh()`; optional search, keys and Esc."""

    key = ""
    title = ""
    icon = ""

    def __init__(self, win) -> None:
        self.win = win
        self.widget: Gtk.Widget = Gtk.Box()

    def refresh(self) -> None:
        pass

    def focus_search(self) -> bool:
        return False

    def on_key(self, keyval: int) -> bool:
        return False

    def escape(self) -> bool:
        return False
