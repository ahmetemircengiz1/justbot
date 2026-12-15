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
      fc.property(fc.stringMatching(/^[a-zA-Z0-9çğıöşüÇĞİÖŞÜ ,.]{0,80}$/), (text) => {
        expect(render(text).textContent?.replace(/\s+/g, " ").trim()).toBe(text.replace(/\s+/g, " ").trim());
      }),
    );
  });
});
