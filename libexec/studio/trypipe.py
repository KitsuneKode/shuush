"""Try: a text through the cleanup's deterministic stages, one at a time,
with the gate's invariants. The model step runs only when asked: the local
model by `local_model`, the cloud chain only by `cloud_model`. Nothing here
calls a provider on its own."""
from __future__ import annotations

import re
from typing import Callable

STAGES = (
    ("heard", "Heard"),
    ("pre_llm", "Formatting"),
    ("sounds_like", "Sounds like"),
    ("hard_apply", "Sure names"),
    ("model", "Model"),
    ("gate", "Gate check"),
    ("post_llm", "Destination touches"),
    ("typed", "Typed"),
)

Model = Callable[[str, str], str]


def _keys(text: str) -> list[str]:
    import voxtype_pp_gate as gate
    return [t.key for t in gate.tokens(gate._THOUSANDS.sub("", text))]


def invariants(heard: str, typed: str) -> list[dict]:
    """The three things a cleanup must never change on its own."""
    import shuush_format as fmt
    import voxtype_pp_gate as gate
    hk, tk = _keys(heard), _keys(typed)
    fp_ok = sum(k in gate.FIRST_PERSON for k in tk) <= sum(k in gate.FIRST_PERSON for k in hk)
    if gate.output_invariants_ok(heard, typed):
        neg_ok = digits_ok = True
    else:
        neg_ok = gate._negation_count(hk) == gate._negation_count(tk)
        digits_heard = gate._digits_in(fmt.numbers(heard)) if heard.strip() else ""
        digits_ok = sorted(gate._digits_in(typed)) == sorted(digits_heard)
        if neg_ok and digits_ok and fp_ok:
            digits_ok = False
    return [
        {"key": "negation", "label": "Negations kept", "ok": neg_ok},
        {"key": "digits", "label": "Numbers kept", "ok": digits_ok},
        {"key": "first_person", "label": "No added “I”", "ok": fp_ok},
    ]


def run(text: str, *, app_class: str = "", title: str = "", mode: str = "",
        style: str | None = None, model: Model | None = None) -> dict:
    """Every stage's text for `text` typed into `app_class`. `model` is
    called only when given; without it the model stage is skipped and the
    deterministic fallback runs, as when no provider answers."""
    import shuush_format as fmt
    import voxtype_pp_gate as gate
    cfg = fmt.load_style_config()
    fam = style or fmt.resolve_style(app_class, title, mode, cfg)
    spec = fmt.style_spec(fam, cfg)
    cls = app_class or None
    md = mode or None
    stages: list[dict] = []

    def add(key: str, out: str, note: str = "", skipped: bool = False) -> str:
        prev = stages[-1]["text"] if stages else out
        stages.append({"key": key, "label": dict(STAGES)[key], "text": out, "note": note,
                       "changed": (not skipped) and out != prev, "skipped": skipped})
        return out

    heard = add("heard", text)
    pre = add("pre_llm", fmt.pre_llm(heard, steps=spec.get("steps"), replacements=spec.get("replacements")))
    said = add("sounds_like", fmt.outside_literals(lambda part: gate.sounds_like_apply(part, mode=md, cls=cls), pre))
    hard = add("hard_apply", fmt.outside_literals(lambda part: gate.hard_apply(part, mode=md, cls=cls), said))
    fallback = True
    if model is None or not spec.get("model", True):
        add("model", hard, "Off. Run the local model, or the cloud chain, to see this step.", skipped=True)
        candidate = hard
        add("gate", candidate, "Nothing to check without a model answer.", skipped=True)
    else:
        answer = model(hard, fam) or ""
        add("model", answer or hard, "" if answer else "No answer; the heard words stand.")
        if answer:
            fallback = False
            kept = gate.constrain(hard, answer)
            ok = gate.output_invariants_ok(heard, kept)
            note = "Every change the model made passed." if kept == answer else "Spans the gate put back as heard."
            if not ok:
                note = "Fails an invariant: the heard words are typed."
                kept = hard
                fallback = True
            candidate = add("gate", kept, note)
        else:
            candidate = add("gate", hard, "", skipped=True)
    post = add("post_llm", fmt.post_llm(candidate, heard=heard, style=fam, cfg=cfg, fallback=fallback))
    typed = add("typed", gate.finish(post, mode=md, cls=cls))
    return {"style": fam, "stages": stages, "typed": typed, "invariants": invariants(heard, typed),
            "model_ran": model is not None}


def local_model(env_file_reader: Callable[[str, str], str] | None = None, timeout: float = 20.0) -> Model:
    """The owner's local Ollama model (PP_LOCAL_URL on this machine only)."""
    from . import store
    read = env_file_reader or store.read_env_flag
    url = read("PP_LOCAL_URL", "http://127.0.0.1:11434").rstrip("/")
    model_name = read("PP_LOCAL_MODEL", "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M")
    if not re.fullmatch(r"http://(127\.0\.0\.1|\[::1\]|localhost)(:[0-9]+)?", url):
        raise ValueError("The local model URL is not on this computer")

    def call(text: str, style: str) -> str:
        import shuush_local_hedge as hedge
        messages = [
            {"role": "system", "content": "Clean up the dictation inside <dictation>: fix punctuation, casing "
                                          "and obvious mishearings. Keep every word's meaning. Answer with the "
                                          "cleaned text only."},
            {"role": "user", "content": f"<dictation>{text}</dictation>"},
        ]
        return hedge.ask(url, model_name, messages, max(64, len(text.split()) * 3), timeout,
                         heard=text, style=style)
    return call


def cloud_model(profile: str = "default") -> Model:
    """The owner's whole cleanup chain (voxtype-postprocess.sh), for an explicit button only."""
    def call(text: str, _style: str) -> str:
        from voxtype_reclean import run_reclean
        ok, out = run_reclean(text, profile)
        return out if ok else ""
    return call
