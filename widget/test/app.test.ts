import axe from "axe-core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, StreamEvent, WidgetConfig } from "../src/api";
import { ApiError } from "../src/api";
import { ChatApp } from "../src/app";
import { en, tr } from "../src/i18n";
import type { SessionKeeper } from "../src/session";

const CONFIG: WidgetConfig = {
  id: "wdg_" + "A".repeat(22),
  name: "YTÜ Asistan",
  theme: { primary_color: "#0b57d0", on_primary: "#ffffff", position: "right", default_language: "tr" },
  privacy_url: "https://ytu.edu.tr/kvkk",
  auto_routing: false,
  direct_access: false,
  languages: ["tr", "en"],
  bots: [
    { id: "bot_" + "A".repeat(22), name: "Öğrenci İşleri", description: "Harç, kayıt", sample_questions: ["Harç ne kadar?"], languages: ["tr"] },
    { id: "bot_" + "B".repeat(22), name: "Kütüphane", description: "Ödünç", sample_questions: [], languages: ["tr"] },
  ],
  human_check: { mode: "invisible", site_key: "x" },
};

const MESSAGE = "msg_" + "M".repeat(22);
const CITATION = {
  id: "S1", citation_id: `${MESSAGE}.1`, n: 1, title: "Harç Yönergesi", article_no: "Madde 4",
  page: null, date: "2025-09-01", url: "https://ytu.edu.tr/harc", snippet: "1500 TL",
};

function fakeApi(events: StreamEvent[] | Error) {
  const calls: Record<string, unknown[]> = { ask: [], feedback: [], deleteConversation: [], source: [] };
  const api = {
    ask: vi.fn(async (_token: string, body: unknown, onEvent: (e: StreamEvent) => void) => {
      calls.ask!.push(body);
      if (events instanceof Error) throw events;
      for (const e of events) onEvent(e);
    }),
    feedback: vi.fn(async (_t: string, body: unknown) => void calls.feedback!.push(body)),
    deleteConversation: vi.fn(async (_t: string, id: string) => void calls.deleteConversation!.push(id)),
    source: vi.fn(async () => ({ ...CITATION, id: CITATION.citation_id })),
  };
  return { api: api as unknown as Api, calls };
}

const session = { token: async () => "tok", drop: vi.fn() } as unknown as SessionKeeper;

function mount(events: StreamEvent[] | Error, botId: string | null = CONFIG.bots[0]!.id) {
  const root = document.createElement("div");
  document.body.replaceChildren(root);
  const { api, calls } = fakeApi(events);
  const app = new ChatApp({ doc: document, root, api, config: CONFIG, session, lang: "tr", botId });
  app.render();
  return { app, root, calls };
}

const ANSWER: StreamEvent[] = [
  { name: "meta", data: { conversation_id: "cnv_" + "C".repeat(22), message_id: MESSAGE, bot: { id: "b", name: "x" } } },
  { name: "notice", data: { code: "pii_masked" } },
  { name: "delta", data: { text: "Harç **1500 TL** [S1]. <img src=x onerror=alert(1)>" } },
  { name: "citations", data: [CITATION] },
  { name: "done", data: { usage: { remaining: 2, resets_at: null }, refusal: false, cached: false } },
];

beforeEach(() => {
  document.body.replaceChildren();
});

describe("the hosted chat page", () => {
  it("offers the bot cards when no bot is chosen", () => {
    const { root } = mount([], null);
    const cards = root.querySelectorAll(".jb-card");
    expect(cards.length).toBe(2);
    expect(root.textContent).toContain(tr.chooseBot);
  });

  it("renders an answer with badges, source cards, the masking notice and the allowance", async () => {
    const { app, root, calls } = mount(ANSWER);
    await app.ask("Harç ne kadar?");
    expect(calls.ask![0]).toMatchObject({ message: "Harç ne kadar?", language: "tr" });
    const answer = root.querySelector(".jb-answer") as HTMLElement;
    expect(answer.querySelector("strong")?.textContent).toBe("1500 TL");
    expect(answer.querySelector("img")).toBeNull();
    expect(answer.textContent).toContain("<img src=x");
    const badge = answer.querySelector(".jb-badge") as HTMLElement;
    expect(badge.getAttribute("aria-label")).toBe("Kaynak 1: Harç Yönergesi");
    expect(root.querySelector(".jb-sources")?.textContent).toContain("Madde 4");
    expect(root.querySelectorAll(".jb-notice").length).toBe(1);
    expect(root.querySelector(".jb-status")?.textContent).toBe("Kalan soru hakkı: 2");
    expect(root.querySelector(".jb-feedback")).not.toBeNull();
  });

  it("shows the masking notice once per page", async () => {
    const { app, root } = mount(ANSWER);
    await app.ask("bir");
    await app.ask("iki");
    expect(root.querySelectorAll(".jb-notice").length).toBe(1);
  });

  it("continues the same conversation and can delete it after a confirmation", async () => {
    const { app, root, calls } = mount(ANSWER);
    await app.ask("bir");
    await app.ask("iki");
    expect(calls.ask![1]).toMatchObject({ conversation_id: "cnv_" + "C".repeat(22) });
    (root.querySelector(".jb-menu-button") as HTMLElement).click();
    const remove = Array.from(root.querySelectorAll(".jb-menu-item")).find((b) => b.textContent === tr.deleteConversation) as HTMLElement;
    remove.click();
    expect(calls.deleteConversation).toEqual([]); // a confirmation first, no browser dialog
    (Array.from(root.querySelectorAll(".jb-menu-item")).find((b) => b.textContent === tr.deleteConfirm) as HTMLElement).click();
    await vi.waitFor(() => expect(calls.deleteConversation).toEqual(["cnv_" + "C".repeat(22)]));
    await vi.waitFor(() => expect(root.querySelector(".jb-status")?.textContent).toBe(tr.deleted));
  });

  it("writes a refusal as text, with only safe links", async () => {
    const { app, root } = mount([
      { name: "meta", data: { conversation_id: null, message_id: MESSAGE, bot: { id: "b", name: "x" } } },
      {
        name: "replace",
        data: {
          text: "",
          reason: "no_answer",
          refusal: {
            message: "<b>Bulamadım</b>",
            contact_heading: "İletişim",
            contact_info: "ogrenci@ytu.edu.tr",
            suggestions_heading: "Şunlar yardımcı olabilir",
            suggestions: [
              { title: "Yönerge", document_id: null, url: "javascript:alert(1)", excerpt: null },
              { title: "Takvim", document_id: null, url: "https://ytu.edu.tr/takvim", excerpt: "Güz" },
            ],
          },
        },
      },
      { name: "done", data: { usage: null, refusal: true, cached: false } },
    ]);
    await app.ask("x");
    const card = root.querySelector(".jb-refusal") as HTMLElement;
    expect(card.querySelector("b")).toBeNull();
    expect(card.textContent).toContain("<b>Bulamadım</b>");
    const links = Array.from(card.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(links).toEqual(["https://ytu.edu.tr/takvim"]);
    expect(root.querySelector(".jb-feedback")).toBeNull(); // no rating for a refusal
  });

  it("locks the input when the allowance runs out", async () => {
    const { app, root } = mount(new ApiError(429, "usage_limit_reached", 60, null));
    await app.ask("x");
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).disabled).toBe(true);
    expect(root.querySelector(".jb-status")?.textContent).toBe(tr.exhaustedSoon);
  });

  it("sends a thumbs-down with its reason", async () => {
    const { app, root, calls } = mount(ANSWER);
    await app.ask("x");
    (root.querySelectorAll(".jb-thumb")[1] as HTMLElement).click();
    (root.querySelector('input[value="outdated"]') as HTMLInputElement).checked = true;
    (root.querySelector(".jb-comment") as HTMLTextAreaElement).value = " eski ";
    (root.querySelector(".jb-reasons .jb-send") as HTMLButtonElement).click();
    await vi.waitFor(() =>
      expect(calls.feedback).toEqual([{ message_id: MESSAGE, rating: "down", reason_code: "outdated", comment: "eski" }]),
    );
  });

  it("switches language without losing the conversation", async () => {
    const { app, root } = mount(ANSWER);
    await app.ask("x");
    app.setLanguage("en");
    expect(root.getAttribute("lang")).toBe("en");
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).placeholder).toBe(en.askPlaceholder);
    expect(root.querySelector(".jb-answer strong")?.textContent).toBe("1500 TL");
  });

  it("has no serious accessibility violations (API-050)", async () => {
    const { app, root } = mount(ANSWER);
    await app.ask("x");
    const result = await axe.run(root, { rules: { "color-contrast": { enabled: false } } });
    const serious = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(serious.map((v) => v.id)).toEqual([]);
  });
});

describe("framed by widget.js (#98)", () => {
  it("offers a close button only once the loader links, and Esc closes when nothing else is open", () => {
    const { app, root } = mount([]);
    expect(root.querySelector(".jb-frame-close")).toBeNull();
    const close = vi.fn();
    app.setEmbedded(close);
    app.setEmbedded(close);
    const buttons = root.querySelectorAll<HTMLButtonElement>(".jb-frame-close");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]!.getAttribute("aria-label")).toBe(tr.closeChat);
    buttons[0]!.click();
    expect(close).toHaveBeenCalledTimes(1);
    (root.querySelector(".jb-menu-button") as HTMLButtonElement).click();
    root.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(close).toHaveBeenCalledTimes(1); // the menu closed first
    root.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(close).toHaveBeenCalledTimes(2);
    // Review round 14: Esc that cancels an IME composition does not close the chat.
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, isComposing: true }));
    expect(close).toHaveBeenCalledTimes(2);
  });

  it("asks the host's question, and keeps it waiting (never over a draft) until the page is free", async () => {
    const { app, calls } = mount(ANSWER);
    app.askFromHost("Harç ne kadar?");
    await vi.waitFor(() => expect(calls.ask).toHaveLength(1));
    expect(calls.ask![0]).toMatchObject({ message: "Harç ne kadar?" });

    // Review rounds 3-4: while an answer streams the host's question is neither dropped nor
    // written over the visitor's draft; it is asked once the answer ends.
    let finish!: () => void;
    const slow = mount([], CONFIG.bots[0]!.id);
    const asked: string[] = [];
    (slow.app as unknown as { deps: { api: { ask: unknown } } }).deps.api.ask = vi.fn(
      (_t: string, body: { message: string }) => {
        asked.push(body.message);
        return new Promise<void>((resolve) => (finish = resolve));
      },
    );
    const input = slow.root.querySelector(".jb-input") as HTMLTextAreaElement;
    const first = slow.app.ask("İlk soru");
    await vi.waitFor(() => expect(asked).toEqual(["İlk soru"]));
    input.value = "yarım taslak";
    slow.app.askFromHost("Harç ne kadar?");
    expect(input.value).toBe("yarım taslak");
    finish();
    await first;
    await vi.waitFor(() => expect(asked).toEqual(["İlk soru", "Harç ne kadar?"]));
    expect(input.value).toBe("yarım taslak");

    // Review round 7: a host question equal to the visitor's draft is still not "typed": the box
    // keeps the draft, and a failed answer does not put the host's text into it.
    const same = mount(new Error("down"));
    const draftBox = same.root.querySelector(".jb-input") as HTMLTextAreaElement;
    draftBox.value = "Kayıt tarihleri?";
    same.app.askFromHost("Kayıt tarihleri?");
    await vi.waitFor(() => expect(same.calls.ask).toHaveLength(1));
    await vi.waitFor(() => expect(same.root.querySelector(".jb-send")?.textContent).toBe(tr.send));
    expect(draftBox.value).toBe("Kayıt tarihleri?");
    draftBox.value = "";
    same.app.askFromHost("Başka soru");
    await vi.waitFor(() => expect(same.calls.ask).toHaveLength(2));
    await vi.waitFor(() => expect(same.root.querySelector(".jb-send")?.textContent).toBe(tr.send));
    // Review round 11: a host question that got no answer goes into the empty box (the loader
    // already let go of it), so it is not lost; a draft is never replaced (above).
    expect(draftBox.value).toBe("Başka soru");

    // No assistant chosen: the hint shows, the draft stays, and choosing one asks the question.
    const none = mount([], null);
    const box = none.root.querySelector(".jb-input") as HTMLTextAreaElement;
    box.value = "taslak";
    const taken = vi.fn();
    none.app.askFromHost("Yurt başvurusu?", taken);
    expect(taken).not.toHaveBeenCalled(); // review round 10: parked is not taken
    expect(box.value).toBe("taslak");
    expect(none.calls.ask).toHaveLength(0);
    expect(none.root.textContent).toContain(tr.chooseBotFirst);
    (none.root.querySelector(".jb-card") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(none.calls.ask).toHaveLength(1));
    expect(none.calls.ask![0]).toMatchObject({ message: "Yurt başvurusu?" });
    expect(taken).toHaveBeenCalledTimes(1);
    expect(box.value).toBe("taslak");
  });
});

describe("i18n", () => {
  it("has the same keys in Turkish and English", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(tr).sort());
  });
});
