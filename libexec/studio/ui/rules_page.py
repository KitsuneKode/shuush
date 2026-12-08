"""Rules: which apps, sites and people get which formatting (styles.toml),
suggestions from the apps you really dictate into, Try, sounds-like and snippets."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .. import store, styles, takes  # noqa: E402
from .common import button, clear, group, label, Page, text_row  # noqa: E402
from .teach_page import Group  # noqa: E402
from .try_sheet import TryPanel  # noqa: E402

KIND_LABELS = (("apps", "App"), ("sites", "Site"), ("recipients", "Person or chat"))
DESCRIPTIONS = {
    "agent": "Prompts: one clean paragraph, identifiers verbatim.",
    "code": "Terminals and editors: commands stay lowercase, no closing period.",
    "chat": "Messages: casual, one paragraph, no final period on one line.",
    "email": "Greeting and sign-off on their own lines.",
    "docs": "Full sentences, paragraphs where the topic changes.",
}


class RulesPage(Page):
    key, title, icon = "rules", "Rules", "format-justify-left-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.page = Adw.PreferencesPage()
        self.widget = self.page
        self.fam_groups: dict[str, tuple[Adw.PreferencesGroup, Adw.WrapBox, Adw.EntryRow, Adw.ComboRow]] = {}
        self.families_built: list[str] = []

        self.suggest = Group("From your dictation", "Apps you dictate into that no rule names yet.")
        self.page.add(self.suggest.group)

        self.try_group = group(title="Try it",
                                              description="See how a sentence comes out in any app. Ctrl+T opens "
                                                          "this anywhere.")
        self.try_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.try_group.add(self.try_holder)

        self.said = Group("Sounds like", "How your words get misheard. Rewritten to your spelling before the "
                                         "model sees the text.")
        self.said_term = Adw.EntryRow(use_markup=False, title="Spelled, e.g. kuwai")
        self.said_heard = Adw.EntryRow(use_markup=False, title="Sounds like, e.g. kawaii, kowai")
        self.said_heard.connect("entry-activated", lambda *_: self._save_said())
        said_save = text_row()
        said_save.add_suffix(button("Add", style="suggested-action", on=self._save_said))
        self.said_form = group()
        for r in (self.said_term, self.said_heard, said_save):
            self.said_form.add(r)

        self.snip = Group("Snippets", "Say the trigger alone and the text is typed instead.")
        self.snip_trig = Adw.EntryRow(use_markup=False, title="Trigger, e.g. my email")
        self.snip_body = Adw.EntryRow(use_markup=False, title="Text (\\n for a new line)")
        self.snip_body.connect("entry-activated", lambda *_: self._save_snippet())
        save = text_row()
        save.add_suffix(button("Save snippet", style="suggested-action", on=self._save_snippet))
        self.snip_form = group()
        for r in (self.snip_trig, self.snip_body, save):
            self.snip_form.add(r)

    def _ensure_family(self, fam: str) -> None:
        if fam in self.fam_groups:
            return
        g = group(title=styles.FAMILY_LABELS.get(fam, fam.title()),
                                 description=DESCRIPTIONS.get(fam, "Your own style."))
        wrap = Adw.WrapBox(child_spacing=6, line_spacing=6, margin_top=6, margin_bottom=6)
        holder = Gtk.ListBoxRow(activatable=False, selectable=False)
        holder.set_child(Gtk.Box(margin_top=6, margin_bottom=6, margin_start=12, margin_end=12))
        holder.get_child().append(wrap)
        entry = Adw.EntryRow(use_markup=False, title="Add an app class, a site, or a person", show_apply_button=True)
        kind = Adw.ComboRow(use_markup=False, title="Kind", model=Gtk.StringList.new([k[1] for k in KIND_LABELS]))
        entry.connect("apply", lambda e, f=fam, k=kind: self._add(f, KIND_LABELS[k.get_selected()][0], e))
        g.add(holder)
        g.add(entry)
        g.add(kind)
        self.fam_groups[fam] = (g, wrap, entry, kind)
        self.families_built.append(fam)

    def refresh(self) -> None:
        cfg = styles.read()
        table = styles.chips(cfg)
        for g in list(self.page_groups()):
            self.page.remove(g)
        for fam in table:
            self._ensure_family(fam)
        for fam in self.families_built:
            g, wrap, _e, _k = self.fam_groups[fam]
            clear(wrap)
            vals = table.get(fam, {})
            n = 0
            for kind, kind_lbl in KIND_LABELS:
                for v in vals.get(kind, []):
                    wrap.append(self._chip(fam, kind, kind_lbl, v))
                    n += 1
            if not n:
                wrap.append(label("Nothing yet: Shuush picks this style on its own.", "caption", dim=True))
            self.page.add(g)
        self.page.add(self.suggest.group)
        self._render_suggestions(cfg)
        clear(self.try_holder)
        self.try_holder.append(TryPanel(self.win, compact=True))
        self.page.add(self.try_group)
        self.page.add(self.said.group)
        self.page.add(self.said_form)
        self._render_said()
        self.page.add(self.snip.group)
        self.page.add(self.snip_form)
        self._render_snippets()

    def page_groups(self):
        for g in [x[0] for x in self.fam_groups.values()] + [self.suggest.group, self.try_group,
                                                              self.said.group, self.said_form,
                                                              self.snip.group, self.snip_form]:
            if g.get_parent() is not None:
                yield g

    def _chip(self, fam: str, kind: str, kind_lbl: str, value: str) -> Gtk.Widget:
        chip = Gtk.Box(spacing=2)
        chip.add_css_class("chip")
        chip.append(label(value, "caption", ellipsize=True))
        chip.set_tooltip_text(f"{kind_lbl}: {value}")
        rm = button(icon="window-close-symbolic", style="flat circular", tooltip=f"Remove {value}",
                    on=lambda: self._remove(fam, kind, value))
        rm.set_size_request(20, 20)
        chip.append(rm)
        return chip

    def _add(self, fam: str, kind: str, entry: Adw.EntryRow) -> None:
        v = entry.get_text().strip()
        if not v:
            return
        if styles.add_chip(fam, kind, v):
            entry.set_text("")
            self.win.toast(f"{v} → {styles.FAMILY_LABELS.get(fam, fam)}", lambda: styles.remove_chip(fam, kind, v))
            self.refresh()
        else:
            self.win.toast(f"{v} is already there")

    def _remove(self, fam: str, kind: str, v: str) -> None:
        if styles.remove_chip(fam, kind, v):
            self.win.toast(f"Removed {v}", lambda: styles.add_chip(fam, kind, v))
            self.refresh()

    def _render_suggestions(self, cfg: dict) -> None:
        rows = []
        for s in styles.suggestions(self.win.history, cfg):
            cls, fam = s["app_class"], s["family"]
            row = text_row(title=takes.app_name({"app_class": cls}),
                                subtitle=f"{cls} · {s['count']} takes · formats as "
                                         f"{styles.FAMILY_LABELS.get(fam, fam)} now")
            menu = Gtk.DropDown.new_from_strings([styles.FAMILY_LABELS[f] for f in styles.FAMILIES])
            if fam in styles.FAMILIES:
                menu.set_selected(styles.FAMILIES.index(fam))
            menu.set_valign(Gtk.Align.CENTER)
            row.add_suffix(menu)
            row.add_suffix(button("Pin", style="flat", tooltip="Always format this app this way",
                                  on=lambda c=cls, m=menu: self._pin(c, styles.FAMILIES[m.get_selected()])))
            rows.append(row)
        self.suggest.set_rows(rows or [text_row(title="Every app you dictate into has a rule")])

    def _pin(self, cls: str, fam: str) -> None:
        if styles.add_chip(fam, "apps", cls):
            self.win.toast(f"{cls} → {styles.FAMILY_LABELS[fam]}", lambda: styles.remove_chip(fam, "apps", cls))
            self.refresh()

    def _render_said(self) -> None:
        rows = []
        for term, phrases in store.read_sounds_like():
            row = text_row(title=term, subtitle=", ".join(phrases))
            row.set_subtitle_lines(1)
            row.add_suffix(button(icon="user-trash-symbolic", style="flat", tooltip="Delete",
                                  on=lambda t=term: self._del_said(t)))
            rows.append(row)
        self.said.set_rows(rows or [text_row(title="Nothing yet")])

    def _save_said(self) -> None:
        term = self.said_term.get_text().strip()
        added, refused = store.add_sounds_like(term, self.said_heard.get_text())
        if added:
            self.said_term.set_text("")
            self.said_heard.set_text("")
            self._render_said()
            self.win.toast(f"{', '.join(added)} → {term}",
                           lambda: [store.remove_sounds_like(term, ph) for ph in added])
        elif refused:
            ph, why = refused[0]
            self.win.toast(f"Not added: {ph or term} ({why})")
        else:
            self.win.toast("Type the spelling and what it sounds like")

    def _del_said(self, term: str) -> None:
        gone = store.remove_sounds_like(term)
        if gone:
            self._render_said()
            self.win.toast(f"Deleted “{term}”", lambda: store.add_sounds_like(term, ", ".join(gone)))

    def _render_snippets(self) -> None:
        rows = []
        for trig, body in store.read_snippets_raw():
            row = text_row(title=trig, subtitle=body.replace("\n", " ↵ "))
            row.set_subtitle_lines(1)
            row.add_suffix(button(icon="document-edit-symbolic", style="flat", tooltip="Edit",
                                  on=lambda t=trig, b=body: (self.snip_trig.set_text(t),
                                                             self.snip_body.set_text(b.replace("\n", "\\n")))))
            row.add_suffix(button(icon="user-trash-symbolic", style="flat", tooltip="Delete",
                                  on=lambda t=trig: self._del_snippet(t)))
            rows.append(row)
        self.snip.set_rows(rows or [text_row(title="No snippets yet")])

    def _save_snippet(self) -> None:
        trig = self.snip_trig.get_text().strip()
        body = self.snip_body.get_text().replace("\\n", "\n").strip()
        if store.save_snippet(trig, body):
            self.snip_trig.set_text("")
            self.snip_body.set_text("")
            self._render_snippets()
            self.win.toast(f"Saved “{trig}”", lambda: store.delete_snippet(trig))
        else:
            self.win.toast("A snippet needs a trigger and its text")

    def _del_snippet(self, trig: str) -> None:
        old = store.delete_snippet(trig)
        if old is not None:
            self._render_snippets()
            self.win.toast(f"Deleted “{trig}”", lambda: store.save_snippet(trig, old))
