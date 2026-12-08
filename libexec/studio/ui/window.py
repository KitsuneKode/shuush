"""The Studio window: a sidebar of seven views beside the shown one,
collapsing below 900 px, with toasts that can undo and a Try sheet on Ctrl+T."""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import voxtype_learn as learn  # noqa: E402

from .. import APP_NAME, paths, takes  # noqa: E402
from .common import label  # noqa: E402

LEGACY_TABS = {
    "history": "takes", "dictations": "takes", "insights": "health", "corrections": "teach",
    "learning": "teach", "vocab": "teach", "vocabulary": "teach", "snippets": "rules",
    "providers": "health", "settings": "settings",
}


ALT_KEYS = (Gdk.KEY_1, Gdk.KEY_2, Gdk.KEY_3, Gdk.KEY_4, Gdk.KEY_5, Gdk.KEY_6, Gdk.KEY_7)


def page_classes() -> tuple:
    """The views in sidebar order; Alt+N opens the Nth."""
    from .health_page import HealthPage
    from .meetings_page import MeetingsPage
    from .rules_page import RulesPage
    from .settings_page import SettingsPage
    from .takes_page import TakesPage
    from .teach_page import TeachPage
    from .today_page import TodayPage
    return (TodayPage, TakesPage, TeachPage, RulesPage, MeetingsPage, HealthPage, SettingsPage)


class StudioWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, initial: str = "today") -> None:
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1180, 760)
        self.set_size_request(360, 480)
        self.history: list[dict] = []
        self._stale: set[str] = set()
        self._monitors: list[Gio.FileMonitor] = []
        self._timers: dict[str, int] = {}

        self.pages = [cls(self) for cls in page_classes()]
        self.by_key = {p.key: p for p in self.pages}

        self.toasts = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView(min_sidebar_width=200, max_sidebar_width=240)
        self.toasts.set_child(self.split)
        self.set_content(self.toasts)

        self.sidebar_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sidebar_list.add_css_class("navigation-sidebar")
        for i, p in enumerate(self.pages):
            row = Gtk.ListBoxRow()
            row.page_key = p.key  # type: ignore[attr-defined]
            box = Gtk.Box(spacing=12, margin_start=6, margin_end=6, margin_top=6, margin_bottom=6)
            box.append(Gtk.Image(icon_name=p.icon))
            box.append(label(p.title, "body", ellipsize=True))
            hint = label(f"Alt+{i + 1}", "caption", dim=True, xalign=1.0)
            hint.set_hexpand(True)
            box.append(hint)
            row.set_child(box)
            row.set_tooltip_text(f"{p.title} (Alt+{i + 1})")
            self.sidebar_list.append(row)
        self.sidebar_list.connect("row-activated", self._on_row)
        side_view = Adw.ToolbarView()
        side_head = Adw.HeaderBar()
        side_head.set_title_widget(Adw.WindowTitle(title=APP_NAME))
        side_view.add_top_bar(side_head)
        side_view.set_content(Gtk.ScrolledWindow(child=self.sidebar_list, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.split.set_sidebar(Adw.NavigationPage(title=APP_NAME, child=side_view))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        for p in self.pages:
            self.stack.add_named(p.widget, p.key)
        self.content_title = Adw.WindowTitle(title="")
        head = Adw.HeaderBar()
        head.set_title_widget(self.content_title)
        try_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Try the pipeline (Ctrl+T)")
        try_btn.set_action_name("win.try")
        head.pack_end(try_btn)
        reload_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Reload (Ctrl+R)")
        reload_btn.set_action_name("win.reload")
        head.pack_end(reload_btn)
        content_view = Adw.ToolbarView()
        content_view.add_top_bar(head)
        content_view.set_content(self.stack)
        self.content_page = Adw.NavigationPage(title="", child=content_view)
        self.split.set_content(self.content_page)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 900sp"))
        bp.add_setter(self.split, "collapsed", True)
        for p in self.pages:
            for target, prop, value in getattr(p, "narrow_setters", []):
                bp.add_setter(target, prop, value)
        self.add_breakpoint(bp)

        self._actions()
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self.reload()
        self.goto(LEGACY_TABS.get(initial, initial) if initial else "today")
        self._watch()

    # ── navigation ──────────────────────────────────────────────────────
    def current(self):
        return self.by_key.get(self.stack.get_visible_child_name() or "today", self.pages[0])

    def goto(self, key: str) -> None:
        key = LEGACY_TABS.get(key, key)
        page = self.by_key.get(key) or self.pages[0]
        self.stack.set_visible_child_name(page.key)
        self.content_title.set_title(page.title)
        self.content_page.set_title(page.title)
        idx = self.pages.index(page)
        row = self.sidebar_list.get_row_at_index(idx)
        if row is not None and self.sidebar_list.get_selected_row() is not row:
            self.sidebar_list.select_row(row)
        self.split.set_show_content(True)
        if page.key in self._stale:
            self._stale.discard(page.key)
            page.refresh()

    def _on_row(self, _lb, row) -> None:
        self.goto(row.page_key)

    def _actions(self) -> None:
        app = self.get_application()
        for name, cb, accels in (
            ("try", lambda *_: self.open_try(), ["<Control>t"]),
            ("reload", lambda *_: (self.reload(), self.toast("Reloaded")), ["<Control>r"]),
            ("search", lambda *_: self.current().focus_search(), ["<Control>f"]),
            ("close", lambda *_: self.close(), ["<Control>w"]),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            if app is not None:
                app.set_accels_for_action(f"win.{name}", accels)

    def _typing(self) -> bool:
        f = self.get_focus()
        while f is not None:
            if isinstance(f, (Gtk.Text, Gtk.TextView, Gtk.Entry, Gtk.SearchEntry, Adw.EntryRow)):
                return True
            f = f.get_parent()
        return False

    def _on_key(self, _ctrl, keyval, _code, state) -> bool:
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if mods == Gdk.ModifierType.ALT_MASK:
            if keyval in ALT_KEYS:
                self.goto(self.pages[ALT_KEYS.index(keyval)].key)
                return True
        if keyval == Gdk.KEY_Escape and not mods:
            # Esc closes the open inspector or sheet; never the window.
            return self.current().escape()
        if not mods and not self._typing():
            return self.current().on_key(keyval)
        return False

    # ── data ────────────────────────────────────────────────────────────
    def reload(self, live: bool = False) -> None:
        self.history = takes.load_history()
        shown = self.current().key if self.stack.get_visible_child_name() else "today"
        self._stale = {p.key for p in self.pages if p.key != shown}
        self.by_key[shown].refresh()

    def mark_stale(self, *keys: str) -> None:
        shown = self.current().key
        for k in keys:
            if k == shown:
                self.by_key[k].refresh()
            else:
                self._stale.add(k)

    def _debounce(self, name: str, ms: int, fn: Callable[[], None]) -> None:
        if name in self._timers:
            GLib.source_remove(self._timers.pop(name))

        def fire() -> bool:
            self._timers.pop(name, None)
            fn()
            return False
        self._timers[name] = GLib.timeout_add(ms, fire)

    def _watch(self) -> None:
        def watch(path, name, ms, fn) -> None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                m = Gio.File.new_for_path(str(path)).monitor_file(Gio.FileMonitorFlags.NONE, None)
                m.connect("changed", lambda *_: self._debounce(name, ms, fn))
                self._monitors.append(m)
            except (OSError, GLib.Error):
                pass

        def new_take() -> None:
            first = self.history[0].get("ts") if self.history else None
            self.history = takes.load_history()
            for k in ("today", "takes", "teach", "health"):
                self.mark_stale(k)
            if self.history and self.history[0].get("ts") != first:
                self.toast("New take recorded")

        watch(paths.history(), "history", 200, new_take)
        watch(paths.rt() / "outcome.json", "history", 200, new_take)
        watch(learn.CANDIDATES, "cands", 250, lambda: self.mark_stale("today", "teach"))
        watch(paths.styles_toml(), "styles", 250, lambda: self.mark_stale("rules"))
        watch(paths.do_misses(), "misses", 250, lambda: self.mark_stale("teach"))

    # ── feedback ────────────────────────────────────────────────────────
    def toast(self, msg: str, undo: Callable[[], object] | None = None, timeout: int = 5) -> None:
        t = Adw.Toast.new("")
        t.set_use_markup(False)
        t.set_title(msg)
        t.set_timeout(timeout)
        if undo is not None:
            t.set_button_label("Undo")

            def do_undo(*_a) -> None:
                undo()
                self.reload()
                self.toast("Undone")
            t.connect("button-clicked", do_undo)
        self.toasts.add_toast(t)

    def open_try(self, text: str = "", app_class: str = "") -> None:
        from .try_sheet import TryDialog
        TryDialog(self, text=text, app_class=app_class).present(self)

    def open_take(self, entry: dict, edit: bool = False) -> None:
        self.goto("takes")
        self.by_key["takes"].show_entry(entry, edit=edit)

    # ── learning, shared by Today and Teach ─────────────────────────────
    def accept_item(self, item: dict, scope: str | None = None, source: str = "") -> bool:
        if item["kind"] == "fix":
            h, m = item["heard"], item["meant"]
            sc = item.get("scope", "") if scope is None else scope
            edits, before = {}, learn.load_candidates()
            hint = learn.is_hint_only(h, m)
            why = learn.accept_pair(h, m, edits, scope=sc)
            if why:
                self.toast(f"Not learned: {why}")
                return False

            def undo() -> None:
                learn.undo_corrections(edits)
                learn.save_candidates(before)
                if edits.get(learn.norm(h), (None,))[0] is None and learn.norm(h) not in learn.load():
                    learn.remove_replacement(h)
            where = f" ({learn.scope_label(sc)})" if sc else ""
            self.toast(f"Learned as a hint: {h} → {m}{where}" if hint else f"Learned: {h} → {m}{where}", undo)
        else:
            term, sc = item["term"], item.get("scope", "") if scope is None else scope
            before = learn.load_vocab_candidates()
            if not learn.accept_vocab_candidate(term, scope=sc):
                self.toast(f"“{term}” is already a word Shuush knows")
                return False

            def undo() -> None:
                learn.remove_vocab_term(term, scope=sc, sync_parakeet=True)
                learn.save_vocab_candidates(before)
            self.toast(f"Added word: {term}", undo)
        self.mark_stale(*[k for k in ("today", "teach") if k != source])
        return True

    def dismiss_item(self, item: dict, source: str = "") -> None:
        if item["kind"] == "fix":
            key = learn.reject_pair(item["heard"], item["meant"])
            self.toast(f"Dismissed: {item['heard']} → {item['meant']}", lambda k=key: learn.unreject_pair(k))
        else:
            key = learn.reject_vocab_candidate(item["term"])
            self.toast(f"Dismissed word: {item['term']}", lambda k=key: learn.unreject_vocab_candidate(k))
        self.mark_stale(*[k for k in ("today", "teach") if k != source])
