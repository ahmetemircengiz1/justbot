// The line-list and host name helpers of the #115 forms (property tests, fast-check).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { cleanHostname, listLines } from "../src/lib/lists";

describe("listLines", () => {
  it("keeps every non-empty trimmed line once, in order, within the limits", () => {
    fc.assert(
      fc.property(fc.array(fc.string({ maxLength: 30 }), { maxLength: 20 }), fc.integer({ min: 0, max: 25 }), (lines, max) => {
        const result = listLines(lines.join("\n"), max, 20);
        const wanted = [...new Set(lines.map((l) => l.trim()).filter(Boolean))];
        if (result.ok) {
          expect(result.items).toEqual(wanted);
          expect(result.items.length).toBeLessThanOrEqual(max);
          for (const item of result.items) expect(item.length).toBeLessThanOrEqual(20);
        } else if (result.error === "too_many") {
          expect(wanted.length).toBeGreaterThan(max);
        } else {
          expect(wanted.some((item) => item.length > 20)).toBe(true);
        }
      }),
    );
  });

  it("is the same for any line ending", () => {
    fc.assert(
      fc.property(fc.array(fc.stringMatching(/^[a-z/.]{0,10}$/), { maxLength: 10 }), (lines) => {
        expect(listLines(lines.join("\r\n"), 50, 200)).toEqual(listLines(lines.join("\n"), 50, 200));
      }),
    );
  });
});

describe("cleanHostname", () => {
  it("never accepts a scheme, path, port, space or upper case in what it returns", () => {
    fc.assert(
      fc.property(fc.string({ maxLength: 60 }), (text) => {
        const host = cleanHostname(text);
        if (host !== null) {
          expect(host).toMatch(/^[a-z0-9.-]+$/);
          expect(host.includes("..")).toBe(false);
          expect(host.length).toBeLessThanOrEqual(253);
          expect(cleanHostname(host)).toBe(host);
        }
      }),
    );
  });

  it("takes plain host names and refuses the rest", () => {
    expect(cleanHostname(" WWW.Yildiz.edu.tr. ")).toBe("www.yildiz.edu.tr");
    for (const bad of ["yildiz", "https:" + "//yildiz.edu.tr", "yildiz.edu.tr/x", "-a.edu.tr", "a..tr", "a.tr:80"]) {
      expect(cleanHostname(bad)).toBeNull();
    }
  });

  it("turns an internationalised name into punycode and refuses one with a path or port", () => {
    expect(cleanHostname("öğrenci.ytü.edu.tr")).toBe("xn--renci-iua10a.xn--yt-yka.edu.tr");
    expect(cleanHostname("İSTANBUL.EDU.TR")).toBe("istanbul.edu.tr");
    expect(cleanHostname("YILDIZ.EDU.TR")).toBe("yildiz.edu.tr");
    for (const bad of ["i\u0307stanbul.edu.tr", "öğrenci.edu.tr/x", "öğrenci.edu.tr:80", "ö@x.tr", "ö ğ.tr"]) {
      expect(cleanHostname(bad)).toBeNull();
    }
  });
});
