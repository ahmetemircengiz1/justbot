// Property tests of the institution settings helpers (#113, CON-031): the panel's format check is
// the server's (services/privacy/pii.py), the example always fits its template, and only what
// changed is sent.
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { formatExample, formatProblem, grantFormSchema, settingsPatch } from "../src/api/settings";

const template = fc.string({ unit: fc.constantFrom("#", "A", "2", "0", ".", "/", "-", "x", "Q"), maxLength: 40 });
/** Templates the server accepts, built rather than filtered: few random strings hold six digits, and
 * throwing the rest away took seconds. */
const accepted = fc
  .array(fc.constantFrom("#", "A", "2", "0", ".", "/", "-", "x", "Q"), { maxLength: 26 })
  .chain((extra) => fc.shuffledSubarray([..."######", ...extra], { minLength: extra.length + 6 }))
  .map((chars) => chars.join(""));
const anyText = fc.oneof(template, fc.string({ maxLength: 50 }));

/** The server's rule, written out independently. */
function serverAccepts(spec: string): boolean {
  return /^[#A-Za-z0-9./-]{1,32}$/.test(spec) && spec.split("#").length - 1 >= 6;
}

describe("the student number format", () => {
  it("is accepted exactly when the server would take it (blank clears)", () => {
    fc.assert(
      fc.property(anyText, (value) => {
        const spec = value.trim();
        expect(formatProblem(value) === null).toBe(spec === "" || serverAccepts(spec));
      }),
    );
  });

  it("its example matches the template it was made from", () => {
    fc.assert(
      fc.property(accepted, (spec) => {
        expect(serverAccepts(spec)).toBe(true);
        const example = formatExample(spec);
        expect([...example]).toHaveLength([...spec].length);
        [...spec].forEach((c, i) => {
          const e = example[i] ?? "";
          if (c === "#") expect(e).toMatch(/[0-9]/);
          else if (c === "A") expect(e).toMatch(/[A-Za-z]/);
          else expect(e).toBe(c);
        });
      }),
    );
  });
});

describe("the settings patch", () => {
  const current = fc.record({
    student_number_format: fc.option(accepted, { nil: null }),
    conversation_retention_days: fc.integer({ min: 1, max: 90 }),
    max_retention_days: fc.constant(90),
  });
  it("holds only the fields that changed; an unchanged form sends nothing", () => {
    fc.assert(
      fc.property(current, fc.string({ maxLength: 40 }), fc.integer({ min: 1, max: 90 }), (now, format, days) => {
        const patch = settingsPatch(now, { student_number_format: format, conversation_retention_days: days });
        const wanted = format.trim() || null;
        expect("student_number_format" in patch).toBe(wanted !== now.student_number_format);
        if ("student_number_format" in patch) expect(patch.student_number_format).toBe(wanted);
        expect("conversation_retention_days" in patch).toBe(days !== now.conversation_retention_days);
        const same = settingsPatch(now, { student_number_format: now.student_number_format ?? "", conversation_retention_days: now.conversation_retention_days });
        expect(same).toEqual({});
      }),
    );
  });
});

describe("the grant form", () => {
  it("never throws and keeps hours in 1..72", () => {
    fc.assert(
      fc.property(fc.string(), fc.double(), fc.string(), (email, hours, reason) => {
        const parsed = grantFormSchema.safeParse({ staff_email: email, scope: "metadata", hours, reason });
        if (parsed.success) expect(parsed.data.hours >= 1 && parsed.data.hours <= 72 && Number.isInteger(parsed.data.hours)).toBe(true);
      }),
    );
  });
});
