// Properties of the panel's input handling (CON-031): routes, language choice, codes.
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { botFormSchema, normalizeCode, questionLines, totpFormSchema } from "../src/api/schemas";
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
    const BOT = "bot_" + "B".repeat(22);
    expect(parseRoute(`/admin/i/${ID}/bots`)).toEqual({ name: "bots", institutionId: ID });
    expect(parseRoute(`/admin/i/${ID}/bots/${BOT}`)).toEqual({ name: "bot", institutionId: ID, botId: BOT });
    for (const bad of [
      "/admin/i/bot_" + "A".repeat(22),
      "/admin/i/inst_short",
      "/administrator",
      "/w/x",
      `/admin/i/${ID}/x`,
      `/admin/i/${ID}/bots/${ID}`,
      `/admin/i/${ID}/bots/bot_short`,
      `/admin/i/${ID}/bots/${BOT}/x`,
    ]) {
      expect(parseRoute(bad)).toEqual({ name: "notFound" });
    }
  });

  it("never throws, and every route it gives round-trips through its address", () => {
    fc.assert(
      fc.property(fc.string(), fc.webPath(), (raw, path) => {
        for (const input of [raw, path, "/admin" + path]) {
          const route = parseRoute(input);
          if (route.name !== "notFound") expect(parseRoute(href(route))).toEqual(route);
          if ("institutionId" in route) expect(route.institutionId).toMatch(/^inst_[0-9A-Za-z]{22}$/);
          if (route.name === "bot") expect(route.botId).toMatch(/^bot_[0-9A-Za-z]{22}$/);
        }
      }),
    );
  });
});

describe("the bot form (#107)", () => {
  const valid = {
    name: "Asistan",
    slug: "asistan",
    description: "",
    topic_profile: "",
    sample_questions: [],
    languages: ["tr"],
    contact_info: "",
    announcement_ttl_days: 180,
    top_k: null,
  };

  it("takes one question per non-blank line, trimmed", () => {
    expect(questionLines(" Staj ne zaman?\r\n\n  Burs?  \n")).toEqual(["Staj ne zaman?", "Burs?"]);
    fc.assert(
      fc.property(fc.string(), (text) => {
        const lines = questionLines(text);
        for (const line of lines) expect(line).toBe(line.trim());
        expect(lines.every((l) => l.length > 0 && !l.includes("\n"))).toBe(true);
        expect(questionLines(lines.join("\n"))).toEqual(lines); // idempotent
      }),
    );
  });

  it("accepts only what the server accepts for the bounded fields", () => {
    fc.assert(
      fc.property(fc.oneof(fc.integer({ min: -5, max: 20 }), fc.constant(null)), fc.integer({ min: -10, max: 4000 }), fc.string({ maxLength: 70 }), (topK, ttl, slug) => {
        const parsed = botFormSchema.safeParse({ ...valid, top_k: topK, announcement_ttl_days: ttl, slug });
        const ok = (topK === null || (topK >= 4 && topK <= 10)) && ttl >= 1 && ttl <= 3650 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug.trim()) && slug.trim().length <= 63;
        expect(parsed.success).toBe(ok);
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
