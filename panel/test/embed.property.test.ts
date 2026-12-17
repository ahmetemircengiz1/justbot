// The embed snippet and the QR helpers (#110): property tests (fast-check).
import fc from "fast-check";
import qrcode from "qrcode-generator";
import { describe, expect, it } from "vitest";
import { contrastOnWhite, siteOrigin, widgetFormSchema } from "../src/api/schemas";
import { attribute, embedSnippet, qrModules, qrPath } from "../src/lib/embed";

describe("attribute", () => {
  it("never lets a value end the attribute or open a tag, and round-trips through the parser", () => {
    fc.assert(
      fc.property(fc.string(), (value) => {
        const out = attribute(value);
        expect(out).not.toMatch(/["<>]/);
        const parsed = new DOMParser().parseFromString(`<p data-x="${out}"></p>`, "text/html");
        expect(parsed.querySelector("p")?.getAttribute("data-x")).toBe(value);
      }),
    );
  });
});

describe("embedSnippet", () => {
  it("is one script element whose attributes are exactly the values given", () => {
    fc.assert(
      fc.property(fc.string(), fc.string(), fc.string(), fc.string(), (src, integrity, widget, key) => {
        const html = embedSnippet({ script_url: src, integrity }, widget, key);
        const doc = new DOMParser().parseFromString(html, "text/html");
        const scripts = doc.querySelectorAll("script");
        expect(scripts).toHaveLength(1);
        const s = scripts[0]!; // eslint-disable-line @typescript-eslint/no-non-null-assertion
        expect(s.getAttribute("src")).toBe(src);
        expect(s.getAttribute("integrity")).toBe(integrity);
        expect(s.getAttribute("data-widget")).toBe(widget);
        expect(s.getAttribute("data-key")).toBe(key);
        expect(s.getAttribute("crossorigin")).toBe("anonymous");
        expect(s.hasAttribute("async")).toBe(true);
        expect(s.textContent).toBe("");
      }),
    );
  });
});

describe("qr", () => {
  it("draws exactly the library's dark modules, inside the quiet zone", () => {
    fc.assert(
      fc.property(fc.webUrl(), (url) => {
        const modules = qrModules(url);
        const reference = qrcode(0, "M");
        reference.addData(url, "Byte");
        reference.make();
        const size = reference.getModuleCount();
        expect(modules).toHaveLength(size);
        let dark = 0;
        for (let r = 0; r < size; r++) for (let c = 0; c < size; c++) if (reference.isDark(r, c)) dark++;
        const path = qrPath(modules);
        const cells = [...path.matchAll(/M(\d+) (\d+)h1v1h-1z/g)];
        expect(cells).toHaveLength(dark);
        expect(cells.map((m) => m[0]).join("")).toBe(path);
        for (const m of cells) {
          const [x, y] = [Number(m[1]) - 4, Number(m[2]) - 4];
          expect(reference.isDark(y, x)).toBe(true);
        }
      }),
      { numRuns: 30 },
    );
  });
});

describe("siteOrigin", () => {
  it("accepts a bare origin, with or without a trailing slash, and nothing with a path, query or credentials", () => {
    fc.assert(
      fc.property(fc.webUrl({ withQueryParameters: true, withFragments: true }), (url) => {
        const out = siteOrigin(url);
        const parsed = new URL(url);
        const bare = parsed.pathname === "/" && !parsed.search && !parsed.hash && !parsed.username && !parsed.password;
        // What the server accepts (canonical_origin): https, or http on localhost only; no IPv6.
        const allowed = (parsed.protocol === "https:" || ["localhost", "127.0.0.1"].includes(parsed.hostname)) && !parsed.hostname.includes("[");
        if (out !== null) {
          expect(bare && allowed).toBe(true);
          expect(out).toBe(parsed.origin);
        }
        if (allowed) {
          expect(siteOrigin(parsed.origin)).toBe(parsed.origin);
          expect(siteOrigin(parsed.origin + "/")).toBe(parsed.origin);
        } else {
          expect(siteOrigin(parsed.origin)).toBeNull();
        }
      }),
    );
    expect(siteOrigin("http://localhost:5173")).toBe("http://localhost:5173");
    const host = ("a".repeat(60) + ".").repeat(4) + "edu"; // 247 characters
    expect(siteOrigin("https://" + host)).toBe("https://" + host); // 255: the server's limit
    expect(siteOrigin("https://b" + host)).toBeNull();
    for (const bad of ["http://x.edu", "https://[::1]", "https://öğr.edu", "ftp://x.edu", "javascript:alert(1)", "https://u:p@x.edu", "https://x.edu/path", "x.edu", ""]) expect(siteOrigin(bad)).toBeNull();
  });
});

describe("contrastOnWhite", () => {
  it("is between 1 and 21, white is 1 and black is 21", () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 0xffffff }), (n) => {
        const ratio = contrastOnWhite("#" + n.toString(16).padStart(6, "0"));
        expect(ratio).toBeGreaterThanOrEqual(1 - 1e-9);
        expect(ratio).toBeLessThanOrEqual(21 + 1e-9);
      }),
    );
    expect(contrastOnWhite("#FFFFFF")).toBeCloseTo(1);
    expect(contrastOnWhite("#000000")).toBeCloseTo(21);
    expect(contrastOnWhite("#1F4E79")).toBeGreaterThan(4.5);
    expect(contrastOnWhite("nope")).toBe(1);
  });
});

describe("the privacy link", () => {
  it("is sent as printable ASCII without spaces, whatever https address was typed", () => {
    const schema = widgetFormSchema({ allowance: 50, hours: 24 });
    const base = { name: "W", allowed_origins: [], primary_color: "#1F4E79", position: "right", default_language: "tr", question_allowance: null, question_window_hours: null, direct_access: false, status: "active", bot_ids: [] };
    fc.assert(
      fc.property(fc.webUrl({ validSchemes: ["https"], withQueryParameters: true, withFragments: true }), fc.string({ unit: "grapheme", maxLength: 20 }), (url, tail) => {
        const parsed = schema.safeParse({ ...base, privacy_url: url + tail });
        if (parsed.success && parsed.data.privacy_url !== "") {
          expect(parsed.data.privacy_url).toMatch(/^https:[\x21-\x7e]+$/);
          expect(parsed.data.privacy_url.length).toBeLessThanOrEqual(500);
        }
      }),
    );
  });
});
