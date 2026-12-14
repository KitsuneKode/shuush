// Sound clips in the pill (osd/kitsune-hud/pill.mjs). Run: bun test tests/hud
import { describe, expect, test } from "bun:test";
import * as P from "../../osd/kitsune-hud/pill.mjs";
import { readFileSync } from "node:fs";

describe("sound words", () => {
    test("the pill and the cleanup agree on every word in the shared list", () => {
        const cases = JSON.parse(readFileSync(new URL("../fixtures/sound-tokens.json", import.meta.url), "utf8"));
        expect(cases.length).toBeGreaterThan(20);
        for (const c of cases) expect([c.word, P.isSoundToken(c.word, c.before, c.after)]).toEqual([c.word, c.sound]);
    });

    test("live words: a sound word and a placeholder are chips, words stay words", () => {
        const parts = P.soundParts("whenever you block, Bonk! whenever you hit, [kablow], like grrrr");
        expect(parts.filter(p => p.sound).map(p => [p.name, p.mark])).toEqual([["bonk", "!"], ["kablow", ","], ["grrrr", ""]]);
        expect(parts.filter(p => !p.sound).map(p => p.text).join(" ")).toBe("whenever you block, whenever you hit, like");
        expect(P.soundParts("").length).toBe(0);
        expect(P.soundParts("[a b]").every(p => !p.sound)).toBe(true);
    });
});

describe("chips", () => {
    test("the clip's own shape when there is one, a steady one from its name before", () => {
        expect(P.chipBars([0, 7, 3, 7], "bonk", 4)).toBe("▁█▄█");
        const a = P.chipBars(null, "grrrr", 8);
        expect(a).toHaveLength(8);
        expect(P.chipBars(null, "grrrr", 8)).toBe(a);
        expect(P.chipBars(null, "bonk", 8)).not.toBe(a);
        expect([...a].every(c => "▁▂▃▄▅▆▇█".includes(c))).toBe(true);
    });

    test("colours cycle through the host's roles", () => {
        expect([0, 1, 2, 3].map(P.chipRole)).toEqual(["listening", "writing", "done", "listening"]);
    });
});

describe("receipt", () => {
    test("the ending counts the sounds", () => {
        expect(P.line("delivered", { sounds: 3 })).toBe("Typed  ·  3 sounds");
        expect(P.line("delivered", { sounds: 1, attached: true })).toBe("Typed  ·  1 sound attached");
        expect(P.line("delivered", {})).toBe("Typed");
        expect(P.line("sent", { sounds: 3 })).toBe("Sent · 3 sounds");
        expect(P.line("sent", { app: "T3 Code", sounds: 2 })).toBe("Sent · T3 Code · 2 sounds");
        expect(P.line("sent", { app: "T3 Code" })).toBe("Sent · T3 Code");
    });

    test("only this take's receipt counts", () => {
        const raw = JSON.stringify({ take: "42", count: 2, dest: "attach", names: ["bonk", "sound-1"], peaks: [[1, 7], [3]] });
        expect(P.soundReceipt(raw, "42")).toEqual({ count: 2, attached: true, peaks: { bonk: [1, 7], "sound-1": [3] } });
        expect(P.soundReceipt(raw, "41")).toBeNull();
        expect(P.soundReceipt("{", "42")).toBeNull();
        expect(P.soundReceipt(raw, "")).toBeNull();
    });
});

describe("a likely sound while recording", () => {
    test("voice going on with no new word for 1.5 s is a likely sound; a new word ends it", () => {
        let s = null;
        for (let t = 0; t <= 1400; t += 33) s = P.soundWatch(s, { now: t, length: 12, speaking: true, listening: true });
        expect(s.likely).toBe(false);
        for (let t = 1433; t <= 1700; t += 33) s = P.soundWatch(s, { now: t, length: 12, speaking: true, listening: true });
        expect(s.likely).toBe(true);
        s = P.soundWatch(s, { now: 1733, length: 19, speaking: true, listening: true });
        expect(s.likely).toBe(false);
    });

    test("silence never counts, and a quiet state is returned unchanged", () => {
        let s = null;
        for (let t = 0; t <= 3000; t += 33) s = P.soundWatch(s, { now: t, length: 5, speaking: false, listening: true });
        expect(s.likely).toBe(false);
        const same = P.soundWatch(s, { now: 3033, length: 5, speaking: false, listening: false });
        expect(P.soundWatch(same, { now: 3066, length: 5, speaking: false, listening: false })).toBe(same);
    });
});
