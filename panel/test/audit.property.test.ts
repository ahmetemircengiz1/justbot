/* eslint-disable @typescript-eslint/no-non-null-assertion -- a valid day always has a start; a null fails the test either way */
// Property tests for the audit log screen's helpers (#113, CON-031).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { auditFilterFields, auditQuery, localDayStart, type AuditFilters } from "../src/api/schemas";
import { messages } from "../src/i18n";
import { actionLabel, metadataLine } from "../src/pages/Audit";

const pad = (n: number, width: number) => String(n).padStart(width, "0");
const validDay = fc.date({ min: new Date(1000, 0, 1), max: new Date(9999, 11, 31), noInvalidDate: true }).map(
  (d) => `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1, 2)}-${pad(d.getDate(), 2)}`,
);

describe("localDayStart", () => {
  it("starts the chosen local day, and the next one 23 to 25 hours later", () => {
    fc.assert(
      fc.property(validDay, (day) => {
        const start = new Date(localDayStart(day)!);
        const next = new Date(localDayStart(day, 1)!);
        expect(`${pad(start.getFullYear(), 4)}-${pad(start.getMonth() + 1, 2)}-${pad(start.getDate(), 2)}`).toBe(day);
        expect(start.getHours()).toBe(0);
        const hours = (next.getTime() - start.getTime()) / 3_600_000;
        expect(hours).toBeGreaterThanOrEqual(23);
        expect(hours).toBeLessThanOrEqual(25);
      }),
    );
  });

  it("refuses anything that is not a real day, without throwing", () => {
    fc.assert(
      fc.property(fc.string(), (text) => {
        const out = localDayStart(text);
        if (out !== null) expect(text).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      }),
    );
    for (const bad of ["2026-02-30", "2026-13-01", "2026-00-10", "0050-01-01", "2026-1-01", " 2026-01-01"]) expect(localDayStart(bad)).toBeNull();
  });
});

describe("audit filters", () => {
  const filters = fc.record({
    category: fc.constantFrom("", "member", "widget") as fc.Arbitrary<AuditFilters["category"]>,
    actor: fc.oneof(fc.constant(""), fc.string()),
    since: fc.oneof(fc.constant(""), validDay, fc.string()),
    until: fc.oneof(fc.constant(""), validDay, fc.string()),
  });

  it("send only what is set and valid; until covers the last day whole", () => {
    fc.assert(
      fc.property(filters, fc.option(fc.string(), { nil: null }), (f, cursor) => {
        const fields = auditFilterFields(f);
        expect("action" in fields).toBe(f.category !== "");
        expect("actor" in fields).toBe(f.actor !== "");
        expect(fields.since).toBe(f.since ? (localDayStart(f.since) ?? undefined) : undefined);
        expect(fields.until).toBe(f.until ? (localDayStart(f.until, 1) ?? undefined) : undefined);
        const query = new URLSearchParams(auditQuery(f, cursor, 50));
        expect(query.get("limit")).toBe("50");
        expect(query.get("cursor")).toBe(cursor || null);
        expect(query.get("actor")).toBe(f.actor || null); // round-trips whatever it holds
      }),
    );
  });
});

describe("display helpers", () => {
  it("an action name is always a string, even a prototype key", () => {
    fc.assert(
      fc.property(fc.oneof(fc.string(), fc.constantFrom("constructor", "__proto__", "toString", "hasOwnProperty")), (action) => {
        for (const lang of ["tr", "en"] as const) {
          const label = actionLabel(action, messages[lang].auditActions);
          expect(typeof label).toBe("string");
          if (!Object.hasOwn(messages[lang].auditActions, action)) expect(label).toBe(action);
        }
      }),
    );
  });

  it("metadata becomes one line in key order, whatever the values", () => {
    fc.assert(
      fc.property(fc.dictionary(fc.string(), fc.jsonValue()), (metadata) => {
        const line = metadataLine(metadata);
        expect(typeof line).toBe("string");
        const keys = Object.keys(metadata).sort();
        let at = 0;
        for (const key of keys) {
          const found = line.indexOf(`${key}: `, at);
          expect(found).toBeGreaterThanOrEqual(0);
          at = found;
        }
      }),
    );
  });

  it("both languages name the same actions and categories", () => {
    expect(Object.keys(messages.en.auditActions).sort()).toEqual(Object.keys(messages.tr.auditActions).sort());
    expect(Object.keys(messages.en.auditCategories).sort()).toEqual(Object.keys(messages.tr.auditCategories).sort());
  });
});
