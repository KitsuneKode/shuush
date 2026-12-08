"""Try: type or pick a take, choose where it goes, and watch each stage.
The model step stays off until you press one of its two buttons."""
from __future__ import annotations

import html

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .. import styles, takes, trypipe  # noqa: E402
from .common import badge, button, clear, label, run_bg  # noqa: E402

ANYWHERE = "Any app"


class TryPanel(Gtk.Box):
    def __init__(self, win, text: str = "", app_class: str = "", compact: bool = False) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.win = win
        self._gen = 0
        recent = [d for d in win.history[:30] if d.get("raw")]
        self.recent = recent
        classes: list[str] = []
        for d in win.history:
            c = str(d.get("app_class") or "")
            if c and c not in classes:
                classes.append(c)
            if len(classes) >= 15:
                break
        if app_class and app_class not in classes:
            classes.insert(0, app_class)
        self.classes = [""] + classes

        if recent and not compact:
            pick = Gtk.DropDown.new_from_strings(
                ["Type your own"] + [f"{(d.get('ts') or '')[11:16]}  {(d.get('raw') or '')[:60]}" for d in recent])
            pick.set_tooltip_text("Start from a recent take")
            pick.connect("notify::selected", self._on_pick)
            self.append(pick)

        self.input = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                  left_margin=10, right_margin=10, accepts_tab=False)
        self.input.add_css_class("t-body")
        self.input.add_css_class("card")
        self.input.set_size_request(-1, 72 if compact else 96)
        self.input.get_buffer().set_text(text)
        self._typing_id = 0
        self.input.get_buffer().connect("changed", lambda *_: self._soon())
        self.append(self.input)

        dest = Gtk.Box(spacing=8)
        dest.append(label("Typed into", "caption", dim=True))
        self.dest = Gtk.DropDown.new_from_strings([ANYWHERE] + [takes.app_name({"app_class": c}) for c in classes])
        if app_class:
            self.dest.set_selected(self.classes.index(app_class))
        self.dest.connect("notify::selected", lambda *_: self.run())
        dest.append(self.dest)
        self.style_lbl = label("", "caption", dim=True)
        self.style_lbl.set_hexpand(True)
        dest.append(self.style_lbl)
        self.append(dest)

        acts = Gtk.Box(spacing=8)
        self.local_btn = button("Run local model", tooltip="Your Ollama model on this computer", on=self._local)
        self.cloud_btn = button("Run cloud model",
                                tooltip="Your whole provider chain. This spends a call from your free tier.",
                                on=self._cloud)
        acts.append(self.local_btn)
        acts.append(self.cloud_btn)
        acts.append(label("Model step is off until you run one", "caption", dim=True))
        self.append(acts)

        self.badges = Gtk.Box(spacing=12)
        self.append(self.badges)
        self.stages = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.stages.add_css_class("boxed-list")
        self.append(self.stages)
        self.run()

    def _soon(self) -> None:
        if self._typing_id:
            GLib.source_remove(self._typing_id)

        def fire() -> bool:
            self._typing_id = 0
            self.run()
            return False
        self._typing_id = GLib.timeout_add(180, fire)

    def _text(self) -> str:
        buf = self.input.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()

    def _cls(self) -> str:
        i = self.dest.get_selected()
        return self.classes[i] if 0 <= i < len(self.classes) else ""

    def _on_pick(self, dd, _p) -> None:
        i = dd.get_selected()
        if i <= 0:
            return
        d = self.recent[i - 1]
        cls = str(d.get("app_class") or "")
        if cls in self.classes:
            self.dest.set_selected(self.classes.index(cls))
        self.input.get_buffer().set_text(d.get("raw") or "")

    def run(self, model=None, what: str = "") -> None:
        text = self._text()
        self._gen += 1
        gen = self._gen
        if not text:
            clear(self.badges)
            clear(self.stages)
            self.style_lbl.set_text("")
            return
        cls = self._cls()
        if model is None:
            self._show(trypipe.run(text, app_class=cls))
            return
        self.local_btn.set_sensitive(False)
        self.cloud_btn.set_sensitive(False)

        def done(res) -> None:
            self.local_btn.set_sensitive(True)
            self.cloud_btn.set_sensitive(True)
            if gen != self._gen:
                return
            if isinstance(res, Exception):
                self.win.toast(f"The {what} didn't answer")
                self._show(trypipe.run(text, app_class=cls))
                return
            self._show(res)
        run_bg(lambda: trypipe.run(text, app_class=cls, model=model), done)

    def _local(self) -> None:
        try:
            self.run(trypipe.local_model(), "local model")
        except ValueError as exc:
            self.win.toast(str(exc))

    def _cloud(self) -> None:
        self.run(trypipe.cloud_model(), "cloud chain")

    def _show(self, res: dict) -> None:
        self.style_lbl.set_text(f"formats as {styles.FAMILY_LABELS.get(res['style'], res['style'])}")
        clear(self.badges)
        for inv in res["invariants"]:
            self.badges.append(badge(inv["label"], "success" if inv["ok"] else "error"))
        clear(self.stages)
        prev = None
        for i, st in enumerate(res["stages"]):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8, margin_bottom=8,
                          margin_start=12, margin_end=12)
            top = Gtk.Box(spacing=8)
            top.append(label(f"{i + 1}. {st['label']}", "caption", dim=True))
            if st["skipped"]:
                top.append(badge("off", "neutral"))
            elif i and st["changed"]:
                top.append(badge("changed", "accent"))
            elif i:
                top.append(badge("same", "neutral"))
            row.append(top)
            body = label("", "body", wrap=True, selectable=True)
            if prev is not None and st["changed"]:
                body.set_markup(takes.diff_markup(prev, st["text"]))
            else:
                body.set_markup(html.escape(st["text"]))
            if st["skipped"]:
                body.add_css_class("dim-label")
            row.append(body)
            if st["note"]:
                row.append(label(st["note"], "caption", dim=True, wrap=True))
            self.stages.append(row)
            if not st["skipped"]:
                prev = st["text"]


class TryDialog(Adw.Dialog):
    def __init__(self, win, text: str = "", app_class: str = "") -> None:
        super().__init__(title="Try the pipeline", content_width=640, content_height=560)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.panel = TryPanel(win, text=text, app_class=app_class)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12, margin_bottom=24,
                      margin_start=16, margin_end=16)
        box.append(self.panel)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True))
        self.set_child(view)
        self.set_focus(self.panel.input)
