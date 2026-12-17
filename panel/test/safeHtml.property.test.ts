// Properties of the note preview renderer (CON-031): whatever the input, it builds only the
// allowed elements, links only to http(s)/mailto/tel, and loses no plain text (SEC-026).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { noteProblem, renderNote } from "../src/lib/safeHtml";

const ALLOWED_TAGS = new Set(["P", "H3", "H4", "H5", "H6", "UL", "OL", "LI", "BLOCKQUOTE", "PRE", "CODE", "STRONG", "EM", "A", "HR"]);

function render(markdown: string): HTMLDivElement {
  const box = document.createElement("div");
  box.appendChild(renderNote(document, markdown));
  return box;
}

describe("renderNote, for any input", () => {
  it("for any input: only allowed elements, no attributes but a safe href and rel/target", () => {
    fc.assert(
      fc.property(fc.string({ maxLength: 400 }), (markdown) => {
        const box = render(markdown);
        for (const el of box.querySelectorAll("*")) {
          expect(ALLOWED_TAGS.has(el.tagName)).toBe(true);
          for (const attr of el.getAttributeNames()) {
            expect(el.tagName === "A" && ["href", "rel", "target"].includes(attr)).toBe(true);
          }
          if (el.tagName === "A") expect(el.getAttribute("href")).toMatch(/^(https?:\/\/|mailto:|tel:)/i);
        }
      }),
    );
  });

  it("keeps plain text whole", () => {
    fc.assert(
      fc.property(fc.stringMatching(/^[A-Za-z0-9çğıöşüÇĞİÖŞÜ ,.]{1,80}$/), (text) => {
        fc.pre(text.trim().length > 0 && !/^\s*\d+[.)]\s/.test(text));
        expect(render(text).textContent).toBe(text.trim());
      }),
    );
  });

  it("noteProblem never throws and names one of its known problems", () => {
    fc.assert(
      fc.property(fc.string({ maxLength: 400 }), (markdown) => {
        expect([null, "rawHtml", "image", "linkScheme"]).toContain(noteProblem(markdown));
      }),
    );
  });
});
