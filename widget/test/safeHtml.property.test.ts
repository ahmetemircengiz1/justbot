import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { renderAnswer } from "../src/lib/safeHtml";

const ALLOWED = new Set(["P", "BR", "UL", "OL", "LI", "STRONG", "EM", "A", "SUP"]);

// Strings rich in the characters the grammar and an attacker care about.
const markdownish = fc.string({
  unit: fc.constantFrom(..."ab <>/\"'=&*_[]()\\\n-1.Shttps://x.co javascript:@#!`~|".split(""), "<img src=x onerror=alert(1)>", "https://"),
  maxLength: 200,
});

function render(text: string): HTMLElement {
  const host = document.createElement("div");
  host.appendChild(
    renderAnswer(document, text, (id) => {
      const b = document.createElement("sup");
      b.textContent = id;
      return b;
    }),
  );
  return host;
}

describe("renderAnswer properties", () => {
  it("only ever makes the allowed elements, and no attribute beyond a link's", () => {
    fc.assert(
      fc.property(fc.oneof(markdownish, fc.string({ maxLength: 200 })), (text) => {
        const host = render(text);
        for (const el of Array.from(host.querySelectorAll("*"))) {
          expect(ALLOWED.has(el.tagName)).toBe(true);
          const names = el.getAttributeNames();
          if (el.tagName === "A") {
            expect(names.sort()).toEqual(["href", "referrerpolicy", "rel", "target"]);
            expect(el.getAttribute("href")?.startsWith("https://")).toBe(true);
          } else if (el.tagName === "OL") {
            expect(names.every((n) => n === "start")).toBe(true);
          } else {
            expect(names).toEqual([]);
          }
        }
      }),
      { numRuns: 300 },
    );
  });

  it("loses no letter of plain prose", () => {
    fc.assert(
      // Starts with a letter: "0. " opens a numbered list, whose number the browser draws (below).
      fc.property(fc.stringMatching(/^([a-zA-ZçğıöşüÇĞİÖŞÜ][a-zA-Z0-9çğıöşüÇĞİÖŞÜ ,.]{0,79})?$/), (text) => {
        expect(render(text).textContent?.replace(/\s+/g, " ").trim()).toBe(text.replace(/\s+/g, " ").trim());
      }),
    );
  });

  it("keeps the number a list starts with", () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 999_999_999 }), fc.stringMatching(/^[a-z ]{0,20}$/), (n, text) => {
        const list = render(`${n}. ${text}`).querySelector("ol");
        expect(Number(list?.getAttribute("start") ?? "1")).toBe(n);
        expect(list?.textContent?.trim()).toBe(text.trim());
      }),
    );
  });
});
