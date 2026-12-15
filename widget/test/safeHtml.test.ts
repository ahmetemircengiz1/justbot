import { describe, expect, it } from "vitest";
import { renderAnswer, safeUrl } from "../src/lib/safeHtml";

function html(text: string, known: string[] = ["S1", "S2", "S3"]): string {
  const host = document.createElement("div");
  host.appendChild(
    renderAnswer(document, text, (id) => {
      if (!known.includes(id)) return null;
      const b = document.createElement("sup");
      b.textContent = id.slice(1);
      return b;
    }),
  );
  return host.innerHTML;
}

describe("the renderer's contract (SEC-024, SEC-026)", () => {
  it("never turns markup in an answer into elements", () => {
    const out = html("<img src=x onerror=alert(1)> <script>x</script> \\<b\\>kalın\\</b\\>");
    expect(out).not.toContain("<img");
    expect(out).not.toContain("<script");
    expect(out).not.toContain("<b>");
    expect(out).toContain("&lt;img");
  });

  it("links no bare address (no autolink literals)", () => {
    for (const text of ["https://evil.example/x", "www\\.evil\\.com", "a@b.co", "\\<https://x.co\\>"]) {
      expect(html(text)).not.toContain("<a");
    }
  });

  it("links only https targets without credentials or ports", () => {
    expect(html("[Form](https://ogrenci.ytu.edu.tr/form)")).toContain('<a href="https://ogrenci.ytu.edu.tr/form"');
    for (const target of ["javascript:alert(1)", "http://x.co", "https://u:p@x.co", "https://x.co:8443/a", "data:text/html,x", "//x.co"]) {
      const out = html(`[tıkla](${target})`);
      expect(out).not.toContain("<a");
      expect(out).toContain("tıkla");
    }
  });

  it("opens links apart, without a referrer", () => {
    const out = html("[x](https://ytu.edu.tr)");
    expect(out).toContain('rel="noopener noreferrer nofollow"');
    expect(out).toContain('referrerpolicy="no-referrer"');
  });

  it("reads emphasis, lists and line breaks", () => {
    expect(html("**Harç** ücreti *1500 TL*")).toBe("<p><strong>Harç</strong> ücreti <em>1500 TL</em></p>");
    expect(html("- bir\n- iki")).toBe("<ul><li>bir</li><li>iki</li></ul>");
    expect(html("3. üç\n4. dört")).toBe('<ol start="3"><li>üç</li><li>dört</li></ol>');
    expect(html("satır\nalt satır")).toBe("<p>satır<br>alt satır</p>");
    expect(html("bir\n\niki")).toBe("<p>bir</p><p>iki</p>");
  });

  it("keeps an underscore inside a word and an unclosed star as text", () => {
    expect(html("dosya_adi_burada")).toBe("<p>dosya_adi_burada</p>");
    expect(html("5 * 3 = 15")).toBe("<p>5 * 3 = 15</p>");
  });

  it("reads an escaped marker right after an opener as text inside the emphasis", () => {
    expect(html("*\\*Not* önemli")).toBe("<p><em>*Not</em> önemli</p>");
    expect(html("**\\*\\*x**")).toBe("<p><strong>**x</strong></p>");
    expect(html("** a**")).toBe("<p>** a**</p>");
    expect(html("****")).toBe("<p>****</p>"); // no empty emphasis
  });

  it("turns backslash escapes back into their characters", () => {
    expect(html("a \\[b\\] \\(c\\) \\# \\! \\& d")).toBe("<p>a [b] (c) # ! &amp; d</p>");
  });

  it("makes badges of citations and keeps masks as text", () => {
    expect(html("Ücret 1500 TL [S1].")).toBe("<p>Ücret 1500 TL <sup>1</sup>.</p>");
    expect(html("[S1, S3]")).toBe("<p><sup>1</sup><sup>3</sup></p>");
    expect(html("[S1-S3]")).toBe("<p><sup>1</sup><sup>2</sup><sup>3</sup></p>");
    expect(html("[S2, madde 4]")).toBe("<p><sup>2</sup></p>");
    expect(html("Bize [TELEFON] üzerinden ulaşın")).toBe("<p>Bize [TELEFON] üzerinden ulaşın</p>");
    expect(html("[S9]")).toBe("<p>[S9]</p>"); // not a source of this answer
  });

  it("does not expand an absurd citation range", () => {
    expect(html("[S1-S9999]", [])).toBe("<p>[S1-S9999]</p>");
  });
});

describe("safeUrl", () => {
  it("accepts only plain https", () => {
    expect(safeUrl("https://ytu.edu.tr/a?b=1")).toBe("https://ytu.edu.tr/a?b=1");
    expect(safeUrl(" https://ytu.edu.tr ")).toBe("https://ytu.edu.tr/");
    expect(safeUrl("HTTPS://ytu.edu.tr")).toBeNull();
    expect(safeUrl("https://ytu.edu.tr/a b")).toBeNull();
  });
});
