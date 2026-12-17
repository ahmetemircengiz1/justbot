// The conversation list's query string and link check (#111): any filter set and cursor round-trip.
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { conversationQuery } from "../src/api/schemas";
import { webAddress } from "../src/lib/web";

const filters = fc.record({ botId: fc.oneof(fc.constant(""), fc.string({ maxLength: 40 })), thumbsDown: fc.boolean(), refused: fc.boolean() });

describe("conversationQuery", () => {
  it("carries exactly the set filters and the cursor, nothing else", () => {
    fc.assert(
      fc.property(filters, fc.option(fc.string({ maxLength: 128 }), { nil: null }), fc.integer({ min: 1, max: 100 }), (f, cursor, limit) => {
        const q = new URLSearchParams(conversationQuery(f, cursor, limit));
        expect(q.get("order")).toBe("newest");
        expect(q.get("limit")).toBe(String(limit));
        expect(q.get("bot_id")).toBe(f.botId ? f.botId : null);
        expect(q.get("feedback")).toBe(f.thumbsDown ? "down" : null);
        expect(q.get("refused")).toBe(f.refused ? "true" : null);
        expect(q.get("cursor")).toBe(cursor ? cursor : null);
        const allowed = new Set(["order", "limit", "bot_id", "feedback", "refused", "cursor"]);
        expect([...q.keys()].every((k) => allowed.has(k))).toBe(true);
        expect(new Set(q.keys()).size).toBe([...q.keys()].length);
      }),
    );
  });
});

describe("webAddress", () => {
  it("passes only http(s) addresses", () => {
    fc.assert(
      fc.property(fc.oneof(fc.string(), fc.webUrl(), fc.constantFrom("javascript:alert(1)", "data:text/html,x", "HTTPS:" + "//a.b")), (value) => {
        const lower = value.toLowerCase();
        expect(webAddress(value)).toBe(lower.startsWith("https:" + "//") || lower.startsWith("http:" + "//"));
      }),
    );
    expect(webAddress(null)).toBe(false);
  });
});
