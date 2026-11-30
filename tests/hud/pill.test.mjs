// The pill's words and choices (osd/kitsune-hud/pill.mjs). Run: bun test tests/hud
import { describe, expect, test } from "bun:test";
import * as P from "../../osd/kitsune-hud/pill.mjs";

const now = 1_800_000_000_000;

describe("command receipts", () => {
    test("listening and hearing are live; stale ones are not", () => {
        expect(P.doLive({ result: "listening", at_ms: now - 10, take_id: "7", class: "kitty" }, now))
            .toEqual({ state: "listening", at: now - 10, take: "7", cls: "kitty", ask: "" });
        expect(P.doLive({ result: "hearing", at_ms: now - 30000, take_id: "7" }, now)).toBeNull();
        expect(P.doLive({ result: "did", at_ms: now }, now)).toBeNull();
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
    expect(P.line('raw', { note: 'off' })).toBe('Typed as heard · cleanup is off');
    expect(P.line('raw')).toBe('Cleanup failed · typed as heard');
    expect(P.tone('delivered')).toBe('done');
});
