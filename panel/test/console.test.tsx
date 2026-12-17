/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The test console (#109, Spec 05 section 6.1, API-060).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { href, parseRoute } from "../src/router";
import { fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BOT_ID = "bot_" + "C".repeat(22);
const DOC_ID = "doc_" + "D".repeat(22);
const BOT_PATH = `/institutions/${INSTITUTION.id}/bots/${BOT_ID}`;
const CONSOLE = `/i/${INSTITUTION.id}/bots/${BOT_ID}/console`;

const bot = (languages = ["tr"]) => ({
  id: BOT_ID, name: "Öğrenci İşleri Asistanı", slug: "ogrenci", description: "", topic_profile: "", sample_questions: [], languages,
  status: "draft", content_version: 1, published_version: null, settings: { announcement_ttl_days: 180, contact_info: "", top_k: null },
  created_at: "2026-12-16T08:00:00Z", updated_at: "2026-12-16T08:00:00Z",
});

const trace = {
  pipeline: "j2", query_class: null, cache_hit: false, prompt_version: "answer.v3", model_id: "fake-llm", tokens_in: 458, tokens_out: 7,
  ttft_ms: 120, total_ms: 940, timings_ms: { prepare: 1, search: 35, rerank: 410, prompt: 2 }, over_budget: ["rerank"],
  flags: ["guard_medium", "rerank_skipped"],
  passages: [
    { document_id: DOC_ID, document_title: "Lisans Yönetmeliği", ordinal: 12, score: 0.0163934, similarity: 0.91, rerank_score: 0.873 },
    { document_id: null, document_title: null, ordinal: null, score: 0.0158, similarity: null, rerank_score: null },
  ],
};
const answered = {
  answer: "Harç ücreti 1500 TL'dir [S1]. <b>kalın</b> [tıkla](javascript:alert(1))", refused: false, reason: null, refusal: null,
  citations: [
    { n: 1, id: "c1", title: "Lisans Yönetmeliği", article_no: "Madde 12", page: 4, date: null, url: "https://ogrenci.yildiz.edu.tr/yonetmelik", snippet: "Harç ücreti 1500 TL'dir." },
    { n: 2, id: "c2", title: "Duyuru", article_no: null, page: null, date: "2026-09-01", url: "javascript:alert(1)", snippet: null },
  ],
  pii_masked: true, language: "tr", trace,
};

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}, languages = ["tr"]) {
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BOT_PATH}`]: () => json(200, bot(languages)),
    [`GET ${BOT_PATH}/status-changes`]: () => json(200, { items: [] }),
    [`POST ${BOT_PATH}/console`]: () => json(200, answered),
    ...extra,
  });
}

function at(path: string, s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + path);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}

const posts = (s: ReturnType<typeof fakeServer>) => s.calls.filter((c) => c.method === "POST" && c.path === `${BOT_PATH}/console`);

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("the console route", () => {
  it("parses and builds its path", () => {
    expect(parseRoute(`/admin${CONSOLE}`)).toEqual({ name: "console", institutionId: INSTITUTION.id, botId: BOT_ID });
    expect(href({ name: "console", institutionId: INSTITUTION.id, botId: BOT_ID })).toBe(`/admin${CONSOLE}`);
    expect(parseRoute(`/admin/i/${INSTITUTION.id}/bots/nope/console`).name).not.toBe("console");
  });
});

describe("asking", () => {
  it("sends the question, shows the answer as plain text, the citations and the trace", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(CONSOLE, s);
    expect(await screen.findByRole("heading", { name: "Öğrenci İşleri Asistanı · Test konsolu" })).toBeTruthy();
    await noViolations();
    await user.type(screen.getByLabelText("Soru"), "Harç ücreti ne kadar?");
    await user.click(screen.getByRole("button", { name: "Sor" }));
    const heading = await screen.findByRole("heading", { name: "Cevap" });
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(posts(s)[0]!.body).toEqual({ question: "Harç ücreti ne kadar?", language: "tr" });
    expect(posts(s)[0]!.headers["X-Justbot-CSRF"]).toBe("1");

    // The model's words stay words: no markup, no link from the answer.
    const answer = document.querySelector(".jb-answer")!;
    expect(answer.textContent).toContain("<b>kalın</b>");
    expect(answer.querySelector("b, a")).toBeNull();
    expect(screen.getByText("Sorudaki kişisel veriler maskelendi; model maskeli metni gördü.")).toBeTruthy();

    // A citation links only to http(s).
    const citations = document.querySelector(".jb-citations")!;
    expect(within(citations as HTMLElement).getByRole("link", { name: "Lisans Yönetmeliği" }).getAttribute("href")).toBe("https://ogrenci.yildiz.edu.tr/yonetmelik");
    expect([...citations.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(["https://ogrenci.yildiz.edu.tr/yonetmelik"]);
    expect(citations.textContent).toContain("Madde 12 · s. 4");

    // The trace: summary, timings with the over-budget stage, flags and the passages.
    expect(screen.getByText("answer.v3")).toBeTruthy();
    expect(screen.getByText("458 / 7")).toBeTruthy();
    const rerankRow = screen.getByText("rerank").closest("tr")!;
    expect(rerankRow.textContent).toContain("410 ms");
    expect(rerankRow.textContent).toContain("bütçeyi aştı");
    expect(screen.getByText("search").closest("tr")!.textContent).not.toContain("bütçeyi aştı");
    expect(screen.getByText("guard_medium, rerank_skipped")).toBeTruthy();
    const passage = screen.getByRole("link", { name: "Lisans Yönetmeliği · #12" });
    expect(passage.getAttribute("href")).toBe(`/admin/i/${INSTITUTION.id}/bots/${BOT_ID}/documents/${DOC_ID}`);
    expect(passage.closest("tr")!.textContent).toContain("0.0164");
    expect(screen.getByText("Artık bu botta olmayan parça").closest("tr")!.textContent).toContain("—");
    await noViolations();
  });

  it("checks the question first and sends nothing it would refuse", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(CONSOLE, s);
    await user.click(await screen.findByRole("button", { name: "Sor" }));
    expect(screen.getByText("Bir soru yazın.")).toBeTruthy();
    await user.type(screen.getByLabelText("Soru"), "   ");
    await user.click(screen.getByRole("button", { name: "Sor" }));
    expect(screen.getByText("Bir soru yazın.")).toBeTruthy();
    await user.clear(screen.getByLabelText("Soru"));
    await user.click(screen.getByLabelText("Soru"));
    await user.paste("ğ".repeat(1001));
    await user.click(screen.getByRole("button", { name: "Sor" }));
    expect(screen.getByText("Soru en çok 1000 karakter olabilir.")).toBeTruthy();
    expect(posts(s)).toHaveLength(0);
    await user.clear(screen.getByLabelText("Soru"));
    await user.paste("😀".repeat(1000)); // 1000 code points, 2000 UTF-16 units: allowed
    await user.click(screen.getByRole("button", { name: "Sor" }));
    await waitFor(() => expect(posts(s)).toHaveLength(1));
  });

  it("shows a refusal with its suggestions, and the server's refusals in its own words", async () => {
    const user = userEvent.setup();
    const refusal = {
      ...answered, answer: "Bu soruya kaynaklarda cevap bulamadım.", refused: true, reason: "no_answer", citations: [], pii_masked: false,
      refusal: { message: "Bu soruya kaynaklarda cevap bulamadım.", contact_heading: "İletişim", contact_info: "oidb@uni.edu.tr", suggestions_heading: "Şunlara bakabilirsiniz", suggestions: [{ title: "Yurt Yönergesi", document_id: DOC_ID, url: null, excerpt: "Yurt başvurusu Eylül'de." }] },
    };
    let calls = 0;
    const s = server("editor", {
      [`POST ${BOT_PATH}/console`]: () => (++calls === 1 ? json(200, refusal) : problem(429, "rate_limited", "Çok fazla istek; biraz sonra yeniden deneyin.")),
    });
    at(CONSOLE, s);
    await user.type(await screen.findByLabelText("Soru"), "Yemekhane menüsü?");
    await user.click(screen.getByRole("button", { name: "Sor" }));
    expect(await screen.findByRole("heading", { name: "Cevap verilmedi (no_answer)" })).toBeTruthy();
    expect(screen.getByText("Yurt Yönergesi")).toBeTruthy();
    expect(screen.getByText("oidb@uni.edu.tr")).toBeTruthy();
    expect(screen.getByText("Atıf yok.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Sor" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Çok fazla istek; biraz sonra yeniden deneyin.");
  });

  it("offers the bot's languages when it has two", async () => {
    const user = userEvent.setup();
    const s = server("editor", {}, ["tr", "en"]);
    at(CONSOLE, s);
    await user.selectOptions(await screen.findByLabelText("Varsayılan dil"), "en");
    await user.type(screen.getByLabelText("Soru"), "What is the fee?");
    await user.click(screen.getByRole("button", { name: "Sor" }));
    await waitFor(() => expect(posts(s)[0]?.body).toEqual({ question: "What is the fee?", language: "en" }));
    // The answer's language is the one the server reports, not the picked fallback.
    const used = (await screen.findByText("Cevap dili")).nextElementSibling!;
    expect(used.textContent).toBe("Türkçe");
  });
});

describe("who may use it (API-060)", () => {
  it("shows a viewer no form, and no console link on the bot page", async () => {
    const s = server("viewer");
    const view = at(CONSOLE, s);
    expect(await screen.findByText("Test konsolu editörler ve sahipler içindir.")).toBeTruthy();
    expect(screen.queryByLabelText("Soru")).toBeNull();
    view.unmount();
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    await screen.findByRole("link", { name: "Kaynaklar" });
    expect(screen.queryByRole("link", { name: "Test konsolu" })).toBeNull();
    expect(posts(s)).toHaveLength(0);
  });

  it("links an editor from the bot page to the console", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    await user.click(await screen.findByRole("link", { name: "Test konsolu" }));
    expect(await screen.findByRole("heading", { name: "Öğrenci İşleri Asistanı · Test konsolu" })).toBeTruthy();
    expect(window.location.pathname).toBe(`/admin${CONSOLE}`);
  });
});
