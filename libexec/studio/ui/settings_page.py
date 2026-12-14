"""Settings: what Shuush may read, how audio and output behave, how long
cleanup may take, and the provider keys (kept in secrets.env, mode 0600)."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .. import providers, store  # noqa: E402
from .common import badge, button, group, Page, text_row, set_badge  # noqa: E402

CONTEXT = (
    ("PP_APP_CONTEXT", "App and window title", "Names from the window you dictate into"),
    ("PP_SCREEN_CONTEXT", "Screen, draft and selection", "Visible text, the field you type in, highlighted text"),
    ("PP_CLIPBOARD_CONTEXT", "Fresh clipboard", "Text copied in the last 15 seconds"),
    ("PP_PRIVATE_GUARD", "Privacy guard", "Never send password fields or sign-in pages to a model"),
    ("PP_AUTO_LEARN", "Learn on its own", "Mishearings seen twice or more, when it's sure"),
    ("PP_WATCH_EDITS", "Learn from your fixes", "Names you correct by hand after a take"),
    ("PP_SMART_JOIN", "Smart join", "Continue back-to-back takes in the same field"),
    ("PP_SPOKEN_SEND", "Say “send” to send", "Ending with “Send.” presses Enter after typing"),
    ("PP_KEEP_ON_CLIPBOARD", "Keep dictation on the clipboard", "Off: your clipboard is left alone"),
)
AUDIO = (
    ("audio", "pause_media", "Pause media while recording", ""),
    ("audio", "duck_media", "Lower media volume while recording", ""),
    ("audio.feedback", "enabled", "Start and stop sounds", ""),
    ("vad", "enabled", "Drop takes with no speech", "Voice activity detection"),
    ("text", "spoken_punctuation", "Spoken punctuation", "“period”, “comma”, “question mark”"),
    ("text", "filter_filler_words", "Drop filler words", "um, uh, before cleanup"),
    ("output.post_process", "streaming", "Type sentence by sentence", "The first sentence types while the rest cleans"),
    ("output", "shift_enter_newlines", "Shift+Enter for new lines", "Enter won't send in chat apps"),
)
# Off unless turned on (every CONTEXT flag is on unless turned off).
OUTPUT_ENV = (
    ("PP_SOUND_CLIPS", "Sound clips", "Sounds you make while dictating (a growl, “bonk”) become clips beside the text"),
)
ENV_DEFAULTS = {"PP_SOUND_CLIPS": "0"}
BUDGETS = ((3500, "Fast · 3.5 s"), (6000, "Balanced · 6 s"), (9000, "Patient · 9 s"))
STREAMS = ((0, "Always"), (35, "Above 35 words"), (60, "Above 60 words"))
POSITIONS = (("bottom-center", "Bottom"), ("top-center", "Top"), ("bottom-right", "Corner"))


class SettingsPage(Page):
    key, title, icon = "settings", "Settings", "emblem-system-symbolic"

    def __init__(self, win) -> None:
        super().__init__(win)
        self.page = Adw.PreferencesPage()
        self.widget = self.page
        self._sync = False
        self.env_rows: dict[str, Adw.SwitchRow] = {}
        self.toml_rows: dict[tuple[str, str], Adw.SwitchRow] = {}

        ctx = group(title="Context and privacy",
                                   description="What cleanup may read to get names right.")
        for key, title, sub in CONTEXT:
            row = Adw.SwitchRow(use_markup=False, title=title, subtitle=sub)
            row.connect("notify::active", self._env_changed, key)
            ctx.add(row)
            self.env_rows[key] = row
        self.page.add(ctx)

        cl = group(title="Cleanup")
        self.budget = Adw.ComboRow(use_markup=False, title="Time limit", subtitle="After this, the heard words are typed",
                                   model=Gtk.StringList.new([b[1] for b in BUDGETS]))
        self.budget.connect("notify::selected", self._budget)
        self.stream = Adw.ComboRow(use_markup=False, title="Type while cleaning", model=Gtk.StringList.new([s[1] for s in STREAMS]))
        self.stream.connect("notify::selected", self._stream)
        self.local_model = Adw.EntryRow(use_markup=False, title="Local model (Ollama)", show_apply_button=True)
        self.local_model.connect("apply", self._local_model)
        for r in (self.budget, self.stream, self.local_model):
            cl.add(r)
        for key, title, sub in OUTPUT_ENV:
            row = Adw.SwitchRow(use_markup=False, title=title, subtitle=sub)
            row.connect("notify::active", self._env_changed, key)
            cl.add(row)
            self.env_rows[key] = row
        self.page.add(cl)

        au = group(title="Audio and output",
                                  description="voxtype's own settings; restart the daemon to apply.")
        for sec, key, title, sub in AUDIO:
            row = Adw.SwitchRow(use_markup=False, title=title, subtitle=sub)
            row.connect("notify::active", self._toml_changed, (sec, key))
            au.add(row)
            self.toml_rows[(sec, key)] = row
        self.osd = Adw.ComboRow(use_markup=False, title="Pill position", model=Gtk.StringList.new([p[1] for p in POSITIONS]))
        self.osd.connect("notify::selected", self._osd)
        au.add(self.osd)
        self.page.add(au)

        self.keys = group(title="Provider keys",
                                         description="Saved in ~/.config/voxtype/secrets.env, readable by you only.")
        self.key_rows: dict[str, tuple[Adw.PasswordEntryRow, Gtk.Label]] = {}
        for p in providers.PROVIDERS:
            if not p["secret"] or p["secret"] in self.key_rows:
                continue
            row = Adw.PasswordEntryRow(use_markup=False, title=f"{p['label']} ({p['secret']})", show_apply_button=True)
            state = badge("Missing", "neutral")
            row.add_suffix(state)
            row.connect("apply", self._save_key, p["secret"])
            self.keys.add(row)
            self.key_rows[p["secret"]] = (row, state)
        self.page.add(self.keys)

        tools = group(title="More")
        tui = text_row(title="voxtype's own configurator", subtitle="Opens in a terminal")
        tui.add_suffix(button("Open", style="flat", on=self._tui))
        tools.add(tui)
        self.page.add(tools)

    def refresh(self) -> None:
        self._sync = True
        try:
            for key, row in self.env_rows.items():
                row.set_active(store.read_env_flag(key, ENV_DEFAULTS.get(key, "1")) == "1")
            for (sec, key), row in self.toml_rows.items():
                row.set_active(store.read_toml_bool(sec, key, False))
            b = int(store.read_env_flag("PP_BUDGET_MS", "6000") or 6000)
            self.budget.set_selected(min(range(len(BUDGETS)), key=lambda i: abs(BUDGETS[i][0] - b)))
            s = int(store.read_env_flag("PP_STREAM_MIN_WORDS", "60") or 60)
            self.stream.set_selected(min(range(len(STREAMS)), key=lambda i: abs(STREAMS[i][0] - s)))
            self.local_model.set_text(store.read_env_flag("PP_LOCAL_MODEL", "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"))
            pos = store.read_toml_str("osd", "position", "bottom-center")
            keys = [p[0] for p in POSITIONS]
            self.osd.set_selected(keys.index(pos) if pos in keys else 0)
            have = store.configured_secret_keys()
            for sec, (_row, st) in self.key_rows.items():
                set_badge(st, "Saved" if sec in have else "Missing", "success" if sec in have else "neutral")
        finally:
            self._sync = False

    def _env_changed(self, row, _p, key: str) -> None:
        if self._sync:
            return
        on = row.get_active()
        old = store.read_env_flag(key, ENV_DEFAULTS.get(key, "1"))
        store.write_env_flag(key, "1" if on else "0")
        self.win.toast(f"{row.get_title()}: {'on' if on else 'off'}", lambda: store.write_env_flag(key, old))

    def _toml_changed(self, row, _p, sec_key: tuple[str, str]) -> None:
        if self._sync:
            return
        sec, key = sec_key
        on = row.get_active()
        if store.write_toml_bool(sec, key, on):
            self.win.toast(f"{row.get_title()}: {'on' if on else 'off'} (restart the daemon to apply)",
                           lambda: store.write_toml_bool(sec, key, not on))
        else:
            self.win.toast("voxtype's config.toml wasn't found")

    def _budget(self, row, _p) -> None:
        if not self._sync:
            store.write_env_flag("PP_BUDGET_MS", str(BUDGETS[row.get_selected()][0]))
            self.win.toast(f"Cleanup time limit: {BUDGETS[row.get_selected()][1]}")

    def _stream(self, row, _p) -> None:
        if not self._sync:
            store.write_env_flag("PP_STREAM_MIN_WORDS", str(STREAMS[row.get_selected()][0]))
            self.win.toast(f"Type while cleaning: {STREAMS[row.get_selected()][1].lower()}")

    def _local_model(self, row) -> None:
        m = row.get_text().strip()
        if m:
            store.write_env_flag("PP_LOCAL_MODEL", m, quoted=True)
            self.win.toast(f"Local model: {m}")

    def _osd(self, row, _p) -> None:
        if not self._sync and store.write_toml_str("osd", "position", POSITIONS[row.get_selected()][0]):
            self.win.toast(f"Pill position: {POSITIONS[row.get_selected()][1]} (restart the daemon to apply)")

    def _save_key(self, row, secret: str) -> None:
        val = row.get_text().strip()
        if not val:
            return
        store.write_secret_key(secret, val)
        row.set_text("")
        self.refresh()
        self.win.mark_stale("health")
        self.win.toast(f"Saved {secret}")

    def _tui(self) -> None:
        import subprocess
        from pathlib import Path
        exe = Path("/usr/bin/voxtype-configure-launcher")
        if exe.exists():
            subprocess.Popen([str(exe)], start_new_session=True)
        else:
            self.win.toast("voxtype's configurator isn't installed")
