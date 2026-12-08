// The pill's auto-level meter (osd/kitsune-hud/pill.mjs). Run: bun test tests/hud
import { describe, expect, test } from "bun:test";
import * as P from "../../osd/kitsune-hud/pill.mjs";

const amp = db => Math.pow(10, db / 20);
function run(s, peaks) {
    const levels = [];
    for (const p of peaks) { s = P.meterStep(s, p); levels.push(s.level); }
    return { s, levels };
}
const frames = (db, n) => Array.from({ length: n }, () => (db === null ? 0 : amp(db)));
const max = a => Math.max(...a);

describe("auto-level meter", () => {
    test("quiet speech on a quiet mic still fills the bars", () => {
        let { s } = run(P.meterStart(), frames(null, 50));
        const quiet = run(s, frames(-54, 3).concat(frames(-50, 6), frames(-56, 4))).levels;
        expect(max(quiet)).toBeGreaterThan(0.6);
    });

    test("a loud room rests low, and speech over it still rises", () => {
        let s = P.meterStart();
        const room = [];
        for (let i = 0; i < 1500; i++) room.push(amp(-30 + (i % 7) * 0.8));
        s = run(s, room).s;
        const hum = run(s, room.slice(0, 200)).levels;
        expect(max(hum)).toBeLessThan(0.2);
        expect(max(run(s, frames(-12, 8)).levels)).toBeGreaterThan(0.7);
    });

    test("digital silence settles to exactly 0 and then stops changing", () => {
        let s = run(P.meterStart(), frames(-20, 20)).s;
        expect(s.level).toBeGreaterThan(0.5);
        s = run(s, frames(null, 1200)).s;
        expect(s.level).toBe(0);
        const again = P.meterStep(s, 0);
        expect(again).toBe(s);
        expect(P.meterStep(again, NaN)).toBe(s);
        expect(P.meterStep(again, -1)).toBe(s);
    });

    test("fast attack, calm release", () => {
        let s = run(P.meterStart(), frames(null, 30)).s;
        const up = run(s, frames(-20, 3));
        expect(up.levels[0]).toBeGreaterThan(0.5);
        const down = run(up.s, frames(null, 3)).levels;
        expect(down[0]).toBeGreaterThan(up.levels[2] * 0.7);
        expect(down[0]).toBeLessThan(up.levels[2]);
        expect(down[2]).toBeGreaterThan(0.3);
    });

    test("the noise floor climbs slowly under speech and drops back at once", () => {
        let s = run(P.meterStart(), frames(-40, 500)).s;
        expect(s.noiseDb).toBeGreaterThan(-52);
        expect(s.noiseDb).toBeLessThan(-39);
        const raised = s.noiseDb;
        s = run(s, frames(-25, 100)).s;
        expect(s.noiseDb - raised).toBeLessThanOrEqual(100 * P.METER.noiseRiseDb + 1e-9);
        s = P.meterStep(s, amp(-58));
        expect(s.noiseDb).toBeCloseTo(-58, 6);
    });

    test("the window never narrows below its minimum span", () => {
        let s = P.meterStart();
        for (const p of frames(-45, 900)) {
            s = P.meterStep(s, p);
            expect(s.topDb - Math.max(P.METER.floorDb, s.noiseDb + P.METER.gateDb)).toBeGreaterThanOrEqual(P.METER.minSpanDb - 1e-9);
        }
    });

    test("level stays in 0..1 for any input", () => {
        let s = P.meterStart();
        for (const p of [0, 1, 2, 1e-9, 0.5, Infinity, -Infinity, NaN, "0.3", null, undefined]) {
            s = P.meterStep(s, p);
            expect(s.level).toBeGreaterThanOrEqual(0);
            expect(s.level).toBeLessThanOrEqual(1);
        }
    });
});

describe("meter bars and glow", () => {
    const profile = [1.0, 0.9, 0.78, 0.64, 0.5];

    test("the ripple keeps its depth and stays put at rest", () => {
        let r = [];
        for (let i = 0; i < 12; i++) r = P.meterRipple(r, 0, 9);
        expect(r.length).toBe(9);
        expect(P.meterRipple(r, 0, 9)).toBe(r);
        const moved = P.meterRipple(r, 0.4, 9);
        expect(moved[0]).toBe(0.4);
        expect(moved.length).toBe(9);
    });

    test("bars are centre-weighted and come back to exactly 0", () => {
        const loud = Array(9).fill(1);
        let b = [];
        for (let i = 0; i < 10; i++) b = P.meterBars(b, loud, 1, profile, 9);
        expect(b[4]).toBeGreaterThan(b[0]);
        expect(b[0]).toBeCloseTo(b[8], 9);
        const still = Array(9).fill(0);
        for (let i = 0; i < 80; i++) b = P.meterBars(b, still, 0, profile, 9);
        expect(b.every(v => v === 0)).toBe(true);
        expect(P.meterBars(b, still, 0, profile, 9)).toBe(b);
    });

    test("the glow rides slower than the level and rests at 0", () => {
        const g1 = P.meterGlow(0, 1);
        expect(g1).toBeCloseTo(P.METER.glowAttack, 9);
        let g = 1;
        g = P.meterGlow(g, 0);
        expect(g).toBeCloseTo(1 - P.METER.glowRelease, 9);
        for (let i = 0; i < 200; i++) g = P.meterGlow(g, 0);
        expect(g).toBe(0);
    });

    test("the pill draws the meter from these helpers, not its own copy", () => {
        const { readFileSync } = require("node:fs");
        const hud = readFileSync(new URL("../../osd/kitsune-hud/KitsuneHud.qml", import.meta.url), "utf8");
        expect(hud).toContain("P.meterStep(root.meterState, peak)");
        expect(hud).toContain("P.meterBars(root.bars, r, root.level, root.profile, root.barCount)");
        expect(hud).not.toContain("_dbLevel");
    });
});
