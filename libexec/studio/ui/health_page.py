"""Health: did takes land (every started take counted), where the time
goes, the cleanup providers and their failover order, the microphone,
and the speech engine."""
from __future__ import annotations

import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

import shuush_providers as pool  # noqa: E402

from .. import health, providers, store, timing  # noqa: E402
from .common import badge, button, label, Page, text_row, run_bg  # noqa: E402
from .teach_page import Group  # noqa: E402

LIBEXEC = Path(__file__).resolve().parents[2]
STATE_VARIANT = {"ready": "success", "no key": "neutral", "resting": "warning", "busy": "warning"}


class HealthPage(Page):
    key, title, icon = "health", "Health", "network-cellular-signal-excellent-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.page = Adw.PreferencesPage()
        self.widget = self.page
        self.rel = Group("Did it land?")
        self.lat = Group("Where the time goes", "Key release to typed, last 7 days.")
        self.pool = Group("Cleanup providers", "Tried from the top; one that is out is skipped until it's back.")
        ph = Gtk.Box(spacing=6)
        ph.append(button("Check quotas", style="flat", tooltip="Ask the providers that can say so", on=self._quotas))
        self.add_menu = Gtk.MenuButton(label="Add", tooltip_text="Add a provider to the chain")
        self.add_menu.add_css_class("flat")
        ph.append(self.add_menu)
        self.pool.group.set_header_suffix(ph)
        self.offline = Adw.SwitchRow(use_markup=False, title="Local only", subtitle="Never call a cloud provider")
        self.offline.connect("notify::active", self._on_offline)
        self.mic = Group("Microphone")
        self.engine = Group("Speech engine")
        for g in (self.rel.group, self.lat.group, self.pool.group, self.mic.group, self.engine.group):
            self.page.add(g)
        self._syncing = False

    def refresh(self) -> None:
        self._render_reliability()
        self._render_latency()
        self._render_pool()
        self._render_mic()
        self._render_engine()

    # ── reliability ─────────────────────────────────────────────────────
    def _render_reliability(self) -> None:
        week, day = health.report(7.0), health.report(1.0)
        self.rel.group.set_description(GLib.markup_escape_text(health.sentence(week) + " (7 days)"))
        t = week.get("totals") or {}
        rows = []
        for key, one, many in (("delivered", "landed", "landed"),) + health.PHRASES:
            n = int(t.get(key) or 0)
            if not n:
                continue
            row = text_row(title=(one if n == 1 else many).capitalize())
            row.add_suffix(label(str(n), "body", num=True))
            rows.append(row)
        if week.get("failure_rate_pct") is not None:
            r = text_row(title="Words at risk", subtitle="Failed, silent mic, daemon died, or no receipt")
            r.add_suffix(label(f"{week['failure_rate_pct']:g}%", "body", num=True))
            rows.append(r)
        r = text_row(title="Last 24 hours", subtitle=health.sentence(day))
        rows.append(r)
        self.rel.set_rows(rows)

    # ── latency ─────────────────────────────────────────────────────────
    def _render_latency(self) -> None:
        agg = timing.week(self.win.history)["latency"]
        rows = []
        e2e = text_row(title="End to end", subtitle=f"{agg['n']} timed takes")
        e2e.add_suffix(label(f"{agg['p50'] or '—'} / {agg['p90'] or '—'} ms", "heading", num=True))
        rows.append(e2e)
        for s in agg["stages"]:
            if not s["n"]:
                continue
            row = text_row(title=s["label"], subtitle="p50 / p90")
            row.add_suffix(label(f"{s['p50']} / {s['p90']} ms", "body", num=True))
            rows.append(row)
        self.lat.set_rows(rows)

    # ── provider pool ───────────────────────────────────────────────────
    def _render_pool(self) -> None:
        order = providers.order()
        keys = store.configured_secret_keys()
        status = {r["id"]: r for r in pool.status(order)} if hasattr(pool, "status") else {}
        rows: list[Gtk.Widget] = []
        issue = health.provider_issue(order)
        if issue:
            warn = text_row(title=issue)
            warn.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
            rows.append(warn)
        self._syncing = True
        self.offline.set_active(order == ["local"] or providers.is_offline())
        self._syncing = False
        rows.append(self.offline)
        for i, pid in enumerate(order):
            p = providers.BY_ID[pid]
            st = status.get(pid, {})
            facts = [p["model"]]
            if st.get("reset"):
                facts.append(f"back {st['reset']}")
            if st.get("left"):
                facts.append(st["left"])
            if st.get("live_calls"):
                facts.append(f"{st['p50_ms']} ms typical")
            row = text_row(title=f"{i + 1}. {p['label']}", subtitle=" · ".join(facts))
            row.set_subtitle_lines(2)
            state = st.get("state") or ("ready" if providers.ready(pid, keys) else "no key")
            row.add_suffix(badge(state.capitalize() if i else f"Primary · {state}",
                                 STATE_VARIANT.get(state, "error")))
            up = button(icon="go-up-symbolic", style="flat", tooltip="Earlier",
                        on=lambda x=pid, t=i - 1: self._save(providers.moved(providers.order(), x, t),
                                                            f"Moved {providers.BY_ID[x]['label']} up"))
            up.set_sensitive(i > 0)
            dn = button(icon="go-down-symbolic", style="flat", tooltip="Later",
                        on=lambda x=pid, t=i + 1: self._save(providers.moved(providers.order(), x, t),
                                                            f"Moved {providers.BY_ID[x]['label']} down"))
            dn.set_sensitive(i < len(order) - 1)
            rm = button(icon="list-remove-symbolic", style="flat", tooltip="Remove from the chain",
                        on=lambda x=pid: self._toggle(x))
            rm.set_sensitive(len(order) > 1)
            for w in (up, dn, rm):
                row.add_suffix(w)
            if st.get("signup") and state in ("no key", "key refused", "no credit"):
                link = Gtk.LinkButton(uri=st["signup"], label="Get a key", valign=Gtk.Align.CENTER)
                row.add_suffix(link)
            rows.append(row)
        self.pool.set_rows(rows)

        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6)
        for p in providers.PROVIDERS:
            if p["id"] in order:
                continue
            b = button(f"{p['label']} · {p['model']}" + ("" if providers.ready(p["id"], keys) else " (no key)"),
                       style="flat", on=lambda x=p["id"]: (pop.popdown(), self._toggle(x)))
            box.append(b)
        if box.get_first_child() is None:
            box.append(label("Every provider is in the chain", "caption", dim=True))
        pop.set_child(box)
        self.add_menu.set_popover(pop)

    def _save(self, new: list[str], msg: str) -> None:
        if new == providers.order():
            return
        old = providers.save(new)
        self._render_pool()
        self.win.toast(msg, lambda: providers.save(old))

    def _toggle(self, pid: str) -> None:
        new = providers.toggled(providers.order(), pid)
        if new is None:
            self.win.toast("Keep at least one provider")
            return
        added = pid in new
        self._save(new, f"{'Added' if added else 'Removed'} {providers.BY_ID[pid]['label']}")

    def _on_offline(self, row, _p) -> None:
        if self._syncing:
            return
        on = row.get_active()
        self._save(providers.offline(on), "Cleanup is local only" if on else "Cloud providers are back")

    def _quotas(self) -> None:
        def done(_r) -> None:
            self._render_pool()
            self.win.toast("Quotas checked")
        run_bg(pool.refresh, done)

    # ── microphone & engine ─────────────────────────────────────────────
    def _render_mic(self) -> None:
        row = text_row(title="Checking…")
        open_btn = button("Sound settings", style="flat",
                          on=lambda: subprocess.Popen(["python3", "-I", str(LIBEXEC / "shuush_mic.py"), "--open"],
                                                      start_new_session=True))
        row.add_suffix(open_btn)
        self.mic.set_rows([row])

        def done(doc) -> None:
            doc = doc if isinstance(doc, dict) else {}
            if not doc:
                row.set_title("Couldn't read PipeWire")
                return
            row.set_title(doc.get("source") or "Default input")
            row.set_subtitle("Reaches dictation" if doc.get("ok") else health.mic_issue(doc))
            row.add_prefix(badge("OK" if doc.get("ok") else "Check", "success" if doc.get("ok") else "error"))
        run_bg(health.mic_status, done)

    def _render_engine(self) -> None:
        running, st = store.daemon_status()
        engine = store.read_toml_str("", "engine", "whisper")
        model = store.read_toml_str(engine, "model", "") or "default"
        backend = store.engine_backend() or "unknown"
        rows = []
        d = text_row(title="Daemon", subtitle=st)
        d.add_prefix(badge("Running" if running else "Stopped", "success" if running else "error"))
        d.add_suffix(button("Restart", style="flat", tooltip="Restart voxtype.service", on=self._restart))
        rows.append(d)
        rows.append(text_row(title="Engine", subtitle=f"{engine} · {Path(model).name}"))
        b = text_row(title="Runs on", subtitle=backend)
        gi_ = health.gpu_issue()
        if gi_:
            b.add_prefix(badge("CPU fallback", "warning"))
            b.set_subtitle(gi_)
        engine_sh = LIBEXEC / "voxtype-engine.sh"
        if engine_sh.exists():
            b.add_suffix(button("GPU", style="flat", on=lambda: self._engine("fork")))
            b.add_suffix(button("CPU", style="flat", on=lambda: self._engine("fork-cpu")))
        rows.append(b)
        self.engine.set_rows(rows)

    def _restart(self) -> None:
        try:
            subprocess.Popen(["systemctl", "--user", "restart", "voxtype.service"])
            self.win.toast("Restarting voxtype…")
        except OSError:
            self.win.toast("Couldn't restart voxtype")
        GLib.timeout_add(1500, lambda: (self._render_engine(), False)[1])

    def _engine(self, mode: str) -> None:
        subprocess.Popen([str(LIBEXEC / "voxtype-engine.sh"), mode], start_new_session=True)
        self.win.toast("Switching the speech engine…")
        GLib.timeout_add(2500, lambda: (self._render_engine(), False)[1])
