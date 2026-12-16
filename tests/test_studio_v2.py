"""Shuush Studio: the logic under its seven views, without a display.

Timing waterfalls and p50/p90, the reliability sentence over every take
started, each take's own audio (never last_take.wav), styles.toml chips, Do-key
misses into command aliases, the Try pipeline with no network, the palette
accent CSS, and that every page module imports and its CSS parses."""
from __future__ import annotations

import importlib
import importlib.util
import json
import socket
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))

from studio import domisses, health, paths, styles, takes, theme, timing, trypipe  # noqa: E402

NOW = 1_800_000_000.0


def iso(t: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name, sub in (("HOME", ""), ("XDG_CONFIG_HOME", "c"), ("XDG_STATE_HOME", "s"), ("XDG_RUNTIME_DIR", "r")):
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(d))
    monkeypatch.delenv("SHUUSH_STUDIO_PALETTE", raising=False)
    return tmp_path


# ── paths ──────────────────────────────────────────────────────────────────

def test_paths_follow_the_environment_at_call_time(home, monkeypatch):
    assert paths.styles_toml() == home / "c" / "voxtype" / "styles.toml"
    assert paths.aliases_tsv() == home / "c" / "shuush" / "command-aliases.tsv"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "other"))
    assert paths.styles_toml() == home / "other" / "voxtype" / "styles.toml"
    monkeypatch.setenv("SHUUSH_STUDIO_PALETTE", str(home / "p.json"))
    assert paths.palette_json() == home / "p.json"


# ── timing ─────────────────────────────────────────────────────────────────

def take_dir(rt: Path, tid: str, e2e: int, asr: int, events: dict | None = None) -> Path:
    d = rt / "takes" / tid
    d.mkdir(parents=True)
    (d / "timing.json").write_text(json.dumps({
        "take_id": tid,
        "timestamps_ms": events or {},
        "durations_ms": {"release_to_done_ms": e2e, "asr_ms": asr},
    }))
    return d


def test_waterfall_is_ordered_from_key_release():
    doc = {"timestamps_ms": {"delivery_done": 1900, "key_release": 1000, "transcript_ready": 1300,
                             "daemon_stop": 1050, "delivery_start": 1850}}
    rows = timing.waterfall(doc)
    assert [r["event"] for r in rows] == ["key_release", "daemon_stop", "transcript_ready",
                                         "delivery_start", "delivery_done"]
    assert rows[0]["at_ms"] == 0 and rows[0]["dur_ms"] == 0
    assert rows[2] == {"event": "transcript_ready", "label": "Transcript ready", "at_ms": 300, "dur_ms": 250}
    assert rows[-1]["at_ms"] == 900
    assert timing.waterfall(None) == [] and timing.waterfall({}) == []


def test_percentile_is_nearest_rank():
    assert timing.percentile([], 50) is None
    assert timing.percentile([5], 90) == 5
    vals = list(range(1, 11))
    assert timing.percentile(vals, 50) == 5
    assert timing.percentile(vals, 90) == 9
    assert timing.percentile([None, 3, 1], 50) == 1


def test_collect_prefers_take_folders_and_fills_from_history(tmp_path):
    rt = tmp_path / "rt"
    take_dir(rt, "1", 1000, 400)
    take_dir(rt, "2", 2000, 500)
    cmd = take_dir(rt, "3", 9999, 9999)
    (cmd / "command").write_text("")
    rows = [
        {"take_id": "1", "ts": iso(NOW), "timing": {"release_to_done_ms": 5, "asr_ms": 5}},
        {"take_id": "4", "ts": iso(NOW), "timing": {"release_to_done_ms": 3000, "asr_ms": 600,
                                                     "key_release_ms": 7}},
        {"take_id": "5", "ts": iso(NOW)},
    ]
    docs = timing.collect(rt, rows)
    e2e = sorted(timing.end_to_end(d) for d in docs)
    assert e2e == [1000, 2000, 3000]
    agg = timing.aggregate(docs)
    assert agg["n"] == 3 and agg["p50"] == 2000 and agg["p90"] == 3000
    asr = next(s for s in agg["stages"] if s["key"] == "asr_ms")
    assert asr["n"] == 3 and asr["p50"] == 500
    bar = timing.stacked_bar(agg)
    assert bar and abs(sum(f for _, _, f in bar) - 1.0) < 1e-9


def test_week_counts_words_and_time_saved_against_typing(tmp_path):
    rows = [
        {"ts": iso(NOW - 3600), "clean": " ".join(["word"] * 40), "audio_ms": 10000,
         "timing": {"release_to_done_ms": 1000}},
        {"ts": iso(NOW - 86400), "raw": "two words"},
        {"ts": iso(NOW - 9 * 86400), "clean": "too old to count"},
    ]
    wk = timing.week(rows, tmp_path / "rt", now=NOW)
    assert wk["takes"] == 2 and wk["words"] == 42
    assert wk["timed"] == 1
    assert wk["saved_s"] == pytest.approx(40 * 60 / 40 - 11.0)
    assert wk["latency"]["p50"] == 1000
    assert timing.human_duration(30) == "30 s"


# ── reliability ────────────────────────────────────────────────────────────

def test_reliability_counts_every_started_take(tmp_path):
    h, o = tmp_path / "history.jsonl", tmp_path / "outcomes.jsonl"
    write_jsonl(h, [{"ts": iso(NOW - 3600 * i), "take_id": str(i), "outcome": "delivered", "raw": "x"}
                    for i in range(1, 8)])
    write_jsonl(o, [
        {"ts": iso(NOW - 3600), "take_id": "20", "outcome": "daemon_died", "source": "outcome"},
        {"ts": iso(NOW - 7200), "take_id": "21", "outcome": "empty", "source": "outcome"},
        {"ts": iso(NOW - 7300), "take_id": "22", "outcome": "empty", "source": "outcome"},
    ])
    rep = health.report(7, h, o, now=NOW)
    assert rep["started"] >= 10
    s = health.sentence(rep)
    assert s.startswith(f"7 of {rep['started']} landed")
    assert "1 daemon restart" in s and "2 nothing heard" in s
    assert health.sentence({"started": 0}) == "No takes with a recorded outcome yet"
    assert "daemon restarts" in health.sentence({"started": 4, "totals": {"daemon_died": 2, "delivered": 2}})


def test_health_issues_only_when_something_is_wrong():
    assert health.issues() == []
    assert health.daemon_issue(None, True, "idle") == ""
    assert health.issues(mic="Mic is muted", gpu="") == ["Mic is muted"]


# ── per-take audio ─────────────────────────────────────────────────────────

def wav(path: Path, size: int = 200) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + b"\0" * (size - 4))
    return path


def test_take_audio_is_the_takes_own_or_none(tmp_path):
    rt = tmp_path / "rt"
    wav(rt / "last_take.wav")
    own = wav(rt / "takes" / "11" / "audio.wav")
    wav(rt / "takes" / "11" / "zzz.wav")
    assert takes.take_audio("11", rt) == (own, "")
    kept = wav(rt / "recent_takes" / "12.wav")
    assert takes.take_audio("12", rt) == (kept, "")
    for tid in ("13", "", None, "../last_take", "last_take"):
        path, why = takes.take_audio(tid, rt)
        assert path is None and why
    wav(rt / "takes" / "14" / "audio.wav", size=44)
    assert takes.take_audio("14", rt)[0] is None
    wav(rt / "takes" / "15" / "audio.wav")
    (rt / "takes" / "15" / "pp_private").write_text("")
    path, why = takes.take_audio("15", rt)
    assert path is None and "private" in why


def test_diff_markup_never_relies_on_colour():
    m = takes.diff_markup("um I want twenty", "I want 20")
    assert 'strikethrough="true"' in m and 'underline="single"' in m
    assert "foreground" not in m and "background" not in m and "color" not in m
    assert takes.diff_markup("a <b> & c", "a <b> & c") == "a &lt;b&gt; &amp; c"


# ── styles.toml ────────────────────────────────────────────────────────────

def test_styles_round_trip_and_chips(home):
    p = paths.styles_toml()
    p.parent.mkdir(parents=True)
    p.write_text('# my styles\n\n[chat]\napps = ["zapzap"]\nrecipients = ["Mom"]\n'
                 '[custom]\nguide = "Say \\"hi\\"\\nthen go"\nsteps = ["numbers"]\n')
    assert styles.add_chip("code", "apps", "kitty")
    assert not styles.add_chip("code", "apps", "KITTY")
    assert styles.add_chip("chat", "apps", "kitty")
    cfg = tomllib.loads(p.read_text())
    assert cfg["code"]["apps"] == [] and cfg["chat"]["apps"] == ["zapzap", "kitty"]
    assert cfg["chat"]["recipients"] == ["Mom"]
    assert cfg["custom"] == {"guide": 'Say "hi"\nthen go', "steps": ["numbers"]}
    assert p.read_text().startswith("# my styles\n")
    assert styles.remove_chip("chat", "apps", "Kitty")
    assert not styles.remove_chip("chat", "apps", "kitty")
    assert styles.chips(styles.read())["chat"]["apps"] == ["zapzap"]
    assert not styles.add_chip("bad family!", "apps", "x")
    assert not styles.add_chip("chat", "nope", "x")
    tricky = {"a b": {"apps": ["x\"y", "back\\slash"], "on": True, "n": 3}}
    assert tomllib.loads(styles.dumps(tricky)) == tricky


def test_style_suggestions_come_from_history(home):
    rows = [{"app_class": "kitty"}] * 3 + [{"app_class": "zapzap"}, {"app_class": ""}]
    cfg = {"chat": {"apps": ["zapzap"]}}
    sug = styles.suggestions(rows, cfg)
    assert [s["app_class"] for s in sug] == ["kitty"]
    assert sug[0]["count"] == 3 and sug[0]["family"] in styles.FAMILIES + ("default",)


# ── Do-key misses ──────────────────────────────────────────────────────────

def test_do_misses_become_aliases(home):
    misses, aliases = paths.do_misses(), paths.aliases_tsv()
    write_jsonl(misses, [
        {"ts": "2026-12-01T10:00:00", "heard": "Work Screen Too", "app_class": "kitty", "near": "workspace 2"},
        {"ts": "2026-12-02T10:00:00", "heard": "work screen too", "app_class": "foot"},
        {"ts": "2026-12-03T10:00:00", "heard": "thank you"},
    ])
    rows = domisses.read_misses()
    assert [r["heard"] for r in rows] == ["thank you", "work screen too"]
    w = rows[1]
    assert w["count"] == 2 and w["app_class"] == "foot" and w["near"] == "workspace 2"
    assert domisses.add_alias("Work screen too", "workspace 2")
    assert not domisses.add_alias("work screen too", "workspace 3")
    assert not domisses.add_alias("", "x") and not domisses.add_alias("same", "same")
    assert aliases.read_text() == "work screen too\tworkspace 2\n"
    assert [r["heard"] for r in domisses.read_misses()] == ["thank you"]
    import shuush_command
    assert shuush_command.aliases(aliases) == {"work screen too": "workspace 2"}
    assert domisses.remove_alias("WORK SCREEN TOO")
    assert not domisses.remove_alias("work screen too")
    assert "work screen too" in [r["heard"] for r in domisses.read_misses()]


# ── Try ────────────────────────────────────────────────────────────────────

@pytest.fixture
def offline(monkeypatch):
    calls = []

    def refuse(*a, **k):
        calls.append(a[:1])
        raise AssertionError("Try reached for the network or a helper")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    return calls


def test_try_runs_every_stage_without_a_model(home, offline, monkeypatch):
    import shuush_format as fmt
    monkeypatch.setattr(fmt, "CONF", home / "c" / "voxtype", raising=False)
    res = trypipe.run("so um I do not want to pay twenty dollars no wait thirty", app_class="slack")
    assert [s["key"] for s in res["stages"]] == [k for k, _ in trypipe.STAGES]
    model = next(s for s in res["stages"] if s["key"] == "model")
    gate = next(s for s in res["stages"] if s["key"] == "gate")
    assert model["skipped"] and gate["skipped"] and not res["model_ran"]
    assert "not" in res["typed"]
    assert {i["key"] for i in res["invariants"]} == {"negation", "digits", "first_person"}
    assert offline == []


def test_try_calls_a_given_model_once_and_guards_it(home, offline, monkeypatch):
    import shuush_format as fmt
    monkeypatch.setattr(fmt, "CONF", home / "c" / "voxtype", raising=False)
    seen = []

    def model(text, fam):
        seen.append(text)
        return text.replace("not ", "")
    res = trypipe.run("I do not want that", model=model)
    assert len(seen) == 1 and res["model_ran"]
    assert "not" in res["typed"]
    neg = next(i for i in trypipe.invariants("I do not want that", "I do want that") if i["key"] == "negation")
    assert not neg["ok"]
    assert all(i["ok"] for i in trypipe.invariants("I do not want 20", "I do not want 20."))


def test_local_model_only_talks_to_this_computer():
    with pytest.raises(ValueError):
        trypipe.local_model(lambda key, default: "http://example.com:11434" if "URL" in key else default)


# ── theme ──────────────────────────────────────────────────────────────────

def test_palette_sets_the_accent_and_rejects_anything_else(home, monkeypatch):
    pal = home / "palette.json"
    monkeypatch.setenv("SHUUSH_STUDIO_PALETTE", str(pal))
    assert theme.accent_css() == ""
    pal.write_text(json.dumps({"role": {"accent": "#D9776B", "onAccent": "#1a1a1a"}}))
    css = theme.accent_css()
    assert "--accent-bg-color: #D9776B;" in css and "--accent-color: #D9776B;" in css
    assert "--accent-fg-color: #1a1a1a;" in css
    pal.write_text(json.dumps({"role": {"accent": "red; } * { color: red", "onAccent": "#fff"}}))
    assert theme.accent_css() == ""
    pal.write_text("not json")
    assert theme.accent_css() == ""
    full = theme.css()
    for size in ("11px", "13px", "15px", "22px"):
        assert size in full
    assert "tabular-nums" in full


def test_palette_prefers_runtime_and_state_palette_v1_before_legacy(home, monkeypatch):
    monkeypatch.delenv("SHUUSH_STUDIO_PALETTE", raising=False)
    rt = home / "runtime"
    st = home / "state"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt))
    monkeypatch.setenv("XDG_STATE_HOME", str(st))
    look = st / "kuwai" / "look" / "current"
    look.mkdir(parents=True, exist_ok=True)
    (look / "palette.json").write_text(json.dumps({"role": {"accent": "#112233", "onAccent": "#ffffff"}}))
    assert "--accent-bg-color: #112233;" in theme.accent_css()

    (look / "palette.v1.json").write_text(json.dumps({"v": 1, "colors": {"accent": "#445566", "on_accent": "#000000"}}))
    css = theme.accent_css()
    assert "--accent-bg-color: #445566;" in css and "--accent-fg-color: #000000;" in css

    rt_kuwai = rt / "kuwai"
    rt_kuwai.mkdir(parents=True, exist_ok=True)
    (rt_kuwai / "palette.v1.json").write_text(json.dumps({"v": 1, "colors": {"accent": "#ef7f4d", "on_accent": "#000000"}}))
    css = theme.accent_css()
    assert "--accent-bg-color: #ef7f4d;" in css and "--accent-fg-color: #000000;" in css

    (rt_kuwai / "palette.v1.json").write_text("{broken json")
    assert "--accent-bg-color: #445566;" in theme.accent_css()


# ── GTK ────────────────────────────────────────────────────────────────────

def gtk():
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk  # noqa: F401
    except (ValueError, ImportError) as exc:
        pytest.skip(f"GTK 4 / Libadwaita missing: {exc}")
    return Gtk


UI_MODULES = ("app", "charts", "common", "health_page", "meetings_page", "rules_page", "settings_page",
              "takes_page", "teach_page", "today_page", "try_sheet", "window")


def test_every_page_imports_without_a_display():
    gtk()
    for name in UI_MODULES:
        importlib.import_module(f"studio.ui.{name}")


def test_sidebar_order_matches_alt_keys():
    gtk()
    from studio.ui import window
    keys = [c.key for c in window.page_classes()]
    assert keys == ["today", "takes", "teach", "rules", "meetings", "health", "settings"]
    assert len(window.ALT_KEYS) == len(keys)
    from gi.repository import Gdk
    assert [Gdk.keyval_name(k) for k in window.ALT_KEYS] == [str(i) for i in range(1, 8)]
    assert set(window.LEGACY_TABS.values()) <= set(keys)


def test_css_parses(home, monkeypatch):
    Gtk = gtk()
    pal = home / "palette.json"
    pal.write_text(json.dumps({"role": {"accent": "#4a90d9", "onAccent": "#ffffff"}}))
    monkeypatch.setenv("SHUUSH_STUDIO_PALETTE", str(pal))
    errors = []
    prov = Gtk.CssProvider()
    prov.connect("parsing-error", lambda _p, _s, err: errors.append(err.message))
    prov.load_from_string(theme.css())
    assert errors == []


def load_entrypoint():
    spec = importlib.util.spec_from_file_location("voxtype_studio_v2", ROOT / "libexec" / "voxtype-studio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_entrypoint_opens_the_asked_view():
    vs = load_entrypoint()
    assert vs.parse_args(["shuush-studio"]) == ("today", ["shuush-studio"])
    assert vs.parse_args(["s", "--tab", "history", "--x"]) == ("history", ["s", "--x"])
    assert vs.parse_args(["s", "--view=health"])[0] == "health"
    assert vs.CSS == theme.CSS
