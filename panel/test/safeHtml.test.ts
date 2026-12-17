// The note preview renderer (frontend rules: the panel's only markup builder; SEC-026).
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { MAX_QUOTE_DEPTH, noteProblem, renderNote } from "../src/lib/safeHtml";

const ALLOWED_TAGS = new Set(["P", "H3", "H4", "H5", "H6", "UL", "OL", "LI", "BLOCKQUOTE", "PRE", "CODE", "STRONG", "EM", "A", "HR"]);

function render(markdown: string): HTMLDivElement {
  const box = document.createElement("div");
  box.appendChild(renderNote(document, markdown));
  return box;
}

describe("renderNote", () => {
  it("draws the note subset", () => {
    const box = render(
      "# Yaz okulu\n\nBaşvuru **15 Haziran**'da başlar, *ücretsizdir*.\n\n- Belge `A4`\n- [Takvim](https://ogrenci.yildiz.edu.tr/takvim)\n\n1. bir\n2. iki\n\n> Not: değişebilir\n\n---\n\n```\nkod <b>\n```",
    );
    expect(box.querySelector("h3")?.textContent).toBe("Yaz okulu");
    expect(box.querySelector("strong")?.textContent).toBe("15 Haziran");
    expect(box.querySelector("em")?.textContent).toBe("ücretsizdir");
    expect([...box.querySelectorAll("ul li")].map((li) => li.textContent)).toEqual(["Belge A4", "Takvim"]);
    expect(box.querySelectorAll("ol li")).toHaveLength(2);
    const link = box.querySelector("a");
    expect(link?.getAttribute("href")).toBe("https://ogrenci.yildiz.edu.tr/takvim");
    expect(link?.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    expect(box.querySelector("blockquote p")?.textContent).toBe("Not: değişebilir");
    expect(box.querySelector("hr")).not.toBeNull();
    expect(box.querySelector("pre code")?.textContent).toBe("kod <b>");
    expect(box.querySelector("b")).toBeNull();
  });

  it("never makes markup from text, and links only to http(s), mailto and tel", () => {
    const box = render('<img src=x onerror=alert(1)> [x](javascript:alert(1)) [y](data:text/html,1) <a href="https://e.com">z</a> [t](tel:+902123835555)');
    expect(box.querySelector("img")).toBeNull();
    expect([...box.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(["tel:+902123835555"]);
    expect(box.textContent).toContain("<img src=x onerror=alert(1)>");
    expect(box.textContent).toContain("x"); // a refused link keeps its label as text
  });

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

  it("lets a link target hold balanced parentheses", () => {
    const box = render("[Madde](https://tr.wikipedia.org/wiki/Y%C3%B6netmelik_(hukuk)) ve [k](javascript:alert(1)) sonra");
    expect(box.querySelector("a")?.getAttribute("href")).toBe("https://tr.wikipedia.org/wiki/Y%C3%B6netmelik_(hukuk)");
    expect(box.textContent).toBe("Madde ve k sonra");
  });

  it("nests quotes at most MAX_QUOTE_DEPTH deep; a line of 15,000 '>' renders (#108 review round 1)", () => {
    const box = render(">".repeat(15000) + " derin");
    let depth = 0;
    for (let el: Element | null = box.querySelector("blockquote"); el; el = el.querySelector(":scope > blockquote")) depth += 1;
    expect(depth).toBe(MAX_QUOTE_DEPTH);
    expect(box.textContent).toContain("derin");
    expect(render("> > iki\n> bir").querySelectorAll("blockquote")).toHaveLength(2);
  });

  it("draws headings in linear time and keeps a closing run of '#' out (#108 review round 2)", () => {
    const start = performance.now();
    render("# a" + " ".repeat(5000) + "b\n- " + " ".repeat(5000) + "\u2028\n> " + " ".repeat(5000) + "\u2028");
    expect(performance.now() - start).toBeLessThan(1000); // the backtracking pattern took about 30 s here
    expect(render("## Başlık ##").querySelector("h4")?.textContent).toBe("Başlık");
    expect(render("# C#").querySelector("h3")?.textContent).toBe("C#");
    expect(render("#    Kayıt   ").querySelector("h3")?.textContent).toBe("Kayıt");
    expect(render("- madde\u2028devam").querySelector("li")?.textContent).toBe("madde\u2028devam");
  });

  it("keeps plain text whole", () => {
    fc.assert(
      fc.property(fc.stringMatching(/^[A-Za-z0-9çğıöşüÇĞİÖŞÜ ,.]{1,80}$/), (text) => {
        fc.pre(text.trim().length > 0 && !/^\s*\d+[.)]\s/.test(text));
        expect(render(text).textContent).toBe(text.trim());
      }),
    );
  });
});

describe("noteProblem mirrors the server's note rules", () => {
  it("refuses raw HTML, images and other link schemes", () => {
    expect(noteProblem("Merhaba <b>dünya</b>")).toBe("rawHtml");
    expect(noteProblem("<!-- yorum -->")).toBe("rawHtml");
    expect(noteProblem("![logo](https://x.edu.tr/a.png)")).toBe("image");
    expect(noteProblem("[a](javascript:alert(1))")).toBe("linkScheme");
    expect(noteProblem("[a]: ftp://x")).toBe("linkScheme");
    expect(noteProblem("[a](<>)")).toBe("linkScheme");
    expect(noteProblem("2 < 3 ve [site](HTTPS://yildiz.edu.tr), [e](mailto:a@b.c), [t](tel:1)")).toBeNull();
  });
});
