"""Takes: history rows, their outcome badges, diffs, insights, learning from
an edit, the learning inbox, and each take's own audio."""
from __future__ import annotations

import collections
import difflib
import html
import json
import re
import statistics
from datetime import datetime
from pathlib import Path

import voxtype_learn as learn
from voxtype_delivery import OUTCOMES
from voxtype_storage import needs_cleanup

from . import paths, store

WPM_TYPING = 40


def load_history(limit: int = 2000, history: Path | None = None, rt: Path | None = None) -> list[dict]:
    history = history or paths.history()
    rt = rt or paths.rt()
    out: list[dict] = []
    try:
        lines = history.read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("raw"):
            out.append(d)
            if len(out) >= limit:
                break
    # A raw bypass can lose its target after the postprocessor would have run:
    # such a take has a recovery file even without a cleanup history row.
    indexed = {row["take_id"]: row for row in out if row.get("take_id")}
    recovery_files = list((rt / "takes").glob("*/recovered.txt"))
    allow_daemon_recovery = False
    if recovery_files:
        import shuush_caps
        caps = shuush_caps.capabilities()["caps"]
        allow_daemon_recovery = bool(caps.get("take_identity") and caps.get("take_recovery"))
    for path in recovery_files:
        take = path.parent.name
        if not allow_daemon_recovery and not (path.parent / "shuush_delivery").exists():
            continue
        try:
            if not take.isdecimal() or (path.parent / "pp_private").exists():
                continue
            if (path.parent / "disposition").read_text().strip() != "recovered":
                continue
            row = indexed.get(take)
            if row is not None and row.get("outcome") == "recovered":
                continue
            text = path.read_text()
            if row is None:
                ts = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
                row = {"ts": ts, "take_id": take, "raw": text}
                out.append(row)
            row.update(clean=text, outcome="recovered")
        except (OSError, UnicodeError):
            continue
    return sorted(out, key=lambda row: row.get("ts") or "", reverse=True)[:limit]


def outcome_badge(d: dict) -> tuple[str, str]:
    """(label, variant) for a take's outcome. Variants: success, warning, error, accent, neutral."""
    if d.get("outcome") in OUTCOMES and d["outcome"] != "delivered":
        return OUTCOMES[d["outcome"]], "warning"
    if needs_cleanup(d):
        return "Not cleaned", "error"
    if d.get("cleanup_note") == "backup":
        return "Backup", "warning"
    if not d.get("via"):
        return "Unknown", "neutral"
    if d.get("review"):
        return "Review", "warning"
    if d.get("swaps"):
        n = len(d["swaps"])
        return f"{n} {'fix' if n == 1 else 'fixes'}", "accent"
    return "Clean", "success"


def app_name(d: dict) -> str:
    cls = str(d.get("app_class") or "").strip()
    if not cls:
        return d.get("mode") or "default"
    tail = cls.rsplit(".", 1)[-1] if cls.count(".") >= 2 else cls
    return tail[:1].upper() + tail[1:]


def end_to_end_ms(d: dict) -> int | None:
    t = d.get("timing")
    if isinstance(t, dict) and isinstance(t.get("release_to_done_ms"), int):
        return t["release_to_done_ms"]
    return None


def take_wpm(entry: dict) -> float | None:
    """Words per minute for a single take from its measured audio_ms."""
    try:
        audio_ms = int(entry.get("audio_ms") or 0)
    except (TypeError, ValueError):
        return None
    words = len((entry.get("clean") or entry.get("raw") or "").split())
    if audio_ms <= 0 or words <= 0:
        return None
    return words * 60_000.0 / audio_ms


def compute_insights(entries: list[dict]) -> dict:
    total = len(entries)
    words_total = sum(len((e.get("clean") or e.get("raw") or "").split()) for e in entries)
    per_take_wpm: list[float] = []
    total_audio_ms = 0
    for e in entries:
        wpm = take_wpm(e)
        if wpm is not None:
            per_take_wpm.append(wpm)
            total_audio_ms += int(e.get("audio_ms") or 0)
    median_wpm = statistics.median(per_take_wpm) if per_take_wpm else None
    pp = sorted(int(e.get("pp_ms") or 0) for e in entries if e.get("pp_ms"))
    p50 = pp[len(pp) // 2] if pp else 0
    p90 = pp[int(len(pp) * 0.9)] if pp else 0
    fallbacks = sum(1 for e in entries if e.get("via") == "passthrough")
    confirmed = [e["outcome"] for e in entries if e.get("outcome") in OUTCOMES]
    success_pct = 100 * confirmed.count("delivered") / len(confirmed) if confirmed else None
    by_mode = collections.Counter(e.get("mode") or "default" for e in entries)
    by_via = collections.Counter(e.get("via") or "?" for e in entries)
    by_day: collections.Counter[str] = collections.Counter()
    swaps: collections.Counter[str] = collections.Counter()
    for e in entries:
        day = (e.get("ts") or "")[:10]
        if len(day) == 10:
            by_day[day] += len((e.get("clean") or "").split())
        for s in e.get("swaps") or []:
            swaps[s] += 1
    return {
        "total": total,
        "words": words_total,
        "per_take_wpm": per_take_wpm,
        "median_wpm": median_wpm,
        "wpm_count": len(per_take_wpm),
        "total_audio_ms": total_audio_ms,
        "p50": p50,
        "p90": p90,
        "success_pct": success_pct,
        "delivery_rate": f"{success_pct:.1f}%" if confirmed else "—",
        "fallbacks": fallbacks,
        "by_mode": by_mode,
        "by_via": by_via,
        "by_day": sorted(by_day.items())[-14:],
        "top_swaps": swaps.most_common(12),
    }


def build_ai_audit_prompt(entries: list[dict], ins: dict, suggs: list[tuple[str, str, int]]) -> str:
    flagged = [e for e in entries if e.get("review")][:10]
    wpm_str = (f"Median pace: {ins['median_wpm']:.0f} WPM ({ins['wpm_count']} takes)"
               if ins.get("median_wpm") else "Median pace: n/a")
    lines = [
        "# Shuush Dictation Audit",
        f"- Total takes: {ins['total']} | Words: {ins['words']:,} | {wpm_str} | Confirmed insertion rate: "
        f"{ins['delivery_rate']} | Latency P50/P90: {ins['p50']}ms / {ins['p90']}ms",
        f"- Modes: {dict(ins['by_mode'])} | Providers: {dict(ins['by_via'])}",
        "",
        "## Unlearned safe candidates",
    ]
    lines += [f"- {h} -> {m} ({n}x)" for h, m, n in suggs[:12]]
    lines.append("\n## Top recurring swaps")
    lines += [f"- {c}x: {s}" for s, c in ins["top_swaps"][:10]]
    lines.append("\n## Recent review-flagged takes (raw -> clean)")
    for e in flagged[:6]:
        lines.append(f"- [{e.get('mode')}/{e.get('via')}] RAW: {(e.get('raw') or '')[:160]}")
        lines.append(f"  CLEAN: {(e.get('clean') or '')[:160]}")
    lines.append("\nSuggest specific additions to ~/.config/voxtype/vocabulary.txt, corrections.tsv, "
                 "or prompt rules based on these real errors.")
    return "\n".join(lines)


def _word_key(w: str) -> str:
    return re.sub(r"[^\w']", "", w.lower())


def diff_segments(before: str, after: str) -> list[tuple[str, str]]:
    """Word diff as (op, text) pieces, op in equal / delete / insert."""
    bw, aw = before.split(), after.split()
    out: list[tuple[str, str]] = []
    sm = difflib.SequenceMatcher(a=[_word_key(w) for w in bw], b=[_word_key(w) for w in aw], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.append(("equal", " ".join(aw[j1:j2])))
            continue
        if op in ("delete", "replace"):
            out.append(("delete", " ".join(bw[i1:i2])))
        if op in ("insert", "replace"):
            out.append(("insert", " ".join(aw[j1:j2])))
    return [(op, t) for op, t in out if t]


def diff_markup(raw: str, clean: str) -> str:
    """Pango markup that reads without colour: removed words are struck
    through and dimmed, added words are underlined and bold. Inherits the
    theme's foreground, so it holds in light and dark."""
    parts = []
    for op, text in diff_segments(raw, clean):
        t = html.escape(text)
        if op == "delete":
            parts.append(f'<span strikethrough="true" alpha="55%">{t}</span>')
        elif op == "insert":
            parts.append(f'<span underline="single" weight="bold">{t}</span>')
        else:
            parts.append(t)
    return " ".join(parts)


def learn_from_pair(raw: str, clean: str, edited: str, undo=None) -> list[tuple[str, str]]:
    rw = learn.words(learn.norm(raw))
    cw = learn.words(learn.norm(clean))
    nw = learn.words(learn.norm(edited))
    cased = edited.split()
    existing = learn._load_rows()
    learned: list[tuple[str, str]] = []
    for op, j1, j2, k1, k2 in difflib.SequenceMatcher(a=cw, b=nw, autojunk=False).get_opcodes():
        if op != "replace" or j2 - j1 > learn.MAX_SPAN or k2 - k1 > learn.MAX_SPAN:
            continue
        heard = " ".join(learn.heard_for(rw, cw, j1, j2))
        clean_span = " ".join(cw[j1:j2])
        meant = " ".join(cased[k1:k2]) if len(cased) == len(nw) else " ".join(nw[k1:k2])
        meant = meant.strip(".,;:!?")
        hk = learn.norm(heard)
        rule = existing.get(hk)
        if rule and learn.norm(rule[0]) == learn.norm(clean_span) and learn.norm(meant) != learn.norm(clean_span):
            learn.record_undo(hk, rule[0])
            if learn.norm(meant) == hk:
                continue
        if hk != learn.norm(meant):
            why = learn.remember(heard, meant, "user", undo)
            if not why:
                learned.append((hk, meant))
                if any(ch.isupper() for ch in meant) or "." in meant or "-" in meant:
                    store.add_vocab_term(meant)
    return learned


def suggest_from_history(entries: list[dict], existing: dict[str, list]) -> list[tuple[str, str, int]]:
    counts: collections.Counter[tuple[str, str]] = collections.Counter()
    for k, v in learn.load_candidates().items():
        if "\t" in k:
            h, m = k.split("\t", 1)
            hn = learn.norm(h)
            if hn and m and hn not in existing and not learn.is_rejected(hn, m):
                n, _ = learn._cand_view(v)
                counts[(hn, m)] = max(counts[(hn, m)], max(1, n))
    for d in entries:
        for swap in d.get("swaps") or []:
            if " -> " not in swap:
                continue
            h, m = swap.split(" -> ", 1)
            canonical = learn.is_safe_auto_candidate(h, m)
            if not canonical:
                continue
            hn = learn.norm(h)
            if hn and hn not in existing:
                counts[(hn, canonical)] += 1
    return [(h, m, n) for (h, m), n in counts.most_common(12)]


def _source_takes(entries: list[dict], heard: str, limit: int = 3) -> list[str]:
    out = []
    for d in entries:
        if any(learn.norm(s.split(" -> ", 1)[0]) == heard for s in d.get("swaps") or [] if " -> " in s) \
                or heard in learn.norm(d.get("raw") or ""):
            if d.get("take_id"):
                out.append(str(d["take_id"]))
            if len(out) >= limit:
                break
    return out


def build_inbox_items(entries: list[dict], existing: dict[str, list]) -> list[dict]:
    """The learning inbox in plain language: pending fixes, then harvested words."""
    items: list[dict] = []
    cands = learn.load_candidates()
    for h, m, n in suggest_from_history(entries, existing):
        raw_c = cands.get(f"{h}\t{m}")
        via = raw_c.get("via", "") if isinstance(raw_c, dict) else ""
        hint = isinstance(raw_c, dict) and bool(raw_c.get("hint"))
        scope = learn.normalize_scope(raw_c.get("scope", "")) if isinstance(raw_c, dict) else ""
        if via.startswith("edit-watch"):
            summary = f"You fixed this by hand {via.removeprefix('edit-watch').strip()}"
        elif hint:
            summary = "Context hint (only changes when it fits)"
        else:
            summary = f"Seen {n}× in your dictations" if n > 1 else "Seen once in your dictations"
        items.append({
            "kind": "fix", "heard": h, "meant": m, "count": n, "hint": hint,
            "scope": scope, "scope_label": learn.scope_label(scope) if scope else "All apps",
            "label": f"{h} → {m}" + (f" · {n}×" if n > 1 else ""),
            "summary": summary.strip(), "takes": _source_takes(entries, h),
        })
    vcands = learn.load_vocab_candidates()
    for rec in sorted(vcands.values(), key=lambda x: (-float(x.get("score", 0)), str(x.get("term", ""))))[:12]:
        term = str(rec.get("term") or "").strip()
        if not term:
            continue
        scope = learn.normalize_scope(rec.get("scope", ""))
        sc_txt = f" · {learn.scope_label(scope)}" if scope else ""
        items.append({
            "kind": "vocab", "term": term, "scope": scope,
            "scope_label": learn.scope_label(scope) if scope else "All apps",
            "label": f"{term} (word){sc_txt}",
            "summary": str(rec.get("summary") or "Suggested from your workspace"),
        })
    return items


def inbox_key(item: dict) -> str:
    return f"fix\t{item['heard']}\t{item['meant']}" if item["kind"] == "fix" else f"vocab\t{item['term']}"


def format_learned_row(entry: dict) -> dict:
    """A plain-language summary of one learned rule."""
    import voxtype_pp_gate as gate
    applied = int(entry.get("applied") or 0)
    undone = int(entry.get("undone") or 0)
    demoted = bool(entry.get("demoted"))
    src = str(entry.get("source") or "user")
    origin = str(entry.get("origin_source") or src)
    origin_txt = learn.plain_source_label(origin, demoted=False)
    if applied > 0 and undone > 0:
        helped_txt = f"Helped {applied}× · changed back {undone}×"
    elif applied > 0:
        helped_txt = f"Helped {applied}×"
    elif undone > 0:
        helped_txt = f"Changed back {undone}×"
    else:
        helped_txt = "Not used yet"
    meta = f"{origin_txt} · Demoted to hint after undos · {helped_txt}" if demoted else f"{origin_txt} · {helped_txt}"
    is_hint = demoted or src == "hint" or entry.get("heard", "") in gate.AMBIGUOUS
    scope = learn.normalize_scope(entry.get("scope", ""))
    tip = [f"Source: {origin_txt}"]
    if entry.get("first_seen"):
        tip.append(f"First seen: {entry['first_seen'][:16].replace('T', ' ')}")
    if entry.get("last_applied"):
        tip.append(f"Last helped: {entry['last_applied'][:16].replace('T', ' ')}")
    elif entry.get("last_seen"):
        tip.append(f"Last seen: {entry['last_seen'][:16].replace('T', ' ')}")
    if entry.get("last_undone"):
        tip.append(f"Last changed back: {entry['last_undone'][:16].replace('T', ' ')}")
    last_fired = (entry.get("last_applied") or "")[:16].replace("T", " ")
    return {
        "title": f"{entry['heard']} → {entry['meant']}",
        "origin": origin_txt,
        "health": helped_txt,
        "meta": meta,
        "scope": f"{learn.scope_label(scope)} only" if scope else "",
        "mode_badge": "Context hint" if is_hint else "Auto-fix",
        "mode_variant": "warning" if is_hint else "success",
        "hits": applied,
        "last_fired": last_fired or "never",
        "tooltip": "\n".join(tip),
    }


AUDIO_PREFERRED = ("audio.wav", "take.wav", "recording.wav")


def take_audio(take_id: str | None, rt: Path | None = None) -> tuple[Path | None, str]:
    """This take's own recording, or (None, why). Never another take's audio:
    last_take.wav belongs to whichever take ended last."""
    rt = rt or paths.rt()
    tid = str(take_id or "").strip()
    if not tid or not tid.isdecimal():
        return None, "This take has no id, so its audio can't be matched."
    d = rt / "takes" / tid
    if (d / "pp_private").exists() or (d / "sensitive_field").exists():
        return None, "This take went into a private field; its audio is not replayed."
    if d.is_dir():
        wavs = sorted(p for p in d.glob("*.wav") if p.is_file() and p.stat().st_size > 44)
        for name in AUDIO_PREFERRED:
            hit = d / name
            if hit in wavs:
                return hit, ""
        if wavs:
            return wavs[0], ""
    kept = rt / "recent_takes" / f"{tid}.wav"
    if kept.is_file() and kept.stat().st_size > 44:
        return kept, ""
    return None, "Audio for this take wasn't kept."


def player_command(wav: Path) -> list[str] | None:
    import shutil
    for exe, args in (("pw-play", []), ("paplay", []), ("mpv", ["--no-video", "--really-quiet"]),
                      ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if shutil.which(exe):
            return [exe, *args, str(wav)]
    return None


def mark_kept(entry: dict, history: Path | None = None) -> str | None:
    """Clear a take's review flag (the owner looked and kept it). Returns the
    old flag for undo, or None when the row was not found."""
    from voxtype_storage import update_history
    old = entry.get("review") or ""
    ok = update_history(history or paths.history(), entry, lambda _row: {"review": "", "kept": True})
    if not ok:
        return None
    entry["review"] = ""
    entry["kept"] = True
    return old


def unmark_kept(entry: dict, old_review: str, history: Path | None = None) -> bool:
    from voxtype_storage import update_history
    ok = update_history(history or paths.history(), entry, lambda _row: {"review": old_review, "kept": False})
    if ok:
        entry["review"] = old_review
        entry["kept"] = False
    return ok
