"""Today: the last take, what needs you, a health line only when something
is off, and this week in numbers."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk, Pango  # noqa: E402

import voxtype_learn as learn  # noqa: E402
from voxtype_reclean import run_reclean, update_history_entry  # noqa: E402

from .. import health, paths, store, takes, timing  # noqa: E402
from .charts import StageBar  # noqa: E402
from .common import app_icon, badge, button, clear, label, Page, text_row, run_bg, scrolled, section, set_badge  # noqa: E402

INBOX_SHOWN = 3


class TodayPage(Page):
    key, title, icon = "today", "Today", "go-home-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.banner = Adw.Banner(revealed=False, button_label="Open Health", use_markup=False)
        self.banner.connect("button-clicked", lambda *_: win.goto("health"))
        outer.append(self.banner)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=32,
                       margin_start=16, margin_end=16)
        outer.append(scrolled(body))
        self.widget = outer

        body.append(section("Last take"))
        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.card.add_css_class("card")
        for m in ("top", "bottom", "start", "end"):
            getattr(self.card, f"set_margin_{m}")(0)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=16,
                        margin_start=16, margin_end=16)
        self.card.append(inner)
        top = Gtk.Box(spacing=10)
        self.app_img = Gtk.Image(icon_name="input-keyboard-symbolic", pixel_size=24)
        top.append(self.app_img)
        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.app_lbl = label("", "heading", ellipsize=True)
        self.when_lbl = label("", "caption", dim=True)
        names.append(self.app_lbl)
        names.append(self.when_lbl)
        top.append(names)
        self.outcome = badge("", "neutral")
        top.append(self.outcome)
        inner.append(top)
        self.diff = label("", "body", wrap=True)
        self.diff.set_use_markup(True)
        self.diff.set_lines(6)
        self.diff.set_ellipsize(Pango.EllipsizeMode.END)
        inner.append(self.diff)
        self.legend = label("Struck through: removed · underlined: added", "caption", dim=True)
        inner.append(self.legend)
        self.reclean_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        self.reclean_lbl = label("", "body", wrap=True, selectable=True)
        self.reclean_lbl.set_use_markup(True)
        rc_acts = Gtk.Box(spacing=8)
        rc_acts.append(button("Use this", style="suggested-action pill", on=self._reclean_keep))
        rc_acts.append(button("Discard", style="flat", on=lambda: self.reclean_box.set_visible(False)))
        self.reclean_box.append(label("Re-cleaned", "caption", dim=True))
        self.reclean_box.append(self.reclean_lbl)
        self.reclean_box.append(rc_acts)
        inner.append(self.reclean_box)
        acts = Gtk.Box(spacing=8)
        self.keep_btn = button("Keep", style="suggested-action", tooltip="It's right: clear its review flag",
                               on=self._keep)
        self.fix_btn = button("Fix", tooltip="Edit it and teach the mistake", on=self._fix)
        self.reclean_btn = button("Re-clean", tooltip="Run cleanup again on what was heard (uses your providers)",
                                  on=self._reclean)
        for b in (self.keep_btn, self.fix_btn, self.reclean_btn):
            acts.append(b)
        inner.append(acts)
        self.empty = Adw.StatusPage(icon_name="audio-input-microphone-symbolic", title="No takes yet",
                                    description="Hold your dictation key and speak; the take shows up here.")
        self.empty.add_css_class("compact")
        body.append(self.card)
        body.append(self.empty)

        head = Gtk.Box(spacing=8)
        head.append(section("Needs you"))
        self.inbox_count = label("", "caption", dim=True, xalign=0)
        self.inbox_count.set_hexpand(True)
        head.append(self.inbox_count)
        head.append(button("Open Teach", style="flat", on=lambda: win.goto("teach")))
        body.append(head)
        self.inbox_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.inbox_list.add_css_class("boxed-list")
        body.append(self.inbox_list)
        self.inbox_keys = label("A accept · D dismiss · J/K move", "caption", dim=True)
        body.append(self.inbox_keys)

        body.append(section("This week"))
        kpis = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=1,
                           max_children_per_line=3, column_spacing=12, row_spacing=12, homogeneous=True)
        self.k_words, self.k_saved, self.k_lat = (self._kpi(kpis, t) for t in (
            "Words dictated", "Time saved vs typing at 40 WPM", "End to end, p50 / p90"))
        body.append(kpis)
        self.stage_bar = StageBar()
        body.append(self.stage_bar)
        self.lat_note = label("", "caption", dim=True, wrap=True)
        body.append(self.lat_note)

        self.entry: dict | None = None
        self.items: list[dict] = []
        self.idx = 0
        self.rows: list[Gtk.ListBoxRow] = []

    @staticmethod
    def _kpi(parent: Gtk.FlowBox, title: str) -> tuple[Gtk.Label, Gtk.Label]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.add_css_class("card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=12, margin_bottom=12,
                        margin_start=14, margin_end=14)
        val = label("—", "kpi")
        sub = label("", "caption", dim=True, ellipsize=True)
        inner.append(label(title, "caption", dim=True, ellipsize=True))
        inner.append(val)
        inner.append(sub)
        box.append(inner)
        parent.append(box)
        return val, sub

    # ── render ──────────────────────────────────────────────────────────
    def refresh(self) -> None:
        h = self.win.history
        self.entry = h[0] if h else None
        self._render_last()
        self.items = takes.build_inbox_items(h, learn.load())
        self.idx = min(self.idx, max(0, len(self.items) - 1))
        self._render_inbox()
        self._render_week()
        self._check_health()

    def _render_last(self) -> None:
        d = self.entry
        self.card.set_visible(d is not None)
        self.empty.set_visible(d is None)
        self.reclean_box.set_visible(False)
        if d is None:
            return
        self.app_img.set_from_icon_name(app_icon(d.get("app_class") or ""))
        self.app_lbl.set_text(takes.app_name(d))
        e2e = takes.end_to_end_ms(d)
        when = (d.get("ts") or "")[11:16]
        self.when_lbl.set_text(" · ".join(x for x in (when, f"{e2e} ms end to end" if e2e else "",
                                                      f"{d.get('mode') or 'default'} profile") if x))
        set_badge(self.outcome, *takes.outcome_badge(d))
        changed = (d.get("raw") or "") != (d.get("clean") or "")
        self.diff.set_markup(takes.diff_markup(d.get("raw", ""), d.get("clean", "")) or "")
        self.legend.set_visible(changed)
        self.keep_btn.set_sensitive(bool(d.get("review")))
        self.keep_btn.set_tooltip_text("It's right: clear its review flag" if d.get("review") else "Nothing to review")

    def _render_inbox(self) -> None:
        clear(self.inbox_list)
        self.rows = []
        n = len(self.items)
        self.inbox_count.set_text(f"{n} to look at" if n else "Nothing waiting")
        self.inbox_keys.set_visible(n > 0)
        if not n:
            row = text_row(title="All caught up", subtitle="New fixes Shuush notices land here.")
            self.inbox_list.append(row)
            return
        for item in self.items[:INBOX_SHOWN]:
            self._append_row(item)
        self._mark_active()

    def _append_row(self, item: dict) -> None:
        if item["kind"] == "fix":
            row = text_row(title=f"{item['heard']} → {item['meant']}", subtitle=item["summary"])
        else:
            row = text_row(title=item["term"], subtitle=f"New word · {item['summary']}")
        row.set_title_lines(1)
        row.item = item  # type: ignore[attr-defined]
        row.add_suffix(button(icon="object-select-symbolic", tooltip="Accept (A)", style="flat",
                              on=lambda r=row: self._act(r, True)))
        row.add_suffix(button(icon="window-close-symbolic", tooltip="Dismiss (D)", style="flat",
                              on=lambda r=row: self._act(r, False)))
        self.inbox_list.append(row)
        self.rows.append(row)

    def _mark_active(self) -> None:
        for i, r in enumerate(self.rows):
            if i == self.idx:
                r.add_css_class("inbox-active")
            else:
                r.remove_css_class("inbox-active")

    def _act(self, row: Gtk.ListBoxRow, accept: bool) -> None:
        """Accept or dismiss one item and change only its row."""
        item = row.item
        if accept:
            if not self.win.accept_item(item, source="today"):
                return
        else:
            self.win.dismiss_item(item, source="today")
        key = takes.inbox_key(item)
        self.items = [i for i in self.items if takes.inbox_key(i) != key]
        if row in self.rows:
            self.rows.remove(row)
            self.inbox_list.remove(row)
        shown = {takes.inbox_key(r.item) for r in self.rows}
        nxt = next((i for i in self.items if takes.inbox_key(i) not in shown), None)
        if nxt is not None and len(self.rows) < INBOX_SHOWN:
            self._append_row(nxt)
        n = len(self.items)
        self.inbox_count.set_text(f"{n} to look at" if n else "Nothing waiting")
        self.inbox_keys.set_visible(n > 0)
        if not self.rows:
            self.inbox_list.append(text_row(title="All caught up",
                                                 subtitle="New fixes Shuush notices land here."))
        self.idx = min(self.idx, max(0, len(self.rows) - 1))
        self._mark_active()

    def _render_week(self) -> None:
        wk = timing.week(self.win.history)
        self.k_words[0].set_text(f"{wk['words']:,}")
        self.k_words[1].set_text(f"{wk['takes']} takes")
        self.k_saved[0].set_text(timing.human_duration(wk["saved_s"]) if wk["timed"] else "—")
        self.k_saved[1].set_text(f"from {wk['timed']} timed takes" if wk["timed"] else "no timed takes yet")
        lat = wk["latency"]
        if lat["n"]:
            self.k_lat[0].set_text(f"{lat['p50']} / {lat['p90']} ms")
            self.k_lat[1].set_text(f"key release to typed · {lat['n']} takes")
            parts = [(k, lbl, f, next(s["p50"] for s in lat["stages"] if s["key"] == k))
                     for k, lbl, f in timing.stacked_bar(lat)]
            self.stage_bar.set_parts(parts)
            self.stage_bar.set_visible(bool(parts))
            self.lat_note.set_text("Median of each stage, in order. Stages overlap a little, so they "
                                   "need not add up to the end-to-end median.")
        else:
            self.k_lat[0].set_text("—")
            self.k_lat[1].set_text("no timed takes this week")
            self.stage_bar.set_visible(False)
            self.lat_note.set_text("")

    def _check_health(self) -> None:
        order = store.read_env_flag("PP_ORDER", "local").split()

        def work():
            day = health.report(1.0)
            running, st = store.daemon_status()
            return health.issues(daemon=health.daemon_issue(day, running, st),
                                 mic=health.mic_issue(health.mic_status()),
                                 provider=health.provider_issue(order),
                                 gpu=health.gpu_issue())

        def done(res) -> None:
            items = res if isinstance(res, list) else []
            self.banner.set_title(" · ".join(items))
            self.banner.set_revealed(bool(items))
        run_bg(work, done)

    # ── actions ─────────────────────────────────────────────────────────
    def _keep(self) -> None:
        d = self.entry
        if not d:
            return
        old = takes.mark_kept(d)
        if old is None:
            self.win.toast("Couldn't find this take in history")
            return
        self.keep_btn.set_sensitive(False)
        set_badge(self.outcome, *takes.outcome_badge(d))
        self.win.toast("Kept", lambda e=d, o=old: takes.unmark_kept(e, o))
        self.win.mark_stale("takes")

    def _fix(self) -> None:
        if self.entry:
            self.win.open_take(self.entry, edit=True)

    def _reclean(self) -> None:
        d = self.entry
        if not d or not d.get("raw"):
            return
        mode = d.get("mode") or "default"
        self.reclean_btn.set_sensitive(False)
        self.reclean_btn.set_label("Re-cleaning…")

        def done(res) -> None:
            self.reclean_btn.set_sensitive(True)
            self.reclean_btn.set_label("Re-clean")
            ok, out = res if isinstance(res, tuple) else (False, str(res))
            if not ok:
                self.win.toast(out or "Re-clean failed")
                return
            self._pending = (d, mode, out)
            self.reclean_lbl.set_markup(takes.diff_markup(d.get("raw", ""), out))
            self.reclean_box.set_visible(True)
        run_bg(lambda: run_reclean(d.get("raw", ""), mode), done)

    def _reclean_keep(self) -> None:
        d, mode, out = getattr(self, "_pending", (None, "", ""))
        if not d:
            return
        prev, prev_mode = d.get("clean", ""), d.get("mode", "default")
        if not update_history_entry(paths.history(), d, out, mode):
            self.win.toast("Couldn't update this take in history")
            return
        self.reclean_box.set_visible(False)
        self.win.toast("Re-cleaned text kept",
                       lambda: update_history_entry(paths.history(), d, prev, prev_mode))
        self.win.reload()

    # ── keys ────────────────────────────────────────────────────────────
    def on_key(self, keyval: int) -> bool:
        if not self.rows:
            return False
        if keyval in (Gdk.KEY_a, Gdk.KEY_A):
            self._act(self.rows[self.idx], True)
        elif keyval in (Gdk.KEY_d, Gdk.KEY_D):
            self._act(self.rows[self.idx], False)
        elif keyval in (Gdk.KEY_j, Gdk.KEY_J):
            self.idx = min(len(self.rows) - 1, self.idx + 1)
            self._mark_active()
        elif keyval in (Gdk.KEY_k, Gdk.KEY_K):
            self.idx = max(0, self.idx - 1)
            self._mark_active()
        else:
            return False
        return True
