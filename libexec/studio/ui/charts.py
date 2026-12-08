"""Two drawn things: the stacked stage bar and one take's waterfall. Both
draw in the theme's own ink (light and dark), and both carry their numbers
as text beside them, so nothing depends on telling shades apart."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from .common import clear, label

ALPHAS = (0.85, 0.55, 0.35, 0.7, 0.45, 0.25)


def _ink(widget: Gtk.Widget):
    c = widget.get_color()
    return c.red, c.green, c.blue


def _round_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -1.5708, 0)
    cr.arc(x + w - r, y + h - r, r, 0, 1.5708)
    cr.arc(x + r, y + h - r, r, 1.5708, 3.1416)
    cr.arc(x + r, y + r, r, 3.1416, 4.7124)
    cr.close_path()


class StageBar(Gtk.Box):
    """A bar split by each stage's share of the median, with a legend that
    names every stage, in order, with its milliseconds."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.parts: list[tuple[str, str, float, int]] = []
        self.area = Gtk.DrawingArea(content_height=10, hexpand=True)
        self.area.set_draw_func(self._draw)
        self.legend = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=16, row_spacing=4,
                                  min_children_per_line=2, max_children_per_line=6)
        self.append(self.area)
        self.append(self.legend)

    def set_parts(self, parts: list[tuple[str, str, float, int]]) -> None:
        """(key, label, fraction, ms) in pipeline order."""
        self.parts = parts
        clear(self.legend)
        for i, (_k, lbl, _f, ms) in enumerate(parts):
            row = Gtk.Box(spacing=6)
            sw = Gtk.DrawingArea(content_width=10, content_height=10, valign=Gtk.Align.CENTER)
            sw.set_draw_func(lambda a, cr, w, h, i=i: self._swatch(a, cr, w, h, i))
            row.append(sw)
            row.append(label(f"{i + 1}. {lbl}", "caption", dim=True))
            row.append(label(f"{ms} ms", "caption", num=True))
            self.legend.append(row)
        self.area.queue_draw()
        self.set_tooltip_text(" → ".join(f"{p[1]} {p[3]} ms" for p in parts))

    def _swatch(self, area, cr, w, h, i) -> None:
        r, g, b = _ink(area)
        cr.set_source_rgba(r, g, b, ALPHAS[i % len(ALPHAS)])
        _round_rect(cr, 0, 0, w, h, 2)
        cr.fill()

    def _draw(self, area, cr, w: int, h: int) -> None:
        r, g, b = _ink(area)
        if not self.parts:
            cr.set_source_rgba(r, g, b, 0.08)
            _round_rect(cr, 0, 0, w, h, h / 2)
            cr.fill()
            return
        x, gap = 0.0, 2.0
        n = len(self.parts)
        usable = w - gap * (n - 1)
        for i, (_k, _l, frac, _ms) in enumerate(self.parts):
            seg = max(2.0, usable * frac)
            cr.set_source_rgba(r, g, b, ALPHAS[i % len(ALPHAS)])
            _round_rect(cr, x, 0, min(seg, w - x), h, 3)
            cr.fill()
            x += seg + gap


class Waterfall(Gtk.Grid):
    """One take: every event it reached, when, and the stage before it."""

    def __init__(self) -> None:
        super().__init__(column_spacing=10, row_spacing=6)

    def set_rows(self, rows: list[dict]) -> None:
        clear(self)
        if not rows:
            self.attach(label("This take kept no timing.", "caption", dim=True), 0, 0, 3, 1)
            return
        total = max(1, rows[-1]["at_ms"])
        for i, r in enumerate(rows):
            self.attach(label(r["label"], "caption"), 0, i, 1, 1)
            bar = Gtk.DrawingArea(content_height=8, hexpand=True, valign=Gtk.Align.CENTER)
            start = (r["at_ms"] - r["dur_ms"]) / total
            width = r["dur_ms"] / total
            bar.set_draw_func(lambda a, cr, w, h, s=start, wd=width: self._bar(a, cr, w, h, s, wd))
            self.attach(bar, 1, i, 1, 1)
            txt = f"+{r['dur_ms']} ms" if i else "0 ms"
            self.attach(label(txt, "caption", num=True, xalign=1.0), 2, i, 1, 1)

    @staticmethod
    def _bar(area, cr, w, h, start: float, width: float) -> None:
        r, g, b = _ink(area)
        cr.set_source_rgba(r, g, b, 0.08)
        _round_rect(cr, 0, 0, w, h, h / 2)
        cr.fill()
        cr.set_source_rgba(r, g, b, 0.75)
        _round_rect(cr, w * start, 0, max(3.0, w * width), h, h / 2)
        cr.fill()
