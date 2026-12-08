"""Takes: every take in a recycling list, grouped by day, with an inspector
for one: its timing waterfall, its own audio, edit & teach, re-clean."""
from __future__ import annotations

import subprocess
from datetime import date, timedelta

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

import voxtype_learn as learn  # noqa: E402
from voxtype_reclean import compute_swaps, run_reclean, update_history_entry  # noqa: E402
from voxtype_storage import cleanup_provenance, needs_cleanup  # noqa: E402

from .. import paths, store, takes, timing  # noqa: E402
from .charts import Waterfall  # noqa: E402
from .common import badge, button, clear, label, Page, run_bg, section, set_badge, TakeItem  # noqa: E402

FILTERS = (("all", "All takes"), ("review", "Needs review"), ("fixes", "With fixes"),
           ("not_cleaned", "Not cleaned"), ("not_landed", "Didn't land"))


def day_title(day: str) -> str:
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return "Earlier"
    today = date.today()
    if d == today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    return d.strftime("%A, %-d %B") if d.year == today.year else d.strftime("%-d %B %Y")


class TakesPage(Page):
    key, title, icon = "takes", "Takes", "view-list-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.entry: dict | None = None
        self.filter_mode = "all"
        self.swap_checks: list[tuple[Gtk.CheckButton, str, str]] = []
        self._gen = 0
        self._pending: tuple[dict, str, str] | None = None
        self.profiles: list[str] = []

        self.split = Adw.OverlaySplitView(sidebar_position=Gtk.PackType.END, show_sidebar=False,
                                          min_sidebar_width=360, max_sidebar_width=460,
                                          sidebar_width_fraction=0.42)
        self.narrow_setters = [(self.split, "collapsed", True)]
        self.split.connect("notify::show-sidebar", self._on_sidebar)
        self.widget = self.split

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bar = Gtk.Box(spacing=8, margin_top=12, margin_bottom=8, margin_start=16, margin_end=16)
        self.search = Gtk.SearchEntry(placeholder_text="Search takes", hexpand=True)
        self.search.connect("search-changed", lambda *_: self._refilter())
        bar.append(self.search)
        self.filter_dd = Gtk.DropDown.new_from_strings([lbl for _k, lbl in FILTERS])
        self.filter_dd.set_tooltip_text("Show")
        self.filter_dd.connect("notify::selected", self._on_filter)
        bar.append(self.filter_dd)
        main.append(bar)

        self.store = Gio.ListStore(item_type=TakeItem)
        self.filter = Gtk.CustomFilter.new(self._match, None)
        filtered = Gtk.FilterListModel(model=self.store, filter=self.filter)
        day_sorter = Gtk.CustomSorter.new(lambda a, b, _u: (a.day < b.day) - (a.day > b.day), None)
        ts_sorter = Gtk.CustomSorter.new(lambda a, b, _u: (a.ts < b.ts) - (a.ts > b.ts), None)
        sections = Gtk.SortListModel(model=filtered, sorter=ts_sorter, section_sorter=day_sorter)
        self.selection = Gtk.SingleSelection(model=sections, autoselect=False, can_unselect=True)
        self.selection.connect("notify::selected", self._on_selected)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_row)
        factory.connect("bind", self._bind_row)
        headers = Gtk.SignalListItemFactory()
        headers.connect("setup", lambda _f, h: h.set_child(label("", "caption", dim=True)))
        headers.connect("bind", lambda _f, h: h.get_child().set_text(day_title(h.get_item().day)))
        self.view = Gtk.ListView(model=self.selection, factory=factory, header_factory=headers,
                                 single_click_activate=False, show_separators=False)
        self.view.add_css_class("navigation-sidebar")
        self.view.connect("activate", lambda _v, pos: self._open_at(pos))
        sc = Gtk.ScrolledWindow(child=self.view, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.empty = Adw.StatusPage(icon_name="audio-input-microphone-symbolic", title="No takes",
                                    description="Nothing matches. Takes appear here as you dictate.",
                                    vexpand=True, visible=False)
        main.append(sc)
        main.append(self.empty)
        self.split.set_content(main)
        self.split.set_sidebar(self._build_inspector())

    # ── list ────────────────────────────────────────────────────────────
    def _setup_row(self, _f, item: Gtk.ListItem) -> None:
        row = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=6, margin_end=6)
        t = label("", "caption", dim=True, num=True)
        t.set_width_chars(5)
        t.set_valign(Gtk.Align.START)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        text = label("", "body", wrap=True, ellipsize=True)
        text.set_lines(2)
        meta = label("", "caption", dim=True, ellipsize=True, num=True)
        col.append(text)
        col.append(meta)
        out = badge("", "neutral")
        out.set_valign(Gtk.Align.START)
        for w in (t, col, out):
            row.append(w)
        item.set_child(row)

    def _bind_row(self, _f, item: Gtk.ListItem) -> None:
        d = item.get_item().entry
        t, col, out = list(_children(item.get_child()))
        text, meta = list(_children(col))
        t.set_text((d.get("ts") or "")[11:16] or "—")
        text.set_text(" ".join((d.get("clean") or d.get("raw") or "").split()) or "(nothing heard)")
        e2e = takes.end_to_end_ms(d)
        meta.set_text(" · ".join(x for x in (takes.app_name(d), f"{e2e} ms" if e2e is not None else "") if x))
        meta.set_tooltip_text("App · key release to typed" if e2e is not None else None)
        set_badge(out, *takes.outcome_badge(d))

    def _match(self, it: TakeItem, _u=None) -> bool:
        d = it.entry
        m = self.filter_mode
        if m == "review" and not d.get("review"):
            return False
        if m == "fixes" and not d.get("swaps"):
            return False
        if m == "not_cleaned" and not needs_cleanup(d):
            return False
        if m == "not_landed" and d.get("outcome") in (None, "", "delivered"):
            return False
        q = self.search.get_text().strip().lower()
        return not q or q in (f"{d.get('raw', '')} {d.get('clean', '')} {d.get('app_class', '')}").lower()

    def _refilter(self) -> None:
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self.empty.set_visible(self.selection.get_n_items() == 0)

    def _on_filter(self, dd, _p) -> None:
        self.filter_mode = FILTERS[dd.get_selected()][0]
        self._refilter()

    def refresh(self) -> None:
        hist = self.win.history
        keys = [(d.get("ts"), d.get("raw")) for d in hist]
        have = [(it.entry.get("ts"), it.entry.get("raw")) for it in self.store]
        if have and keys[len(keys) - len(have):] == have and len(keys) >= len(have):
            new = len(keys) - len(have)
            if new:
                self.store.splice(0, 0, [TakeItem(d) for d in hist[:new]])
            for it, d in zip(list(self.store)[new:], hist[new:]):
                it.entry = d
            if len(have):
                self.store.items_changed(new, len(have), len(have))
        else:
            self.store.splice(0, self.store.get_n_items(), [TakeItem(d) for d in hist])
        self._refilter()
        if self.entry is not None:
            k = (self.entry.get("ts"), self.entry.get("raw"))
            self.entry = next((d for d in hist if (d.get("ts"), d.get("raw")) == k), self.entry)

    def focus_search(self) -> bool:
        self.search.grab_focus()
        return True

    def _on_selected(self, sel, _p) -> None:
        it = sel.get_selected_item()
        if it is not None:
            self._show(it.entry)

    def _open_at(self, pos: int) -> None:
        it = self.selection.get_item(pos)
        if it is not None:
            self._show(it.entry)

    def show_entry(self, entry: dict, edit: bool = False) -> None:
        for i in range(self.selection.get_n_items()):
            if self.selection.get_item(i).entry is entry:
                self.selection.set_selected(i)
                self.view.scroll_to(i, Gtk.ListScrollFlags.NONE, None)
                break
        self._show(entry)
        if edit:
            self.editor.grab_focus()

    # ── inspector ───────────────────────────────────────────────────────
    def _build_inspector(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        head = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False, show_back_button=False)
        self.ins_title = Adw.WindowTitle(title="Take")
        head.set_title_widget(self.ins_title)
        head.pack_end(button(icon="window-close-symbolic", tooltip="Close (Esc)", style="flat",
                             on=self.close_inspector))
        view.add_top_bar(head)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=12, margin_bottom=24,
                      margin_start=16, margin_end=16)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True))

        top = Gtk.Box(spacing=8)
        self.ins_meta = label("", "caption", dim=True, wrap=True, selectable=True)
        self.ins_meta.set_hexpand(True)
        top.append(self.ins_meta)
        self.ins_badge = badge("", "neutral")
        top.append(self.ins_badge)
        box.append(top)

        box.append(section("Heard → typed"))
        self.ins_diff = label("", "body", wrap=True, selectable=True)
        self.ins_diff.set_use_markup(True)
        box.append(self.ins_diff)
        box.append(label("Struck through: removed · underlined: added", "caption", dim=True))

        box.append(section("Timing"))
        self.ins_e2e = label("", "caption", dim=True, num=True)
        box.append(self.ins_e2e)
        self.waterfall = Waterfall()
        box.append(self.waterfall)

        audio = Gtk.Box(spacing=8)
        self.play_btn = button("Play this take", icon="", style="", on=self._play)
        self.audio_note = label("", "caption", dim=True, wrap=True)
        self.audio_note.set_hexpand(True)
        audio.append(self.play_btn)
        audio.append(self.audio_note)
        box.append(audio)

        box.append(section("Edit & teach"))
        self.swaps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.append(self.swaps_box)
        self.editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                   left_margin=10, right_margin=10)
        self.editor.add_css_class("t-body")
        self.editor.add_css_class("card")
        self.editor.set_size_request(-1, 110)
        ed_keys = Gtk.EventControllerKey()
        ed_keys.connect("key-pressed", self._editor_key)
        self.editor.add_controller(ed_keys)
        box.append(self.editor)
        acts = Gtk.Box(spacing=8)
        acts.append(button("Learn & copy", style="suggested-action", tooltip="Teach the words you changed (Ctrl+Enter)",
                           on=self._learn))
        acts.append(button("Copy", on=self._copy))
        acts.append(button("Add word", tooltip="Add the selected word to your vocabulary", on=self._add_word))
        acts.append(button("Try…", tooltip="Run this take through the pipeline (Ctrl+T)",
                           on=lambda: self.win.open_try((self.entry or {}).get("raw", ""),
                                                        (self.entry or {}).get("app_class", ""))))
        box.append(acts)

        box.append(section("Re-clean"))
        rc = Gtk.Box(spacing=8)
        self.profile_dd = Gtk.DropDown.new_from_strings(["default"])
        self.profile_dd.set_tooltip_text("Profile")
        self.reclean_btn = button("Re-clean", tooltip="Run cleanup again on what was heard (uses your providers)",
                                  on=self._reclean)
        rc.append(self.profile_dd)
        rc.append(self.reclean_btn)
        box.append(rc)
        self.rc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        self.rc_diff = label("", "body", wrap=True, selectable=True)
        self.rc_diff.set_use_markup(True)
        rc_acts = Gtk.Box(spacing=8)
        rc_acts.append(button("Keep", style="suggested-action", on=self._reclean_keep))
        rc_acts.append(button("Discard", style="flat", on=lambda: self.rc_box.set_visible(False)))
        self.rc_box.append(self.rc_diff)
        self.rc_box.append(rc_acts)
        box.append(self.rc_box)
        return view

    def _on_sidebar(self, *_a) -> None:
        if not self.split.get_show_sidebar():
            self.selection.set_selected(Gtk.INVALID_LIST_POSITION)

    def close_inspector(self) -> None:
        self.split.set_show_sidebar(False)

    def escape(self) -> bool:
        if self.split.get_show_sidebar():
            self.close_inspector()
            return True
        return False

    def _show(self, d: dict) -> None:
        self.entry = d
        self._gen += 1
        self._pending = None
        self.rc_box.set_visible(False)
        self.reclean_btn.set_sensitive(True)
        self.reclean_btn.set_label("Re-clean")
        self.ins_title.set_title(takes.app_name(d))
        self.ins_title.set_subtitle((d.get("ts") or "")[:16].replace("T", " "))
        cleanup, reason = cleanup_provenance(d)
        wpm = takes.take_wpm(d)
        meta = [f"{d.get('mode') or 'default'} profile" + (f" · {int(round(wpm))} WPM" if wpm else ""),
                cleanup + (" · context used" if d.get("context_used") is True else ""),
                reason or d.get("review") or ""]
        self.ins_meta.set_text("\n".join(x for x in meta if x))
        set_badge(self.ins_badge, *takes.outcome_badge(d))
        self.ins_diff.set_markup(takes.diff_markup(d.get("raw", ""), d.get("clean", "")))
        self.editor.get_buffer().set_text(d.get("clean", ""))

        tid = str(d.get("take_id") or "")
        doc = timing.read_take_timing(paths.rt() / "takes" / tid) if tid.isdecimal() else None
        rows = timing.waterfall(doc)
        self.waterfall.set_rows(rows)
        e2e = timing.end_to_end(doc) if doc else takes.end_to_end_ms(d)
        self.ins_e2e.set_text(f"{e2e} ms from key release to typed" if e2e is not None else "")
        self.ins_e2e.set_visible(e2e is not None)

        wav, why = takes.take_audio(tid, paths.rt())
        self._wav = wav
        self.play_btn.set_visible(wav is not None)
        self.audio_note.set_text(why)

        clear(self.swaps_box)
        self.swap_checks = []
        known = learn.load()
        for swap in d.get("swaps") or []:
            if " -> " not in swap:
                continue
            h, m = swap.split(" -> ", 1)
            already = learn.norm(h) in known
            chk = Gtk.CheckButton(label=f"{h} → {m}", sensitive=not already)
            chk.add_css_class("t-body")
            if already:
                chk.set_tooltip_text("Already learned")
            else:
                self.swap_checks.append((chk, h, m))
            self.swaps_box.append(chk)
        self.swaps_box.set_visible(bool(d.get("swaps")))

        profs = store.available_profiles()
        mode = d.get("mode") or "default"
        if mode not in profs:
            profs.append(mode)
        if profs != self.profiles:
            self.profiles = profs
            self.profile_dd.set_model(Gtk.StringList.new(profs))
        self.profile_dd.set_selected(self.profiles.index(mode))
        self.split.set_show_sidebar(True)

    # ── inspector actions ───────────────────────────────────────────────
    def _play(self) -> None:
        wav = getattr(self, "_wav", None)
        if wav is None:
            return
        cmd = takes.player_command(wav)
        if not cmd:
            self.win.toast("Install pipewire (pw-play), paplay or mpv to play audio")
            return
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            self.win.toast("Couldn't start the audio player")

    def _edited(self) -> str:
        buf = self.editor.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()

    def _editor_key(self, _c, keyval, _code, state) -> bool:
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._learn()
            return True
        return False

    def _learn(self) -> None:
        d = self.entry
        edited = self._edited()
        if not d or not edited:
            return
        undo: dict = {}
        learned = takes.learn_from_pair(d.get("raw", ""), d.get("clean", ""), edited, undo)
        for chk, h, m in self.swap_checks:
            if chk.get_active() and not learn.remember(h, m, "user", undo):
                learned.append((learn.norm(h), m))
        store.wl_copy(edited)
        if learned:
            summary = ", ".join(f"{h} → {m}" for h, m in learned[:3])
            self.win.toast(f"Learned and copied: {summary}", lambda: learn.undo_corrections(undo))
            self.win.mark_stale("today", "teach")
        else:
            self.win.toast("Copied. Change a word or tick a repair to teach it.")

    def _copy(self) -> None:
        if (t := self._edited()):
            store.wl_copy(t)
            self.win.toast("Copied")

    def _add_word(self) -> None:
        buf = self.editor.get_buffer()
        bounds = buf.get_selection_bounds()
        if not bounds:
            self.win.toast("Select a word in the text first")
            return
        sel = buf.get_text(bounds[0], bounds[1], True).strip(" .,;:!?\"'()[]{}")
        if not sel:
            return
        if store.add_vocab_term(sel):
            self.win.toast(f"Added “{sel}” to your words", lambda s=sel: store.remove_vocab_term(s))
            self.win.mark_stale("teach")
        else:
            self.win.toast(f"“{sel}” is already in your words")

    def _reclean(self) -> None:
        d = self.entry
        if not d or not d.get("raw"):
            return
        i = self.profile_dd.get_selected()
        mode = self.profiles[i] if 0 <= i < len(self.profiles) else (d.get("mode") or "default")
        self._gen += 1
        gen = self._gen
        self.reclean_btn.set_sensitive(False)
        self.reclean_btn.set_label("Re-cleaning…")
        self.rc_box.set_visible(False)

        def done(res) -> None:
            if gen != self._gen or self.entry is not d:
                return
            self.reclean_btn.set_sensitive(True)
            self.reclean_btn.set_label("Re-clean")
            ok, out = res if isinstance(res, tuple) else (False, str(res))
            if not ok:
                self.win.toast(out or "Re-clean failed")
                return
            self._pending = (d, mode, out)
            self.rc_diff.set_markup(takes.diff_markup(d.get("raw", ""), out))
            self.rc_box.set_visible(True)
        run_bg(lambda: run_reclean(d.get("raw", ""), mode), done)

    def _reclean_keep(self) -> None:
        if not self._pending:
            return
        d, mode, new = self._pending
        prev, prev_mode = d.get("clean", ""), d.get("mode", "default")
        self._pending = None
        self.rc_box.set_visible(False)
        if not update_history_entry(paths.history(), d, new, mode):
            self.win.toast("Couldn't update this take in history")
            return
        d["clean"], d["mode"] = new, mode
        d["swaps"] = compute_swaps(d.get("raw", ""), new, mode)
        self._show(d)
        self.win.toast(f"Kept the re-cleaned text ({mode})",
                       lambda: update_history_entry(paths.history(), d, prev, prev_mode))
        self.win.mark_stale("today")


def _children(w: Gtk.Widget):
    c = w.get_first_child()
    while c is not None:
        yield c
        c = c.get_next_sibling()
