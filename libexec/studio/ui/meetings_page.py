"""Meetings: voxtype's recorded meetings, their transcript by speaker,
naming speakers, export, and a summary with action items on request."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .. import meetings  # noqa: E402
from .common import button, clear, group, label, Page, run_bg, section  # noqa: E402


class MeetingsPage(Page):
    key, title, icon = "meetings", "Meetings", "system-users-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.stack = Gtk.Stack()
        self.widget = self.stack
        self.loading = Adw.StatusPage(title="Looking for meetings…", child=Adw.Spinner())
        self.unavailable = Adw.StatusPage(
            icon_name="system-users-symbolic", title="Meetings need voxtype's meeting mode",
            description="This voxtype has no meeting command. The voxtype fork records meetings with "
                        "speakers; install it to see them here.")
        self.none = Adw.StatusPage(icon_name="system-users-symbolic", title="No meetings yet",
                                   description="Start one with “voxtype meeting start”. It appears here when it ends.")
        for name, w in (("loading", self.loading), ("unavailable", self.unavailable), ("none", self.none)):
            self.stack.add_named(w, name)

        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=300)
        self.narrow_setters = [(self.split, "collapsed", True)]
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-activated", lambda _l, r: self._open(r.meeting))
        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.split.set_sidebar(Adw.NavigationPage(title="Meetings", child=side))

        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=16, margin_bottom=24,
                              margin_start=16, margin_end=16)
        self.detail_page = Adw.NavigationPage(
            title="Meeting", child=Gtk.ScrolledWindow(child=self.detail, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.split.set_content(self.detail_page)
        self.stack.add_named(self.split, "list")
        self.current: dict | None = None
        self.doc: dict = {}

    def refresh(self) -> None:
        self.stack.set_visible_child_name("loading")

        def work():
            if not meetings.available():
                return None
            return meetings.list_meetings()

        def done(res) -> None:
            if res is None or isinstance(res, Exception):
                self.stack.set_visible_child_name("unavailable")
                return
            if not res:
                self.stack.set_visible_child_name("none")
                return
            clear(self.list)
            for m in res:
                row = Gtk.ListBoxRow()
                row.meeting = m  # type: ignore[attr-defined]
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                              margin_start=6, margin_end=6)
                box.append(label(m["title"], "body", ellipsize=True))
                box.append(label(f"{m['date']} · {m['duration']}", "caption", dim=True, num=True))
                row.set_child(box)
                self.list.append(row)
            self.stack.set_visible_child_name("list")
            self._open(res[0])
        run_bg(work, done)

    def _open(self, m: dict) -> None:
        self.current = m
        self.detail_page.set_title(m["title"])
        clear(self.detail)
        self.detail.append(Adw.Spinner())

        def done(doc) -> None:
            if self.current is not m:
                return
            self.doc = doc if isinstance(doc, dict) else {}
            self._render()
        run_bg(lambda: meetings.transcript(m["id"]), done)
        self.split.set_show_content(True)

    def _render(self) -> None:
        m, doc = self.current or {}, self.doc
        clear(self.detail)
        self.detail.append(label(m.get("title", ""), "heading"))
        self.detail.append(label(f"{m.get('date', '')} · {m.get('duration', '')} · {m.get('status', '')}",
                                 "caption", dim=True, num=True))
        acts = Gtk.Box(spacing=8)
        for fmt, txt in (("markdown", "Export Markdown"), ("text", "Export text"), ("json", "Export JSON")):
            acts.append(button(txt, style="flat", on=lambda f=fmt: self._export(f)))
        self.detail.append(acts)

        spk = meetings.speakers(doc)
        if spk:
            g = group(title="Speakers", description="Give a speaker a name; the transcript uses it.")
            for s in spk:
                row = Adw.EntryRow(use_markup=False, title=s, show_apply_button=True)
                row.connect("apply", lambda r, sid=s: self._label(sid, r.get_text()))
                g.add(row)
            self.detail.append(g)

        self.detail.append(section("Action items"))
        items = meetings.stored_action_items(doc)
        self.items_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._fill_items(items)
        self.detail.append(self.items_box)
        self.sum_btn = button("Summarize", tooltip="Key points and action items. Uses voxtype's summary model.",
                              on=self._summarize)
        self.sum_btn.set_halign(Gtk.Align.START)
        self.detail.append(self.sum_btn)

        self.detail.append(section("Transcript"))
        segs = meetings.segments(doc)
        if not segs:
            self.detail.append(label("No transcript was exported for this meeting.", "caption", dim=True))
        echoes = meetings.echo_count(doc)
        if echoes:
            self.detail.append(label(f"{echoes} of your lines only repeated the call and are hidden.",
                                     "caption", dim=True))
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("boxed-list")
        for s in segs[:2000]:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=8, margin_bottom=8,
                          margin_start=12, margin_end=12)
            row.append(label(f"{meetings.clock(s['start_ms'])}  {s['speaker']}", "caption", dim=True, num=True))
            row.append(label(s["text"], "body", wrap=True, selectable=True))
            lst.append(row)
        if segs:
            self.detail.append(lst)

    def _fill_items(self, items: list[str]) -> None:
        clear(self.items_box)
        if not items:
            self.items_box.append(label("None yet. Summarize the meeting to find them.", "caption", dim=True))
        for it in items:
            self.items_box.append(Gtk.CheckButton(label=it))

    def _summarize(self) -> None:
        m = self.current
        if not m:
            return
        self.sum_btn.set_sensitive(False)
        self.sum_btn.set_label("Summarizing…")

        def done(res) -> None:
            self.sum_btn.set_sensitive(True)
            self.sum_btn.set_label("Summarize")
            ok, out = res if isinstance(res, tuple) else (False, "")
            if not ok:
                self.win.toast("The summary didn't finish")
                return
            self._fill_items(meetings.action_items(out))
        run_bg(lambda: meetings.summarize(m["id"]), done)

    def _label(self, speaker: str, name: str) -> None:
        m = self.current
        if not m:
            return
        ok, msg = meetings.label_speaker(m["id"], speaker, name)
        self.win.toast(f"{speaker} is now {name}" if ok else (msg or "Couldn't name the speaker"))
        if ok:
            self._open(m)

    def _export(self, fmt: str) -> None:
        m = self.current
        if not m:
            return
        ext = {"markdown": "md", "text": "txt", "json": "json"}[fmt]
        dlg = Gtk.FileDialog(title="Export meeting", initial_name=f"{m['title'] or 'meeting'}.{ext}")

        def chosen(d, res) -> None:
            try:
                f = d.save_finish(res)
            except Exception:  # noqa: BLE001 - cancelled
                return
            if f is None or f.get_path() is None:
                return
            ok, msg = meetings.export(m["id"], fmt, f.get_path())
            self.win.toast("Exported" if ok else (msg or "Export failed"))
        dlg.save(self.win, None, chosen)

    def escape(self) -> bool:
        if self.split.get_collapsed() and self.split.get_show_content():
            self.split.set_show_content(False)
            return True
        return False


