"""Teach: the learning inbox, the rules Shuush has learned (how often each
fired, demote in one tap), Do-key commands that matched nothing (map one to a
command in one click), and your words."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

import shuush_vocab_harvest as vocab_harvest  # noqa: E402
import voxtype_learn as learn  # noqa: E402
import voxtype_pp_gate as gate  # noqa: E402

from .. import domisses, store, takes  # noqa: E402
from .common import badge, button, group, label, Page, text_row, run_bg  # noqa: E402

SCOPES = (("", "All apps"), ("terminal", "Code & terminal"), ("chat", "Chat"))
RULES_SHOWN = 150


class Group:
    """A preferences group whose rows are replaced as a whole."""

    def __init__(self, title: str, description: str = "") -> None:
        self.group = group(title=title, description=description)
        self.rows: list[Gtk.Widget] = []

    def set_rows(self, rows: list[Gtk.Widget]) -> None:
        for r in self.rows:
            self.group.remove(r)
        self.rows = list(rows)
        for r in self.rows:
            self.group.add(r)

    def drop(self, row: Gtk.Widget) -> None:
        if row in self.rows:
            self.rows.remove(row)
            self.group.remove(row)


class TeachPage(Page):
    key, title, icon = "teach", "Teach", "accessories-dictionary-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.page = Adw.PreferencesPage()
        self.widget = self.page
        self.items: list[dict] = []
        self.idx = 0

        self.inbox = Group("Learning inbox", "What Shuush heard, and what it thinks you meant.")
        head = Gtk.Box(spacing=6)
        head.append(button("Scan for words", style="flat",
                           tooltip="Look for new names in your projects, terminals and history",
                           on=self._harvest))
        head.append(button("Sync", style="flat", tooltip="Send learned fixes and words to the speech engine",
                           on=self._sync))
        self.inbox.group.set_header_suffix(head)

        self.add = group(title="Teach a fix")
        self.add_heard = Adw.EntryRow(use_markup=False, title="Heard")
        self.add_meant = Adw.EntryRow(use_markup=False, title="Meant")
        self.add_meant.connect("entry-activated", lambda *_: self._add_fix())
        self.add_scope = Adw.ComboRow(use_markup=False, title="Where", model=Gtk.StringList.new([s[1] for s in SCOPES]))
        add_row = text_row()
        add_row.add_suffix(button("Teach", style="suggested-action", on=self._add_fix))
        for r in (self.add_heard, self.add_meant, self.add_scope, add_row):
            self.add.add(r)

        self.rules = Group("Learned rules")
        rhead = Gtk.Box(spacing=6)
        self.rule_search = Gtk.SearchEntry(placeholder_text="Search rules", width_chars=16)
        self.rule_search.connect("search-changed", lambda *_: self._render_rules())
        rhead.append(self.rule_search)
        self.rules.group.set_header_suffix(rhead)

        self.misses = Group("Do-key misses", "Commands you said that matched nothing. Map one to what you meant.")
        self.vocab = Group("Your words", "Spelled exactly like this wherever they're heard.")
        vhead = Gtk.Box(spacing=6)
        self.vocab_entry = Gtk.Entry(placeholder_text="Add a word", width_chars=14)
        self.vocab_entry.connect("activate", lambda *_: self._add_word())
        vhead.append(self.vocab_entry)
        vhead.append(button(icon="list-add-symbolic", style="flat", tooltip="Add", on=self._add_word))
        self.vocab.group.set_header_suffix(vhead)

        for g in (self.inbox.group, self.add, self.rules.group, self.misses.group, self.vocab.group):
            self.page.add(g)

    def refresh(self) -> None:
        self.items = takes.build_inbox_items(self.win.history, learn.load())
        self.idx = min(self.idx, max(0, len(self.items) - 1))
        self._render_inbox()
        self._render_rules()
        self._render_misses()
        self._render_vocab()

    def focus_search(self) -> bool:
        self.rule_search.grab_focus()
        return True

    # ── inbox ───────────────────────────────────────────────────────────
    def _inbox_row(self, item: dict) -> Adw.ActionRow:
        if item["kind"] == "fix":
            sub = [item["summary"], item["scope_label"]]
            if item.get("takes"):
                sub.append(f"from {len(item['takes'])} take{'s' if len(item['takes']) != 1 else ''}")
            row = text_row(title=f"{item['heard']} → {item['meant']}", subtitle=" · ".join(sub))
        else:
            row = text_row(title=item["term"], subtitle=f"New word · {item['summary']} · {item['scope_label']}")
        row.item = item  # type: ignore[attr-defined]
        if item.get("scope"):
            row.add_suffix(button("All apps", style="flat", tooltip="Accept it everywhere, not only here",
                                  on=lambda r=row: self._act(r, True, scope="")))
        row.add_suffix(button(icon="object-select-symbolic", style="flat", tooltip="Accept (A)",
                              on=lambda r=row: self._act(r, True)))
        row.add_suffix(button(icon="window-close-symbolic", style="flat", tooltip="Dismiss (D)",
                              on=lambda r=row: self._act(r, False)))
        return row

    def _render_inbox(self) -> None:
        if not self.items:
            self.inbox.set_rows([text_row(title="All caught up",
                                               subtitle="New fixes Shuush notices land here.")])
            return
        rows = [self._inbox_row(i) for i in self.items]
        hint = text_row(activatable=False)
        hint.add_prefix(label("A accept · D dismiss · J/K move", "caption", dim=True))
        self.inbox.set_rows(rows + [hint])
        self._mark()

    def _inbox_rows(self) -> list[Adw.ActionRow]:
        return [r for r in self.inbox.rows if hasattr(r, "item")]

    def _mark(self) -> None:
        for i, r in enumerate(self._inbox_rows()):
            (r.add_css_class if i == self.idx else r.remove_css_class)("inbox-active")

    def _act(self, row, accept: bool, scope: str | None = None) -> None:
        item = row.item
        if accept:
            if not self.win.accept_item(item, scope=scope, source="teach"):
                return
        else:
            self.win.dismiss_item(item, source="teach")
        self.inbox.drop(row)
        key = takes.inbox_key(item)
        self.items = [i for i in self.items if takes.inbox_key(i) != key]
        if not self.items:
            self._render_inbox()
        self.idx = min(self.idx, max(0, len(self.items) - 1))
        self._mark()
        if accept and item["kind"] == "fix":
            self._render_rules()
        elif accept:
            self._render_vocab()

    def on_key(self, keyval: int) -> bool:
        rows = self._inbox_rows()
        if not rows:
            return False
        if keyval in (Gdk.KEY_a, Gdk.KEY_A):
            self._act(rows[self.idx], True)
        elif keyval in (Gdk.KEY_d, Gdk.KEY_D):
            self._act(rows[self.idx], False)
        elif keyval == Gdk.KEY_j:
            self.idx = min(len(rows) - 1, self.idx + 1)
            self._mark()
        elif keyval == Gdk.KEY_k:
            self.idx = max(0, self.idx - 1)
            self._mark()
        else:
            return False
        return True

    def _harvest(self) -> None:
        self.win.toast("Looking for new words…")

        def done(res) -> None:
            if isinstance(res, Exception):
                self.win.toast("The scan didn't finish")
                return
            self.win.toast(f"Found {len(res)} word suggestion(s)" if res else "No new words found")
            self.refresh()
        run_bg(lambda: vocab_harvest.harvest_all(save=True), done)

    def _sync(self) -> None:
        n = learn.sync_replacements()
        pk = learn.sync_parakeet_vocab()
        self.win.toast(f"Synced {n} fixes and {pk['count']} of {pk['limit']} rescoring words")

    # ── rules ───────────────────────────────────────────────────────────
    def _add_fix(self) -> None:
        h, m = self.add_heard.get_text().strip(), self.add_meant.get_text().strip()
        if not h or not m:
            return
        scope = SCOPES[self.add_scope.get_selected()][0]
        undo: dict = {}
        why = learn.remember(h, m, "user", undo, scope=scope)
        if why:
            self.win.toast(f"Not learned: {why}")
            return
        self.add_heard.set_text("")
        self.add_meant.set_text("")
        self._render_rules()
        self.win.toast(f"Learned: {learn.norm(h)} → {m}", lambda: learn.undo_corrections(undo))

    def _render_rules(self) -> None:
        entries = learn.load_entries(include_removed=False)
        q = self.rule_search.get_text().strip().lower()
        st = learn.stats()
        self.rules.group.set_description(GLib.markup_escape_text(
            f"{len(entries)} rules · helped {st['total_applied']}× in all"))
        rows = []
        for e in sorted(entries, key=lambda e: (-int(e.get("applied") or 0), e["heard"])):
            fmt = takes.format_learned_row(e)
            if q and q not in f"{e['heard']} {e['meant']} {fmt['meta']} {fmt['scope']}".lower():
                continue
            sub = f"Fired {fmt['hits']}× · last {fmt['last_fired']}"
            if fmt["scope"]:
                sub += f" · {fmt['scope']}"
            row = text_row(title=fmt["title"], subtitle=sub, tooltip_text=fmt["tooltip"])
            row.add_suffix(badge(fmt["mode_badge"], fmt["mode_variant"]))
            h = e["heard"]
            if e.get("demoted") or e.get("source") == "hint":
                if h not in gate.AMBIGUOUS:
                    row.add_suffix(button("Restore", style="flat", tooltip="Make it an auto-fix again",
                                          on=lambda x=h: self._promote(x)))
            else:
                row.add_suffix(button("Demote", style="flat", tooltip="Only use it when the context fits",
                                      on=lambda x=h: self._demote(x)))
            row.add_suffix(button(icon="user-trash-symbolic", style="flat", tooltip="Forget",
                                  on=lambda x=h: self._forget(x)))
            rows.append(row)
            if len(rows) >= RULES_SHOWN:
                break
        if not rows:
            rows = [text_row(title="No rules" if not q else "No rules match")]
        self.rules.set_rows(rows)

    def _demote(self, h: str) -> None:
        if learn.demote_rule(h):
            self._render_rules()
            self.win.toast(f"“{h}” is now a hint", lambda: learn.promote_rule(h))

    def _promote(self, h: str) -> None:
        if learn.promote_rule(h):
            self._render_rules()
            self.win.toast(f"“{h}” is an auto-fix again", lambda: learn.demote_rule(h))

    def _forget(self, h: str) -> None:
        undo: dict = {}
        if learn.forget(h, undo):
            learn.remove_replacement(h)
            self._render_rules()
            self.win.toast(f"Forgot “{h}”", lambda: (learn.undo_corrections(undo), learn.sync_replacements()))

    # ── do-key misses ───────────────────────────────────────────────────
    def _render_misses(self) -> None:
        rows = []
        for m in domisses.read_misses():
            sub = f"{m['count']}× · {m['last_ts'][:16].replace('T', ' ')}"
            if m["app_class"]:
                sub += f" · {m['app_class']}"
            row = text_row(title=f"“{m['heard']}”", subtitle=sub)
            if m["near"]:
                row.add_suffix(button(f"Means “{m['near']}”", style="flat",
                                      tooltip="Map it in command-aliases.tsv",
                                      on=lambda h=m["heard"], n=m["near"]: self._map(h, n)))
            row.add_suffix(button("Map…", style="flat", tooltip="Choose the command it means",
                                  on=lambda h=m["heard"]: self._map_dialog(h)))
            rows.append(row)
        if not rows:
            rows = [text_row(title="No misses", subtitle="Every Do-key command matched something.")]
        self.misses.set_rows(rows)

    def _map(self, heard: str, means: str) -> None:
        if domisses.add_alias(heard, means):
            self._render_misses()
            self.win.toast(f"“{heard}” now means “{means}”", lambda: domisses.remove_alias(heard))
        else:
            self.win.toast("That phrase already has a meaning")

    def _map_dialog(self, heard: str) -> None:
        dlg = Adw.AlertDialog(heading=f"What does “{heard}” mean?",
                              body="Say what you'd say for the command you meant.")
        entry = Gtk.Entry(placeholder_text="e.g. next workspace", activates_default=True)
        known = domisses.command_suggestions()
        if known:
            entry.set_tooltip_text("For example: " + ", ".join(known[:6]))
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("map", "Map")
        dlg.set_response_appearance("map", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("map")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: self._map(heard, entry.get_text()) if r == "map"
                    and entry.get_text().strip() else None)
        dlg.present(self.win)

    # ── vocabulary ──────────────────────────────────────────────────────
    def _render_vocab(self) -> None:
        items = [(t, "") for t in store.read_vocab_entries("")]
        for sc in learn.list_vocab_scopes():
            items.extend((t, sc) for t in store.read_vocab_entries(sc))
        pk = learn.parakeet_vocab_status()
        self.vocab.group.set_description(GLib.markup_escape_text(
            f"{len(items)} words · {pk['count']} of {pk['limit']} sent to the speech engine for rescoring"))
        rows = []
        for term, scope in sorted(items, key=lambda x: (x[1], x[0].lower()))[:300]:
            row = text_row(title=term, subtitle=f"{learn.scope_label(scope)} only" if scope else "")
            row.set_title_selectable(True)
            row.add_suffix(button(icon="user-trash-symbolic", style="flat", tooltip="Remove",
                                  on=lambda t=term, s=scope: self._del_word(t, s)))
            rows.append(row)
        self.vocab.set_rows(rows or [text_row(title="No words yet")])

    def _add_word(self) -> None:
        term = self.vocab_entry.get_text().strip()
        if not term:
            return
        if store.add_vocab_term(term):
            self.vocab_entry.set_text("")
            self._render_vocab()
            self.win.toast(f"Added “{term}”", lambda: store.remove_vocab_term(term))
        else:
            self.win.toast(f"“{term}” is already in your words")

    def _del_word(self, term: str, scope: str) -> None:
        if store.remove_vocab_term(term, scope=scope):
            self._render_vocab()
            self.win.toast(f"Removed “{term}”", lambda: store.add_vocab_term(term, scope=scope))
