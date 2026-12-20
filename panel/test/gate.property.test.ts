// Property tests of what a publish gate result allows (#131, EVL-052, EVL-053).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { gateStatusSchema, type GateRun, type GateStatus } from "../src/api/gate";
import { canStart, inProgress, label, publishMode, shownResult } from "../src/lib/gate";
import { gateRun } from "./fakeServer";

const state = fc.constantFrom<GateRun["state"]>("queued", "running", "passed", "failed", "overridable", "error");
const run = state.map((s) => gateRun({ state: s }) as unknown as GateRun);
const status: fc.Arbitrary<GateStatus> = fc.record({ run: fc.option(run), governing: fc.option(run) });

describe("the gate's result", () => {
  it("offers a plain publish only for a pass, and never any publish after failed attacks", () => {
    fc.assert(
      fc.property(fc.option(run), (governing) => {
        const mode = publishMode(governing);
        expect(mode === "publish").toBe(governing?.state === "passed");
        expect(mode === "override").toBe(governing?.state === "overridable");
        expect(mode === "blocked").toBe(governing?.state === "failed");
      }),
    );
  });

  it("never offers a second run while one is in progress, nor one the server would answer with the old result", () => {
    fc.assert(
      fc.property(status, (s) => {
        if (canStart(s)) {
          expect(inProgress(s.run)).toBe(false);
          expect(["passed", "failed"]).not.toContain(s.governing?.state);
        }
      }),
    );
  });

  it("shows the governing result whenever there is one, and otherwise only a finished run", () => {
    fc.assert(
      fc.property(status, (s) => {
        const shown = shownResult(s);
        if (s.governing) expect(shown).toBe(s.governing);
        else if (shown) expect(["passed", "failed", "overridable"]).toContain(shown.state);
      }),
    );
  });

  it("reads any code as a string, a known one in words and an unknown one as it is", () => {
    const words = { refused: "said no" };
    fc.assert(
      fc.property(fc.oneof(fc.string(), fc.constantFrom("constructor", "__proto__", "refused")), (code) => {
        expect(label(words, code)).toBe(code === "refused" ? "said no" : code);
      }),
    );
  });

  it("never throws on an arbitrary response", () => {
    fc.assert(fc.property(fc.anything(), (value) => void gateStatusSchema.safeParse(value)));
  });
});
