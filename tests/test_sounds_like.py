"""sounds-like.tsv: how the owner's words get misheard, rewritten to their
spelling before the model (libexec/shuush_sounds_like.py), in the gate's
prepare and in Studio's Try and Rules. Never reads ~/.config/voxtype."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))

import shuush_sounds_like as sl  # noqa: E402
import voxtype_pp_gate as gate  # noqa: E402

RULES = sl.parse("kuwai\tkawaii, kowai\nshiori\tshee or ree\nHyprland\thyper land\nvoxtype\tvox type\n")


@pytest.fixture
def conf(tmp_path, monkeypatch):
    c = tmp_path / "c" / "voxtype"
    c.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gate, "CONF", c)
    monkeypatch.setattr(gate, "TSV", c / "corrections.tsv")
    monkeypatch.setattr(gate, "VOCAB_FILE", str(c / "vocabulary.txt"))
    return c


# ── whole words ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("heard, typed", [
    ("I run kawaii on my laptop", "I run kuwai on my laptop"),
    ("kowai is fast", "kuwai is fast"),
    ("kawaii's island", "kuwai's island"),
    ("kawaii, then kowai.", "kuwai, then kuwai."),
    ("(kawaii)", "(kuwai)"),
])
def test_a_heard_word_becomes_its_term(heard, typed):
    assert sl.apply(heard, RULES) == typed


@pytest.mark.parametrize("text", [
    "kawaiis are cute",
    "superkawaii stays",
    "kawaii-style stickers",
    "a pre-kawaii look",
    "kowaiing is not a word",
    "o'kawaii",
])
def test_never_inside_a_longer_word(text):
    assert sl.apply(text, RULES) == text


def test_multi_word_phrases_take_any_spacing_and_line_breaks():
    assert sl.apply("ask if shee or ree wants it", RULES) == "ask if shiori wants it"
    assert sl.apply("shee  or\nree said", RULES) == "shiori said"
    assert sl.apply("the hyper land config", RULES) == "the Hyprland config"
    assert sl.apply("shee or reeds", RULES) == "shee or reeds"
    assert sl.apply("shee or ree-man", RULES) == "shee or ree-man"


def test_the_speakers_case_is_kept_unless_the_term_has_its_own():
    assert sl.apply("Kawaii starts here", RULES) == "Kuwai starts here"
    assert sl.apply("KAWAII RULES", RULES) == "KUWAI RULES"
    assert sl.apply("Shee or ree came", RULES) == "Shiori came"
    assert sl.apply("Hyper Land and HYPER LAND", RULES) == "Hyprland and Hyprland"
    assert sl.cased("iPhone", "IPHONE") == "iPhone"
    assert sl.cased("kuwai", "k") == "kuwai"


def test_one_pass_longest_first_never_rewrites_a_rewrite():
    rules = sl.parse("type\tvox\nvoxtype\tvox type\n")
    assert sl.apply("use vox type now", rules) == "use voxtype now"
    chain = sl.parse("beta\talpha\ngamma\tbeta\n")
    assert sl.apply("alpha beta", chain) == "beta gamma"


def test_nothing_to_do_returns_the_text():
    assert sl.apply("", RULES) == ""
    assert sl.apply("plain words", []) == "plain words"


# ── guards ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("phrase, why", [
    ("not", "a negation"),
    ("don't know", "a negation"),
    ("never mind", "a negation"),
    ("four four", "a number"),
    ("k8", "a number"),
    ("the", "ordinary words"),
    ("of the", "ordinary words"),
    ("Kuwai", "the term itself"),
    ("a b c d e", "too long"),
    ("xy", "too short"),
    ("", "empty"),
])
def test_a_phrase_that_would_change_what_was_said_is_refused(phrase, why):
    assert sl.phrase_problem("kuwai", phrase) == why


@pytest.mark.parametrize("phrase", ["she or he", "If I Were You", "just like that"])
def test_function_only_phrases_are_refused_on_add_and_load(tmp_path, phrase):
    path = tmp_path / "sounds-like.tsv"
    assert sl.add("shiori", phrase, path) == ([], [(phrase, "ordinary words")])
    path.write_text(f"shiori\t{phrase}, shee or ree\n")
    assert sl.apply(f"ask {phrase}", sl.load(path)) == f"ask {phrase}"
    assert sl.load(path) == [sl.Rule("shiori", ("shee or ree",))]


def test_phonetic_phrases_and_split_spellings_are_allowed():
    assert sl.phrase_problem("shiori", "shee or ree") == ""
    assert sl.phrase_problem("voxtype", "vox type") == ""


def test_parse_skips_bad_lines_and_keeps_a_phrase_with_its_first_term():
    rules = sl.parse("# comment\n\nkuwai\tkawaii, not\nother\tkawaii, other thing\nbad#term\tsomething\nnophrases\t\n")
    assert rules == [sl.Rule("kuwai", ("kawaii",)), sl.Rule("other", ("other thing",))]


def test_the_same_term_on_two_lines_is_one_rule():
    assert sl.parse("kuwai\tkawaii\nKuwai\tkowai\n") == [sl.Rule("kuwai", ("kawaii", "kowai"))]


# ── persistence ────────────────────────────────────────────────────────────

def test_round_trip(tmp_path):
    p = tmp_path / "sounds-like.tsv"
    sl.save(RULES, p)
    assert sl.load(p) == RULES
    assert sl.parse(sl.render(RULES)) == RULES
    assert p.read_text().startswith("# Sounds like")


def test_add_and_remove(tmp_path):
    p = tmp_path / "v" / "sounds-like.tsv"
    added, refused = sl.add("kuwai", "kawaii, not, Kowai", p)
    assert added == ["kawaii", "kowai"]
    assert refused == [("not", "a negation")]
    added, refused = sl.add("kuwai", ["kawaii"], p)
    assert added == [] and refused == [("kawaii", "already there")]
    added, refused = sl.add("other", "kowai", p)
    assert refused == [("kowai", "already sounds like kuwai")]
    assert sl.add("", "x y z", p)[1] == [("x y z", "empty")]
    assert sl.remove("kuwai", "kowai", p) == sl.Rule("kuwai", ("kowai",))
    assert sl.load(p) == [sl.Rule("kuwai", ("kawaii",))]
    assert sl.remove("kuwai", "", p) == sl.Rule("kuwai", ("kawaii",))
    assert sl.load(p) == []
    assert sl.remove("kuwai", "", p) is None


def test_the_default_file_sits_beside_the_vocabulary(conf):
    assert sl.path() == conf / "sounds-like.tsv"
    sl.add("kuwai", "kawaii")
    assert (conf / "sounds-like.tsv").exists()
    assert sl.apply("kawaii") == "kuwai"


def test_the_command_line(conf):
    env = {"XDG_CONFIG_HOME": str(conf.parent), "HOME": str(conf.parent.parent), "PATH": "/usr/bin:/bin"}
    run = lambda *a, **k: subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuush_sounds_like.py"), *a],
                                         capture_output=True, text=True, env=env, **k)
    assert run("add", "kuwai", "kawaii,", "kowai").returncode == 0
    assert run("list").stdout == "kuwai\tkawaii, kowai\n"
    assert run("apply", input="Kawaii and kowai").stdout == "Kuwai and kuwai"
    assert run("add", "kuwai", "not").returncode == 1
    assert run("remove", "kuwai").returncode == 0
    assert run("bogus").returncode == 2


# ── the gate ───────────────────────────────────────────────────────────────

def test_the_gate_shields_code_links_paths_and_vocabulary():
    rules = sl.parse("kuwai\tkawaii\n")
    text = "run `kawaii --x` at https://kawaii.dev/kawaii and ~/kawaii/app.ts then kawaii"
    out = gate.sounds_like_apply(text, rules=rules, vocab=[])
    assert out == "run `kawaii --x` at https://kawaii.dev/kawaii and ~/kawaii/app.ts then kuwai"
    assert gate.sounds_like_apply("Kawaii and kawaii", rules=rules, vocab=["Kawaii"]) == "Kawaii and kuwai"


def test_prepare_rewrites_before_the_model_and_the_gate_keeps_it(conf):
    (conf / "sounds-like.tsv").write_text("kuwai\tkawaii, kowai\nshiori\tshee or ree\n")
    prep = gate.prepare_payload({"raw": "so kawaii should ask if shee or ree is free", "mode": "default"},
                                clipboard_reader=lambda: None)
    assert prep["heard"] == "so kawaii should ask if shee or ree is free"
    assert "kuwai" in prep["hard"] and "shiori" in prep["hard"]
    assert "kawaii" not in prep["hard_framed"]
    model = prep["hard"].replace("so ", "So ", 1).rstrip(".") + "."
    kept = gate.constrain(prep["hard"], model)
    assert "kuwai" in kept and "shiori" in kept
    assert gate.output_invariants_ok(prep["hard"], kept)


def test_prepare_without_the_file_changes_nothing(conf):
    prep = gate.prepare_payload({"raw": "kawaii is cute", "mode": "default"}, clipboard_reader=lambda: None)
    assert "kawaii" in prep["hard"]


def test_the_negation_and_number_invariants_hold_after_it(conf):
    (conf / "sounds-like.tsv").write_text("kuwai\tkawaii\nbad\tnot good, two three\n")
    prep = gate.prepare_payload({"raw": "kawaii is not good with two three", "mode": "default"},
                                clipboard_reader=lambda: None)
    assert "not good" in prep["hard"] and "kuwai" in prep["hard"]
    assert gate.output_invariants_ok(prep["heard"], prep["hard"])


# ── Studio ─────────────────────────────────────────────────────────────────

def test_try_shows_the_sounds_like_stage(conf, monkeypatch):
    import shuush_format as fmt
    from studio import store, trypipe
    monkeypatch.setattr(fmt, "CONF", conf, raising=False)
    added, _ = store.add_sounds_like("kuwai", "kawaii")
    assert added == ["kawaii"]
    assert store.read_sounds_like() == [("kuwai", ("kawaii",))]
    res = trypipe.run("open kawaii settings")
    keys = [s["key"] for s in res["stages"]]
    assert keys.index("pre_llm") < keys.index("sounds_like") < keys.index("hard_apply")
    stage = next(s for s in res["stages"] if s["key"] == "sounds_like")
    assert stage["changed"] and "kuwai" in stage["text"]
    assert "kuwai" in res["typed"].lower()
    assert store.remove_sounds_like("kuwai") == ("kawaii",)
    assert store.read_sounds_like() == []
