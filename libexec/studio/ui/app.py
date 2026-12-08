"""The application: one window, the system's light or dark style, the
desktop's accent, and nothing else in CSS."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from .. import APP_ID, paths, theme  # noqa: E402


class StudioApp(Adw.Application):
    def __init__(self, initial: str = "today") -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.initial = initial
        self.css = Gtk.CssProvider()
        self._palette_monitor = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.DEFAULT)
        self._load_css()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        try:
            m = Gio.File.new_for_path(str(paths.palette_json())).monitor_file(Gio.FileMonitorFlags.NONE, None)
            m.connect("changed", lambda *_: self._load_css())
            self._palette_monitor = m
        except Exception:  # noqa: BLE001 - no palette folder: the system accent stays
            pass

    def _load_css(self) -> None:
        self.css.load_from_string(theme.css())

    def do_activate(self) -> None:
        from .window import StudioWindow
        win = self.props.active_window
        if win is None:
            win = StudioWindow(self, initial=self.initial)
        else:
            win.reload()
            if self.initial:
                win.goto(self.initial)
        win.present()
