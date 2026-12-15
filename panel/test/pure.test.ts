// Properties of the panel's input handling (CON-031): routes, language choice, codes.
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { normalizeCode, totpFormSchema } from "../src/api/schemas";
import { groups } from "../src/auth/MfaEnroll";
import { initialLang } from "../src/i18n";
import { href, parseRoute } from "../src/router";

const ID = "inst_" + "A".repeat(22);

describe("the router", () => {
  it("knows its screens", () => {
    expect(parseRoute("/admin")).toEqual({ name: "home" });
    expect(parseRoute("/admin/")).toEqual({ name: "home" });
    expect(parseRoute("/admin/account/sessions")).toEqual({ name: "sessions" });
    expect(parseRoute(`/admin/i/${ID}`)).toEqual({ name: "institution", institutionId: ID });
    for (const bad of ["/admin/i/bot_" + "A".repeat(22), "/admin/i/inst_short", "/administrator", "/w/x", `/admin/i/${ID}/x`]) {
      expect(parseRoute(bad)).toEqual({ name: "notFound" });
    }
  });

  it("never throws, and every route it gives round-trips through its address", () => {
    fc.assert(
      fc.property(fc.string(), fc.webPath(), (raw, path) => {
        for (const input of [raw, path, "/admin" + path]) {
          const route = parseRoute(input);
          if (route.name !== "notFound") expect(parseRoute(href(route))).toEqual(route);
          if (route.name === "institution") expect(route.institutionId).toMatch(/^inst_[0-9A-Za-z]{22}$/);
        }
      }),
    );
  });
});

describe("the language", () => {
  it("is always tr or en: the saved choice first, then the browser's", () => {
    const store = (value: string | null) => ({ getItem: () => value });
    expect(initialLang(store("en"), ["tr-TR"])).toBe("en");
    expect(initialLang(store(null), ["de-DE", "en-US"])).toBe("en");
    expect(initialLang(store("xx"), ["de"])).toBe("tr");
    expect(initialLang({ getItem: () => { throw new Error("blocked"); } }, ["en"])).toBe("en");
    expect(initialLang(null, [])).toBe("tr");
    fc.assert(
      fc.property(fc.option(fc.string()), fc.array(fc.string()), (saved, langs) => {
        expect(["tr", "en"]).toContain(initialLang(store(saved), langs));
      }),
    );
  });
});

describe("verification codes", () => {
  it("accept six digits however they are spaced, and nothing else", () => {
    expect(totpFormSchema.safeParse({ code: normalizeCode("123 456") }).success).toBe(true);
    expect(totpFormSchema.safeParse({ code: normalizeCode("123-456") }).success).toBe(true);
    fc.assert(
      fc.property(fc.string(), (raw) => {
        const ok = totpFormSchema.safeParse({ code: normalizeCode(raw) }).success;
        expect(ok).toBe(/^[0-9]{6}$/.test(raw.replace(/[\s-]/g, "")));
      }),
    );
  });

  it("show a secret in groups of four without changing it", () => {
    fc.assert(
      fc.property(fc.stringMatching(/^[A-Z2-7]{0,64}$/), (secret) => {
        expect(groups(secret).replace(/ /g, "")).toBe(secret);
      }),
    );
  });
});
