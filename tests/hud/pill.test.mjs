// The pill's words and choices (osd/kitsune-hud/pill.mjs). Run: bun test tests/hud
import { describe, expect, test } from "bun:test";
import * as P from "../../osd/kitsune-hud/pill.mjs";
import { readFileSync } from "node:fs";

const now = 1_800_000_000_000;

describe("command receipts", () => {
    test("listening and hearing are live; stale ones are not", () => {
        expect(P.doLive({ result: "listening", at_ms: now - 10, take_id: "7", class: "kitty" }, now))
            .toEqual({ state: "listening", at: now - 10, take: "7", cls: "kitty", ask: "" });
        expect(P.doLive({ result: "hearing", at_ms: now - 30000, take_id: "7" }, now)).toBeNull();
        expect(P.doLive({ result: "did", at_ms: now }, now)).toBeNull();
        expect(P.doLive({ result: "listening", verb: "wake", at_ms: now }, now)).toBeNull();
    });

    test("a tap's result is an ending of its own", () => {
        const e = P.doEnding({ result: "sent", at_ms: now - 50, class: "com.t3tools.T3Code" }, now);
        expect(e.kind).toBe("sent");
        expect(P.line(e.kind, { app: "T3 Code" })).toBe("Sent · T3 Code");
        expect(P.mark(e.kind)).toBe("send");
        expect(P.tone(e.kind)).toBe("done");
    });

    test("old news is not shown, a card keeps its whole time", () => {
        expect(P.doEnding({ result: "did", at_ms: now - 5000, verb: "keys" }, now)).toBeNull();
        const card = P.doEnding({ result: "ask", at_ms: now - 5000, until_ms: now + 1000, verb: "close", say: "Close kitty?",
            ask_id: "kabc", choices: ["c1"], voice: true }, now);
        expect(card.kind).toBe("do-ask");
        expect(card.until).toBe(now + 1000);
    });

    test("did, miss and the near miss card say what happened", () => {
        expect(P.line("did", { say: "Pressed Enter" })).toBe("Pressed Enter");
        const miss = P.doEnding({ result: "miss", at_ms: now, verb: "miss", heard: "frobnicate the thing" }, now);
        expect(P.line(miss.kind)).toBe("Didn’t catch that");
        expect(P.words(miss.kind, miss)).toBe("“frobnicate the thing”");
        expect(P.mark(miss.kind)).toBe("question");
        const near = P.doEnding({ result: "ask", at_ms: now, until_ms: now + 6000, verb: "teach", say: "Did you mean “go to zen”?",
            heard: "go to then", ask_id: "k1", choices: ["a1"] }, now);
        expect(P.line(near.kind, near)).toBe("Did you mean “go to zen”?");
        expect(P.words(near.kind, near)).toBe("Heard “go to then”");
    });
});

describe("cards", () => {
    const yesNo = P.doEnding({ result: "ask", at_ms: now, until_ms: now + 6000, verb: "close", say: "Close kitty?", voice: true,
        ask_id: "k1a2", choices: ["0123abcd"] }, now);
    const which = P.doEnding({ result: "ask", at_ms: now, until_ms: now + 6000, verb: "allow", say: "Allow which?", voice: true,
        options: [{ n: 1, say: "Claude · rice" }, { n: 2, say: "Codex · shuush" }], ask_id: "k9", choices: ["aa", "bb"] }, now);

    test("yes and no, answered by the card's own ids", () => {
        expect(P.buttons(yesNo.kind, yesNo).map(b => b.label)).toEqual(["Leave it", "Yes"]);
        expect(P.answer(yesNo, 1)).toEqual(["answer", "k1a2", "0123abcd"]);
        expect(P.leave(yesNo)).toEqual(["leave", "k1a2"]);
        expect(P.hint(yesNo.kind, yesNo)).toBe("or say yes");
    });

    test("a numbered card offers each option, and None", () => {
        expect(P.buttons(which.kind, which).map(b => b.label)).toEqual(["None", "1  Claude · rice", "2  Codex · shuush"]);
        expect(P.answer(which, 2)).toEqual(["answer", "k9", "bb"]);
        expect(P.answer(which, 3)).toEqual([]);
        expect(P.hint(which.kind, which)).toBe("or say a number");
    });

    test("ids that aren't ids answer nothing", () => {
        const bad = P.doEnding({ result: "ask", at_ms: now, until_ms: now + 6000, say: "x", ask_id: "k; rm -rf", choices: ["$(x)"] }, now);
        expect(P.answer(bad, 1)).toEqual([]);
        expect(P.leave(bad)).toEqual([]);
        expect(P.buttons(bad.kind, bad)).toEqual([]);
    });

    test("hidden, a card names nothing", () => {
        const r = P.redact(which);
        expect(r.say).toBe("");
        expect(P.line(r.kind, r)).toBe("Which one?");
        expect(P.buttons(r.kind, r).map(b => b.label)).toEqual(["None", "1", "2"]);
        const t = P.redact(P.doEnding({ result: "ask", at_ms: now, until_ms: now + 6000, verb: "teach", say: "Did you mean “a”?", heard: "b",
            ask_id: "k1", choices: ["c"] }, now));
        expect(P.line(t.kind, t)).toBe("Sure?");
        expect(P.words(t.kind, t)).toBe("");
    });
});

describe("dictation endings", () => {
    test("every outcome has its words, tone and mark", () => {
        const cases = {
            ok: ["delivered", "Typed", "done", "check"],
            clipboard_only: ["clipboard", "Copied · paste it", "warn", "check"],
            recovered: ["recovered", "Kept · the window changed", "warn", "back"],
            private_not_inserted: ["private", "Private · not typed", "quiet", "lock"],
            cancelled: ["cancelled", "Cancelled · nothing typed", "quiet", ""],
            no_speech: ["nothing", "Didn’t hear anything", "quiet", ""],
            no_input: ["silent", "The mic sent no sound", "bad", "bang"],
            failed: ["failed", "Couldn’t write that out", "bad", "bang"],
            output_failed: ["untyped", "Couldn’t type it", "bad", "bang"],
            daemon_died: ["stopped", "Stopped · nothing typed", "bad", "bang"]
        };
        for (const [raw, [kind, line, tone, mark]] of Object.entries(cases)) {
            expect(P.outcome(raw)).toBe(kind);
            expect(P.line(kind)).toBe(line);
            expect(P.tone(kind)).toBe(tone);
            expect(P.mark(kind)).toBe(mark);
        }
        expect(P.line("failed", { limit: true })).toBe("Too long to write out");
        expect(P.line("delivered", { app: "kitty" })).toBe("Typed  ·  kitty");
        expect(P.line("delivered", { app: "kitty", onTarget: true })).toBe("Typed");
    });

    test("a kept take offers to bring it back", () => {
        expect(P.buttons("recovered", {})).toEqual([{ id: "bring", label: "Bring it back", primary: true }]);
    });

    test("every ending is held long enough to read", () => {
        for (const k of ["clipboard", "recovered", "silent", "failed", "untyped", "stopped", "sent", "did", "do-ask", "do-miss"])
            expect(P.HOLD_MS[k]).toBeGreaterThanOrEqual(1400);
    });
});

describe("the microphone", () => {
    test("in plain words, never a helper or a path", () => {
        expect(P.mic({ ok: true })).toBeNull();
        expect(P.mic(null)).toBeNull();
        const m = P.mic({ ok: false, why: "unfed", detail: "Easy Effects has no microphone to use" });
        expect(m.line).toBe("Your microphone isn’t reaching dictation");
        expect(P.mic({ ok: false, why: "muted" }).line).toBe("Your microphone is muted");
        expect(m.line + m.detail).not.toMatch(/\/|shuush|voxtype|pipewire|pw-/i);
    });
});

describe("keys before the daemon", () => {
    test("the press marker's kinds", () => {
        expect(P.press("hold 12\n")).toBe("hold");
        expect(P.press("nonsense 1")).toBe("");
    });
    test("what each press leads to", () => {
        expect(P.guess("hold", "idle", 0)).toBe("recording");
        expect(P.guess("hold", "recording", 220)).toBe("");
        expect(P.guess("toggle", "recording", 220)).toBe("transcribing");
        expect(P.guess("release", "recording", 900)).toBe("transcribing");
        expect(P.guess("release", "recording", 120)).toBe("");
        expect(P.guess("cancel", "streaming", 0)).toBe("idle");
        expect(P.guess("cancel", "idle", 0)).toBe("");
    });
});

test("queued takes beyond the one on screen", () => {
    expect(P.queued(["1", "2"], "2")).toBe(1);
    expect(P.queued([], "2")).toBe(0);
});

test("long words end in an ellipsis, the newest kept", () => {
    expect(P.tail("go to the workspace with the browser in it please", 20)).toBe("…in it please");
    expect(P.clip("abcdef", 4)).toBe("abc…");
});

test('a backup model or cleanup off is said quietly on the ending', () => {
    expect(P.cleanupNote('backup\n')).toBe('backup');
    expect(P.cleanupNote('off')).toBe('off');
    expect(P.cleanupNote('-')).toBe('');
    expect(P.cleanupNote('rm -rf')).toBe('');
    expect(P.line('delivered', { note: 'backup' })).toBe('Typed  ·  backup cleanup');
    expect(P.line('delivered', { note: '' })).toBe('Typed');
    expect(P.line('delivered', { by: 'Groq' })).toBe('Typed  ·  cleaned by Groq');
    expect(P.line('delivered', { by: 'Groq', note: 'backup' })).toBe('Typed  ·  backup cleanup');
    expect(P.cleanedBy('groq')).toBe('Groq');
    expect(P.cleanedBy('groq2-partial')).toBe('Groq');
    expect(P.cleanedBy('local')).toBe('');
    expect(P.cleanedBy('rules')).toBe('');
    expect(P.line('raw', { note: 'off' })).toBe('Typed as heard · cleanup is off');
    expect(P.line('raw')).toBe('Cleanup failed · typed as heard');
    expect(P.tone('delivered')).toBe('done');
});

// Replays what the pill reads from live_text (and pp_final) into the ticker,
// the way KitsuneHud._tick does, and checks the line it draws each time.
function feed(texts, n = 14) {
    let prev = "";
    return texts.map(t => {
        const k = P.tick(prev, t, n);
        prev = t;
        return { ...k, line: [k.old, k.fresh].filter(x => x).join(" "), t };
    });
}
const words = n => Array.from({ length: n }, (_, i) => "w" + i).join(" ");

describe("the ticker never says a word twice", () => {
    test("streaming deltas arrive at the end, the line is the take's newest words", () => {
        const seen = feed(["so", "so the idea", "so the idea is we", "so the idea is we cache the tokens"]);
        expect(seen.map(s => s.arrive)).toEqual([false, true, true, true]);
        for (const s of seen) expect(s.line).toBe(P.last(s.t, 14));
        expect(seen[3]).toMatchObject({ old: "so the idea is we", fresh: "cache the tokens" });
    });

    test("an update of 14 words or more: the old words make room, none of the earlier take comes back", () => {
        const before = words(10);
        const after = before + " " + Array.from({ length: 20 }, (_, i) => "n" + i).join(" ");
        const [, s] = feed([before, after]);
        expect(s.old).toBe("");
        expect(s.fresh.split(" ")).toHaveLength(14);
        expect(s.line).toBe(P.last(after, 14));
        expect(s.line).not.toContain("w0");
    });

    test("the final pass replacing the heard words is set still, never appended", () => {
        const [, , s] = feed(["so the idea is we", "so the idea is we cache the tokens", "So the idea is we cache the tokens."]);
        expect(s).toMatchObject({ arrive: false, fresh: "", old: "So the idea is we cache the tokens." });
    });

    test("a word still being decoded grows in place", () => {
        const [, s] = feed(["so the hel", "so the hello"]);
        expect(s).toMatchObject({ arrive: false, old: "so the hello", fresh: "" });
    });

    test("queued takes: the next take starts from nothing, the last take's words don't carry over", () => {
        const seen = feed(["first take words", "", "second", "second take"]);
        expect(seen[2]).toMatchObject({ old: "second", fresh: "", arrive: false });
        expect(seen[3]).toMatchObject({ old: "second", fresh: "take", arrive: true });
        for (const s of seen.slice(1)) expect(s.line).not.toContain("first");
    });

    test("live_text emptied mid-take by the take before (its preview cleared) and written again", () => {
        const seen = feed(["b one two", "", "b one two three"]);
        expect(seen[2].line).toBe("b one two three");
    });

    test("last() of nothing is nothing (slice(-0) was the whole phrase)", () => {
        expect(P.last("a b c", 0)).toBe("");
        expect(P.last("a b c", 2)).toBe("b c");
        expect(P.last("", 3)).toBe("");
    });
});

describe("the take's label", () => {
    test("names where the words go, and points there when that window isn't in front", () => {
        expect(P.takeLabel("streaming", "T3 Code", false)).toBe("Listening  ·  T3 Code");
        expect(P.takeLabel("recording", "T3 Code", true)).toBe("Listening  ·  → T3 Code");
        expect(P.takeLabel("transcribing", "kitty", true)).toBe("Polishing  ·  → kitty");
        expect(P.takeLabel("streaming", "", true)).toBe("Listening");
        expect(P.takeLabel("streaming", "Zen", false, true)).toBe("Hands-free  ·  F9 to finish  ·  Zen");
        expect(P.takeLabel("transcribing", "", false, true)).toBe("Polishing");
    });
});

describe("a spoken send", () => {
    test("refused at a terminal prompt: said in the pill, as a warning", () => {
        const e = P.doEnding({ result: "prompt", at_ms: now, take_id: "9", class: "kitty" }, now);
        expect(e.kind).toBe("send-prompt");
        expect(P.line(e.kind, {})).toBe("Not sent · not an agent’s prompt");
        expect(P.tone(e.kind)).toBe("warn");
        expect(P.mark(e.kind)).toBe("bang");
        expect(P.HOLD_MS[e.kind]).toBeGreaterThan(0);
    });
    test("sent: the same ending a tap of the Do key has", () => {
        const e = P.doEnding({ result: "sent", at_ms: now, take_id: "9", class: "kitty", verb: "spoken" }, now);
        expect(P.line(e.kind, { app: "kitty" })).toBe("Sent · kitty");
    });
});

describe("the pill's seat, for the host's ring", () => {
    const inside = (a, b) => a.x >= b.x && a.y >= b.y && a.x + a.w <= b.x + b.w && a.y + a.h <= b.y + b.h;
    const over = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

    test("whole pixels outward, the card always inside", () => {
        const now = { x: 422.4, y: 42, w: 356.3, h: 29.5 };
        const r = P.seatRect(now, now);
        expect(r).toEqual({ x: 422, y: 42, w: 357, h: 30 });
        expect(inside(now, r)).toBe(true);
        expect(P.seatJson("DP-3", r)).toBe('{"monitor":"DP-3","x":422,"y":42,"w":357,"h":30}');
    });

    test("growing out of its dot, widening, folding and gliding under a growing island: inside the seat every frame, below the island", () => {
        const W = 1600, cardAt = (w, h, y) => ({ x: (W - w) / 2, y, w, h });
        const frames = [];
        for (let m = 0; m <= 1; m += 0.1) frames.push([cardAt(12 + (356 - 12) * m, 12 + (29 - 12) * m, 42), cardAt(356, 29, 42), 42]);
        for (let k = 0; k <= 1; k += 0.1) frames.push([cardAt(356 + 71 * k, 29, 42), cardAt(427, 29, 42), 42]);
        for (let k = 0; k <= 1; k += 0.1) frames.push([cardAt(427 - 200 * k, 29, 42), cardAt(227, 29, 42), 42]);
        for (let k = 0; k <= 1; k += 0.1) frames.push([cardAt(356, 29, 42 + 162 * k), cardAt(356, 29, 204), 42]);
        for (const [now, goal, island] of frames) {
            const seat = P.seatRect(now, goal);
            expect(inside(now, seat)).toBe(true);
            expect(inside(goal, seat)).toBe(true);
            expect(seat.y).toBeGreaterThanOrEqual(island);
        }
    });

    test("a tag the ring keeps clear of the seat never touches the pill", () => {
        const seat = P.seatRect({ x: 422, y: 42, w: 356, h: 29 }, { x: 386, y: 42, w: 428, h: 29 });
        const tagLeftOfIt = { x: seat.x - 8 - 140, y: 40, w: 140, h: 28 };
        expect(over(tagLeftOfIt, seat)).toBe(false);
        for (const card of [{ x: 422, y: 42, w: 356, h: 29 }, { x: 400, y: 42, w: 400, h: 29 }, { x: 386, y: 42, w: 428, h: 29 }])
            expect(over(tagLeftOfIt, card)).toBe(false);
    });

    test("nothing showing, nothing to say", () => {
        expect(P.seatRect(null, null)).toBeNull();
        expect(P.seatRect({ x: 0, y: 0, w: 0, h: 0 }, { x: NaN, y: 0, w: 5, h: 5 })).toBeNull();
        expect(P.seatJson("DP-3", null)).toBe("");
    });
});

describe("the field's words are never said twice", () => {
    const styles = ["ticker", "field", "words", "status", "island"];
    test("no style shows words while live_in_field exists, on the window or under the island", () => {
        for (const style of styles) for (const top of [false, true]) for (const cancelArmed of [false, true]) {
            const w = P.wordsShown({ style, ok: true, inField: true, length: 40, top, cancelArmed });
            expect(w).toEqual({ text: false, ticker: false });
        }
    });
    test("without the marker: the words where each style says them", () => {
        expect(P.wordsShown({ style: "ticker", ok: true, length: 9, top: true })).toEqual({ text: false, ticker: true });
        expect(P.wordsShown({ style: "ticker", ok: true, length: 9, top: false })).toEqual({ text: true, ticker: false });
        expect(P.wordsShown({ style: "words", ok: true, length: 9 }).text).toBe(true);
        expect(P.wordsShown({ style: "field", ok: true, length: 9 }).text).toBe(true);
        expect(P.wordsShown({ style: "status", ok: true, length: 9 })).toEqual({ text: false, ticker: false });
        expect(P.wordsShown({ style: "ticker", ok: false, length: 9 })).toEqual({ text: false, ticker: false });
        expect(P.wordsShown({ style: "ticker", ok: true, length: 0, top: true })).toEqual({ text: false, ticker: false });
    });
    test("the pill's words and ticker come from that one rule, and the words style waits for the marker too", () => {
        const qml = readFileSync(new URL("../../osd/kitsune-hud/KitsuneHud.qml", import.meta.url), "utf8");
        expect(qml).toContain("readonly property bool hasText: wordsNow.text");
        expect(qml).toContain("readonly property bool tickerOn: wordsNow.ticker");
        expect(qml).toContain("inField: liveInField");
        expect(qml).toContain('if (active) wordsOk = !liveInField;');
    });
});

describe("where the host seats the pill", () => {
    const t = { x: 300, y: 120, w: 1000, h: 720, field: { x: 440, y: 680, w: 720, h: 140 } };
    test("above the field: bottom a gap over it, centred on it", () => {
        const p = P.aboveField(t, 300, 40, 6, 8);
        expect(p).toEqual({ x: 440 + (720 - 300) / 2, y: 680 - 6 - 40 });
    });
    test("kept inside the window: a field at its edge, or the top", () => {
        expect(P.aboveField({ ...t, field: { x: 300, y: 680, w: 100, h: 40 } }, 300, 40, 6, 8).x).toBe(308);
        expect(P.aboveField({ ...t, field: { x: 1200, y: 680, w: 100, h: 40 } }, 300, 40, 6, 8).x).toBe(300 + 1000 - 8 - 300);
    });
    test("no room above a field near the window's top: no field seat, so the pill never covers it", () => {
        expect(P.aboveField({ ...t, field: { x: 440, y: 130, w: 720, h: 40 } }, 300, 40, 6, 8)).toBeNull();
        expect(P.aboveField({ ...t, field: { x: 440, y: 174, w: 720, h: 40 } }, 300, 40, 6, 8)).toEqual({ x: 650, y: 128 });
    });
    test("no field: the pill's own rules; a card not sized yet: a point where it will grow from", () => {
        expect(P.aboveField({ ...t, field: null }, 300, 40, 6, 8)).toBeNull();
        expect(P.aboveField(null, 300, 40, 6, 8)).toBeNull();
        expect(P.aboveField(t, 0, 0, 6, 8)).toEqual({ x: 440 + 720 / 2, y: 680 - 6 });
    });
    test("it waits to enter only for a host that names seats, while that host has not caught up with the take", () => {
        const start = 1_800_000_000_000;
        expect(P.holdForHost({ seen: true, seat: "field", takeAt: start + 3, start })).toBe(false);
        expect(P.holdForHost({ seen: true, seat: "seam", wait: true, takeAt: start + 3, start })).toBe(true);
        expect(P.holdForHost({ seen: true, seat: "seam", takeAt: start - 60000, start })).toBe(true);
        expect(P.holdForHost({ seen: true, seat: "island", takeAt: 0, start })).toBe(true);
        expect(P.holdForHost({ seen: true, seat: "", takeAt: 0, start })).toBe(false);
        expect(P.holdForHost({ seen: false, seat: "seam", wait: true, start })).toBe(false);
    });
});

describe("the seat (one rule for dictation and commands)", () => {
    const screen = { w: 1920, h: 1080 };
    const card = { w: 300, h: 40 };
    const base = { card, screen, gap: 8, fieldGap: 22, inset: 8, reach: 8 };
    test("a maximised terminal: centred on its bottom edge, never a corner", () => {
        const t = { x: 0, y: 40, w: 1920, h: 1040, seam: null };
        const p = P.seatSpot({ ...base, target: t });
        expect(p.x).toBe((1920 - 300) / 2);
        expect(p.y).toBe(1080 - 8 - 40);
    });
    test("a window with room under it: centred on the host's seam", () => {
        const t = { x: 200, y: 100, w: 1000, h: 700, seam: 803 };
        const p = P.seatSpot({ ...base, target: t });
        expect(p.x).toBe(200 + (1000 - 300) / 2);
        expect(p.y).toBe(Math.max(803 - 20, 800 - 8));
    });
    test("a composer: a line's gap above the field, never on it", () => {
        const t = { x: 0, y: 0, w: 1600, h: 1000, seam: null, field: { x: 340, y: 820, w: 920, h: 150 } };
        const p = P.seatSpot({ ...base, target: t, field: true });
        expect(p.y + card.h).toBeLessThanOrEqual(820 - 22);
        expect(p.x).toBe(340 + (920 - 300) / 2);
    });
    test("fullscreen or a target off this screen: under the island", () => {
        expect(P.seatSpot({ ...base, top: true, underY: 44 })).toEqual({ x: 810, y: 44 });
    });
    test("a spot you dragged it to wins in that app, kept on screen", () => {
        const t = { x: 0, y: 0, w: 1600, h: 1000, field: { x: 340, y: 820, w: 920, h: 150 } };
        const p = P.seatSpot({ ...base, target: t, field: true, spot: { fx: 0.5, fy: 0.25 } });
        expect(p).toEqual({ x: 800 - 150, y: 250 - 20 });
        expect(P.seatSpot({ ...base, target: t, spot: { fx: 1, fy: 1 } })).toEqual({ x: 1600 - 150, y: 1000 - 20 });
    });
    test("a drop becomes a spot; off the window it forgets the app's spot", () => {
        const t = { x: 100, y: 100, w: 1000, h: 500 };
        expect(P.spotOf({ x: 450, y: 330, w: 300, h: 40 }, t)).toEqual({ fx: 0.5, fy: 0.5 });
        expect(P.spotOf({ x: 1500, y: 330, w: 300, h: 40 }, t)).toBeNull();
        expect(P.spots('{"kitty":{"fx":0.5,"fy":0.9},"bad":{"fx":"x"}}', 64)).toEqual({ kitty: { fx: 0.5, fy: 0.9 } });
        expect(P.spots("not json", 64)).toEqual({});
    });
});

describe("where the words are (the daemon's live record)", () => {
    const rec = (seq, words, take = "7", pid = 10) => JSON.stringify({ take, seq, pid, target: "0xa", words });
    test("a newer record moves the words; an older one from the same daemon is ignored", () => {
        let held = P.liveRecord(null, rec(3, "field"));
        expect(P.wordsInField(held, "7", false)).toBe(true);
        held = P.liveRecord(held, rec(4, "pill"));
        expect(P.wordsInField(held, "7", true)).toBe(false);
        held = P.liveRecord(held, rec(2, "field"));
        expect(held.seq).toBe(4);
        expect(P.wordsInField(held, "7", true)).toBe(false);
    });
    test("a restarted daemon starts its numbers again", () => {
        const held = P.liveRecord(P.liveRecord(null, rec(40, "pill")), rec(1, "field", "7", 11));
        expect(held.seq).toBe(1);
    });
    test("another take's record, or none, leaves it to the old marker", () => {
        const held = P.liveRecord(null, rec(5, "field", "6"));
        expect(P.wordsInField(held, "7", false)).toBe(false);
        expect(P.wordsInField(null, "7", true)).toBe(true);
        expect(P.liveRecord(held, "{broken")).toBe(held);
    });
});

describe("a closed window", () => {
    test("the text is copied, and the pill says so", () => {
        expect(P.outcome("window_closed")).toBe("closed");
        expect(P.line("closed", {})).toBe("Window closed · copied");
        expect(P.tone("closed")).toBe("warn");
        expect(P.mark("closed")).toBe("check");
    });
});

describe("a take the daemon couldn't write out", () => {
    test("its audio was kept, and the pill says so instead of 'couldn't write that out'", () => {
        expect(P.outcome("audio_kept")).toBe("kept");
        expect(P.line("kept", {})).toBe("Couldn’t write it · audio kept");
        expect(P.tone("kept")).toBe("warn");
        expect(P.mark("kept")).toBe("back");
        expect(P.HOLD_MS.kept).toBeGreaterThan(P.HOLD_MS.failed);
    });
});

describe("the seat matrix: every seat, island, screen, text size and ticker length", () => {
    const screens = { "eDP-1 at 1.333x": { w: 1920, h: 1080 }, "DP-3 at 1x": { w: 2560, h: 1440 } };
    const islands = { minimal: 42, everything: 64, hidden: 8, "a peek grown": 200, "a panel open": 600 };
    const scales = [1, 1.5, 2];
    const cards = ts => ({ "short": { w: Math.round(220 * ts), h: Math.round(44 * ts) }, "long ticker": { w: Math.round(460 * ts), h: Math.round(44 * ts) } });
    const seats = S => ({
        "maximised, no seam": { target: { x: 0, y: 44, w: S.w, h: S.h - 44, seam: null } },
        "on the seam": { target: { x: 200, y: 120, w: S.w - 400, h: S.h - 400, seam: S.h - 277 } },
        "a composer at the bottom": { target: { x: 0, y: 44, w: S.w, h: S.h - 44, seam: null, field: { x: 300, y: S.h - 200, w: S.w - 600, h: 120 } }, field: true },
        "a search field at the top": { target: { x: 0, y: 44, w: S.w, h: S.h - 44, seam: null, field: { x: 300, y: 110, w: S.w - 600, h: 40 } }, field: true },
        "a spot dragged to the top": { target: { x: 0, y: 44, w: S.w, h: S.h - 44 }, spot: { fx: 0.5, fy: 0 } },
        "fullscreen": { top: true },
    });
    for (const [sn, S] of Object.entries(screens)) for (const [iname, under] of Object.entries(islands)) for (const ts of scales) {
        for (const [cn, card] of Object.entries(cards(ts))) for (const [seat, o] of Object.entries(seats(S))) {
            test(`${sn}, island ${iname}, text ${ts}x, ${cn}, ${seat}`, () => {
                const p = P.seatSpot({ card, screen: S, underY: under, gap: 8, fieldGap: Math.round(22 * ts), inset: Math.round(8 * ts), reach: 8, ...o });
                expect(p.x).toBeGreaterThanOrEqual(0);
                expect(p.x + card.w).toBeLessThanOrEqual(S.w);
                expect(p.y + card.h).toBeLessThanOrEqual(S.h);
                expect(p.y).toBeGreaterThanOrEqual(Math.min(under, S.h - card.h));
                if (o.top) expect(p).toEqual({ x: (S.w - card.w) / 2, y: under });
                if (o.field) {
                    const f = o.target.field;
                    const clear = p.y + card.h <= f.y - Math.round(22 * ts) || p.y >= f.y + f.h;
                    expect(clear || p.y === Math.min(under, S.h - card.h)).toBe(true);
                }
                if (!o.top && !o.spot) expect(Math.abs(p.x + card.w / 2 - (o.target.field ? o.target.field.x + o.target.field.w / 2 : o.target.x + o.target.w / 2))).toBeLessThanOrEqual(1);
            });
        }
    }
    test("no host: the pill's own corner rules, no floor", () => {
        expect(P.seatSpot({ card: { w: 300, h: 40 }, screen: { w: 1920, h: 1080 }, underY: -1, fallback: { x: 810, y: 0 } })).toEqual({ x: 810, y: 0 });
    });
    test("the pill hands every seat the island's edge, and draws no glow outside its card for the host to stack", () => {
        const hud = readFileSync(new URL("../../osd/kitsune-hud/KitsuneHud.qml", import.meta.url), "utf8");
        expect(hud).toContain("top: seatTop, underY: underY,");
        const style = readFileSync(new URL("../../osd/kitsune-hud/voxtype-osd.toml", import.meta.url), "utf8");
        expect(style).toMatch(/\[frame\][^[]*glow = false/);
        expect(style).toMatch(/\[frame\][^[]*halo = false/);
    });
    test("a panel taller than the screen leaves the pill on screen, at the bottom", () => {
        expect(P.seatSpot({ card: { w: 300, h: 40 }, screen: { w: 1920, h: 1080 }, underY: 1200, top: true })).toEqual({ x: 810, y: 1040 });
    });
});

describe("docked at Kuu (seat kuu)", () => {
    const wish = (o) => Object.assign({ v: 1, turn: "t_1", seq: 4, state: "open", monitor: "DP-1",
        anchor: { x: 1262, y: 762 }, side: "left", room: { x: 16, y: 16, w: 1176, h: 928 }, maxW: 420 }, o);

    test("only seat kuu with a well-formed v1 wish docks; anything else keeps the usual seats", () => {
        const d = P.kuuDock("kuu", wish());
        expect(d).toEqual({ turn: "t_1", seq: 4, state: "open", monitor: "DP-1", anchor: { x: 1262, y: 762 },
                            side: "left", room: { x: 16, y: 16, w: 1176, h: 928 }, maxW: 420 });
        expect(P.kuuDock("seam", wish())).toBeNull();
        expect(P.kuuDock("kuu", wish({ v: 2 }))).toBeNull();
        expect(P.kuuDock("kuu", wish({ state: "gone" }))).toBeNull();
        expect(P.kuuDock("kuu", wish({ state: "wander" }))).toBeNull();
        expect(P.kuuDock("kuu", wish({ monitor: "" }))).toBeNull();
        expect(P.kuuDock("kuu", wish({ room: { x: 0, y: 0, w: 0, h: 10 } }))).toBeNull();
        expect(P.kuuDock("kuu", wish({ anchor: { x: "1", y: 2 } }))).toBeNull();
        expect(P.kuuDock("kuu", null)).toBeNull();
        expect(P.kuuDock("kuu", wish({ side: "up" })).side).toBe("left");
    });

    test("a fold without a place folds where it was, for the same turn only", () => {
        const held = P.kuuDock("kuu", wish());
        const bare = { v: 1, turn: "t_1", seq: 5, state: "fold", monitor: "DP-1" };
        expect(P.kuuDock("kuu", bare, held)).toEqual(Object.assign({}, held, { seq: 5, state: "fold" }));
        expect(P.kuuDock("kuu", Object.assign({}, bare, { turn: "t_2" }), held)).toBeNull();
        expect(P.kuuDock("kuu", Object.assign({}, bare, { state: "open" }), held)).toBeNull();
        expect(P.kuuDock("kuu", bare, null)).toBeNull();
    });

    test("the pill sits against Kuu's side of the room, centred on the medallion, inside the room", () => {
        const d = P.kuuDock("kuu", wish());
        expect(P.dockSpot(d, 300, 40)).toEqual({ x: 892, y: 742 });
        expect(P.dockSpot(d, 12, 12)).toEqual({ x: 1180, y: 756 });
        const low = P.kuuDock("kuu", wish({ anchor: { x: 1262, y: 935 } }));
        expect(P.dockSpot(low, 300, 80).y).toBe(864);
        const right = P.kuuDock("kuu", wish({ side: "right", room: { x: 152, y: 16, w: 1368, h: 928 }, anchor: { x: 82, y: 462 } }));
        expect(P.dockSpot(right, 300, 40)).toEqual({ x: 152, y: 442 });
        const below = P.kuuDock("kuu", wish({ side: "below", room: { x: 16, y: 232, w: 368, h: 712 }, anchor: { x: 202, y: 162 } }));
        expect(P.dockSpot(below, 300, 40)).toEqual({ x: 52, y: 232 });
        expect(P.dockSpot(below, 600, 40).x).toBe(16);
    });

    test("the seat file says it docks, which wish it answers and when it has folded", () => {
        const r = { x: 892, y: 742, w: 300, h: 40 };
        expect(JSON.parse(P.seatJson("DP-1", r, { seq: 5, folded: true })))
            .toEqual({ monitor: "DP-1", x: 892, y: 742, w: 300, h: 40, docks: 1, kuu_seq: 5, state: "folded" });
        expect(JSON.parse(P.seatJson("DP-1", r, { seq: 6, folded: false })).state).toBe("open");
        expect(P.seatJson("DP-1", r)).toBe('{"monitor":"DP-1","x":892,"y":742,"w":300,"h":40}');
    });

    test("the wake reply's line comes from the same table shuush plays, for its seven seconds only", () => {
        const make = (command, at_ms) => P.wakeSpeech(JSON.stringify({ command, at_ms }), now);
        const e = make("show sound", now - 100);
        expect(e).toEqual({ kind: "speaking", at: now - 100, take: "", cls: "", command: true, verb: "wake", say: "Here are your sound controls.", until: now + 6900 });
        expect(P.line(e.kind, e)).toBe("Here are your sound controls.");
        expect(make("open terminal", now)).toBeNull();
        expect(make("toString", now)).toBeNull();
        expect(make("show sound", now - 8000)).toBeNull();
        expect(make("show sound", now + 2000)).toBeNull();
        expect(P.wakeSpeech("{", now)).toBeNull();
        const py = readFileSync(new URL("../../libexec/shuush_wake.py", import.meta.url), "utf8");
        const table = py.match(/REPLIES = \{([\s\S]*?)\}/)[1];
        const pairs = [...table.matchAll(/"([^"]+)": "([^"]+)"/g)].map(m => [m[1], m[2].replace("'", "’")]);
        expect(Object.entries(P.WAKE_REPLIES)).toEqual(pairs);
    });

    test("the wake window listens for five seconds, then is no news", () => {
        const e = P.wakeLive({ result: "listening", verb: "wake", at_ms: now - 100 }, now);
        expect(e.kind).toBe("wake-listening");
        expect(e.until).toBe(now + 4900);
        expect(P.line(e.kind, e)).toBe("Which panel?");
        expect(P.words(e.kind, e)).toBe("Try “show displays”");
        expect(P.wakeLive({ result: "listening", verb: "wake", at_ms: now - 6000 }, now)).toBeNull();
        expect(P.wakeLive({ result: "listening", verb: "keys", at_ms: now }, now)).toBeNull();
        expect(P.wakeLive({ result: "did", verb: "wake", at_ms: now }, now)).toBeNull();
    });

    test("docked, the pill carries Kuu's buttons: Cancel, Open, Review and Leave it", () => {
        const wakeAsk = P.doEnding({ result: "ask", verb: "wake", say: "Show displays?", at_ms: now, until_ms: now + 6000, ask_id: "k1", choices: ["c1"], voice: true }, now);
        expect(P.buttons(wakeAsk.kind, wakeAsk, true).map(b => b.label)).toEqual(["Leave it", "Open"]);
        expect(P.buttons(wakeAsk.kind, wakeAsk, false).map(b => b.label)).toEqual(["Leave it", "Yes"]);
        const close = P.doEnding({ result: "ask", verb: "close", say: "Close kitty?", at_ms: now, until_ms: now + 6000, ask_id: "k2", choices: ["c1"] }, now);
        expect(P.buttons(close.kind, close, true).map(b => b.id)).toEqual(["leave", "review", "pick"]);
        expect(P.buttons(close.kind, close, false).map(b => b.id)).toEqual(["leave", "pick"]);
        expect(P.buttons("wake-listening", {}, true)).toEqual([{ id: "wake-cancel", label: "Cancel", primary: false }]);
        expect(P.buttons("speaking", {}, true).map(b => b.id)).toEqual(["wake-cancel"]);
        expect(P.buttons("speaking", {}, false)).toEqual([]);
        expect(P.takeButtons(true, true)).toEqual([{ id: "take-cancel", label: "Cancel", primary: false }]);
        expect(P.takeButtons(true, false)).toEqual([]);
        expect(P.takeButtons(false, true)).toEqual([]);
    });

    test("the HUD reads the dock only from the host's wish and answers through shuush and the host", () => {
        const hud = readFileSync(new URL("../../osd/kitsune-hud/KitsuneHud.qml", import.meta.url), "utf8");
        expect(hud).toContain("root.kuuDock = P.kuuDock(w.seat, w.kuu, root.kuuDock);");
        expect(hud).toContain('root.hostSeat = ["field", "seam", "island"].indexOf(String(w.seat)) >= 0 ? String(w.seat) : "";');
        expect(hud).toContain("if (kuuHere) return P.dockSpot(kuuDock, w, h);");
        expect(hud).toContain('exec shuush wake --cancel "$1"');
        expect(hud).toContain('JSON.stringify({ open: "review", at: Date.now() })');
        expect(hud).toContain("P.seatJson(screenName, seatNow, kuuHere ? { seq: kuuDock.seq, folded: kuuFolded } : null)");
    });
});

describe("a kuwai act plan's steps", () => {
    const steps = [{ say: "Go to workspace 1 on eDP-1", ok: true }, { say: "Open Google Chrome", ok: true },
                   { say: "Come back to where you were", ok: true }];
    test("a running plan shows its steps unchecked; listening alone carries none", () => {
        const l = P.doLive({ result: "hearing", at_ms: now - 10, take_id: "7", verb: "act",
                             steps: steps.map(s => ({ say: s.say, ok: null })) }, now);
        expect(l.steps.map(s => s.ok)).toEqual([null, null, null]);
        expect(P.line("do-working", { steps: l.steps })).toBe("· Go to workspace 1 on eDP-1   · Open Google Chrome   · Come back to where you were");
        expect(P.line("do-working", { heard: "monitor one" })).toBe("monitor one");
        expect("steps" in P.doLive({ result: "listening", at_ms: now, take_id: "7" }, now)).toBe(false);
    });
    test("a done plan ticks every check it passed, and stays long enough to read", () => {
        const e = P.doEnding({ result: "did", at_ms: now, verb: "act", say: "Done · 3 steps", steps }, now);
        expect(P.line(e.kind, e)).toBe("Done · 3 steps");
        expect(P.words(e.kind, e)).toBe("✓ Go to workspace 1 on eDP-1   ✓ Open Google Chrome   ✓ Come back to where you were");
        expect(P.hold(e)).toBeGreaterThan(P.HOLD_MS.did);
        const one = P.doEnding({ result: "did", at_ms: now, verb: "act", say: "Open Google Chrome", steps: steps.slice(1, 2) }, now);
        expect(P.words(one.kind, one)).toBe("");
        expect(P.hold(one)).toBe(P.HOLD_MS.did);
    });
    test("a failed plan marks where it stopped and what never ran", () => {
        const e = P.doEnding({ result: "failed", at_ms: now, verb: "act", say: "That didn't take, so I put things back.",
                               steps: [{ say: "Go to workspace 1", ok: true }, { say: "Open Chrome", ok: false }, { say: "Come back", ok: null }] }, now);
        expect(e.kind).toBe("do-failed");
        expect(P.words(e.kind, e)).toBe("✓ Go to workspace 1   ✕ Open Chrome   · Come back");
    });
    test("hidden, a plan shows only how many steps were checked", () => {
        const e = P.redact(P.doEnding({ result: "did", at_ms: now, verb: "act", say: "Done · 3 steps", steps }, now));
        expect(P.words(e.kind, e)).toBe("3 of 3 checked");
    });
    test("odd steps are dropped and at most six are kept", () => {
        expect(P.stepsOf([null, "x", { say: "a", ok: "yes" }])).toEqual([{ say: "a", ok: null }]);
        expect(P.stepsOf(Array.from({ length: 9 }, () => ({ say: "s", ok: true }))).length).toBe(6);
    });
});
