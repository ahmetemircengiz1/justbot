// Property tests of the dashboard helpers (#112): shares stay in [0, 1] or are absent, money
// and percentages always format, and the bars always fit the plot.
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { bars, dollars, percent, share } from "../src/lib/dashboard";

const anyNumber = fc.oneof(fc.double(), fc.integer(), fc.constantFrom(0, -0, NaN, Infinity, -Infinity));

describe("dashboard helpers", () => {
  it("a share is in [0, 1] or absent; absent exactly when there is nothing to divide", () => {
    fc.assert(
      fc.property(anyNumber, anyNumber, (part, whole) => {
        const value = share(part, whole);
        const meaningful = Number.isFinite(part) && Number.isFinite(whole) && whole > 0 && part >= 0;
        expect(value === null).toBe(!meaningful);
        if (value !== null) expect(value >= 0 && value <= 1).toBe(true);
      }),
    );
  });

  it("formats every share and every sum without throwing", () => {
    fc.assert(
      fc.property(fc.nat(), fc.nat(), fc.constantFrom("tr-TR", "en-GB"), (part, micro, locale) => {
        expect(percent(share(part, part + 1), locale)).toMatch(/%/);
        expect(percent(null, locale)).toBe("–");
        expect(dollars(micro, locale)).toMatch(/\$|US/);
      }),
    );
  });

  it("bars fit the plot, stand on the baseline, keep order, and the largest fills the height", () => {
    fc.assert(
      fc.property(
        fc.array(fc.oneof(fc.nat({ max: 10_000 }), fc.constantFrom(-5, NaN, Infinity)), { maxLength: 31 }),
        fc.integer({ min: 1, max: 2000 }),
        fc.integer({ min: 1, max: 500 }),
        (values, width, height) => {
          const out = bars(values, width, height);
          expect(out).toHaveLength(values.length);
          let lastX = -Infinity;
          for (const bar of out) {
            expect(bar.height).toBeGreaterThanOrEqual(0);
            expect(bar.height).toBeLessThanOrEqual(height + 1e-9);
            expect(Math.abs(bar.y + bar.height - height)).toBeLessThan(1e-6);
            expect(bar.x).toBeGreaterThanOrEqual(-1e-9);
            expect(bar.x + bar.width).toBeLessThanOrEqual(width + 1e-6);
            expect(bar.x).toBeGreaterThan(lastX);
            lastX = bar.x;
          }
          const finite = values.filter((v) => Number.isFinite(v) && v > 0);
          if (finite.length > 0) expect(Math.max(...out.map((b) => b.height))).toBeCloseTo(height, 6);
          else expect(out.every((b) => b.height === 0)).toBe(true);
        },
      ),
    );
  });
});
