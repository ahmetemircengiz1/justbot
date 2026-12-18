// Property tests of the knowledge gaps list query and response schema (#114).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { GAP_STATUSES, gapQuery, gapsSchema, MAX_GAPS } from "../src/api/gaps";

describe("gapQuery", () => {
  it("always names the status and the limit, and the bot only when one is chosen, round-tripping any id", () => {
    fc.assert(
      fc.property(fc.constantFrom(...GAP_STATUSES), fc.string(), (status, botId) => {
        const params = new URLSearchParams(gapQuery(status, botId));
        expect(params.get("status")).toBe(status);
        expect(params.get("limit")).toBe(String(MAX_GAPS));
        expect(params.get("bot_id")).toBe(botId === "" ? null : botId);
        expect([...params.keys()].sort()).toEqual(botId === "" ? ["limit", "status"] : ["bot_id", "limit", "status"]);
      }),
    );
  });
});

describe("gapsSchema", () => {
  it("never throws on arbitrary input; whatever it accepts has a known status and whole counts", () => {
    fc.assert(
      fc.property(fc.anything(), (value) => {
        const parsed = gapsSchema.safeParse(value);
        if (parsed.success) {
          for (const g of parsed.data.items) {
            expect(GAP_STATUSES).toContain(g.status);
            expect(Number.isInteger(g.count) && g.count >= 0).toBe(true);
          }
        }
      }),
    );
  });
});
