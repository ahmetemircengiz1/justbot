/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// Conversations (#111, Spec 05 section 6.1): every member reads them masked, filters by 👎 and refusals.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { conversationQuery } from "../src/api/schemas";
import { forgetConversationFilters } from "../src/pages/Conversations";
import { href, parseRoute } from "../src/router";
import { fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BOT_A = "bot_" + "C".repeat(22);
const BOT_B = "bot_" + "E".repeat(22);
const CNV = "cnv_" + "F".repeat(22);
const CNV_2 = "cnv_" + "G".repeat(22);
const LIST = `/institutions/${INSTITUTION.id}/conversations`;

const bot = (id: string, name: string) => ({
  id, name, slug: name.toLowerCase(), description: "", topic_profile: "", sample_questions: [], languages: ["tr"],
  status: "published", content_version: 1, published_version: 1, settings: { announcement_ttl_days: 180, contact_info: "", top_k: null },
  created_at: "2026-12-16T08:00:00Z", updated_at: "2026-12-16T08:00:00Z",
});

const summary = (id: string, preview: string, extra: Record<string, unknown> = {}) => ({
  conversation_id: id, bot_id: BOT_A, bot_name: "Öğrenci İşleri", widget_id: null, channel: "widget", language: "tr",
  started_at: "2026-12-16T09:00:00Z", last_activity_at: "2026-12-16T09:05:00Z", message_count: 4, thumbs_down_count: 1,
  refusal_count: 1, preview, ...extra,
});

const detail = {
  conversation: summary(CNV, "Numaram [TCKN], harç ne kadar?"),
  messages: [
    {
      message_id: "msg_" + "1".repeat(22), role: "user", text: "Numaram [TCKN], <b>harç</b> ne kadar?", refusal_reason: null,
      created_at: "2026-12-16T09:00:00Z", citations: [], feedback: null,
    },
    {
      message_id: "msg_" + "2".repeat(22), role: "assistant", text: "Harç 1500 TL'dir [S1].", refusal_reason: null,
      created_at: "2026-12-16T09:00:05Z",
      citations: [
        { n: 1, title: "Lisans Yönetmeliği", article_no: "Madde 12", page: 4, url: "https://ogrenci.yildiz.edu.tr/yonetmelik" },
        { n: 2, title: "Duyuru", article_no: null, page: null, url: "javascript:alert(1)" },
      ],
      feedback: { rating: "down", reason_code: "outdated", comment: "Ücret değişti, [EPOSTA] adresime yazın" },
    },
    {
      message_id: "msg_" + "3".repeat(22), role: "assistant", text: "Bu konuda bilgim yok.", refusal_reason: "low_relevance",
      created_at: "2026-12-16T09:01:00Z", citations: [], feedback: null,
    },
    {
      message_id: "msg_" + "4".repeat(22), role: "assistant", text: "", refusal_reason: "interrupted",
      created_at: "2026-12-16T09:02:00Z", citations: [], feedback: null,
    },
  ],
  next_cursor: null,
};

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET /institutions/${INSTITUTION.id}/bots`]: () => json(200, { items: [bot(BOT_A, "Öğrenci İşleri"), bot(BOT_B, "Kütüphane")], next_cursor: null }),
    [`GET ${LIST}`]: () => json(200, { items: [summary(CNV, "Numaram [TCKN], harç ne kadar?")], next_cursor: null }),
    [`GET ${LIST}/${CNV}`]: () => json(200, detail),
    ...extra,
  });
}

function at(path: string, s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + path);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}

const listCalls = (s: ReturnType<typeof fakeServer>) =>
  s.calls.filter((c) => c.method === "GET" && c.path.split("?")[0] === LIST).map((c) => new URLSearchParams(c.path.split("?")[1]));

beforeEach(() => {
  window.history.replaceState(null, "", "/admin/");
  forgetConversationFilters();
});

describe("the conversation routes", () => {
  it("parse and build their paths and refuse malformed ids", () => {
    const list = `/admin/i/${INSTITUTION.id}/conversations`;
    expect(parseRoute(list)).toEqual({ name: "conversations", institutionId: INSTITUTION.id });
    expect(parseRoute(`${list}/${CNV}`)).toEqual({ name: "conversation", institutionId: INSTITUTION.id, conversationId: CNV });
    expect(href({ name: "conversation", institutionId: INSTITUTION.id, conversationId: CNV })).toBe(`${list}/${CNV}`);
    expect(href({ name: "conversations", institutionId: INSTITUTION.id })).toBe(list);
    for (const bad of [`${list}/nope`, `${list}/${BOT_A}`, `${list}/${CNV}/x`]) expect(parseRoute(bad).name).toBe("notFound");
  });

  it("builds the list query from the set filters only", () => {
    expect(conversationQuery({ botId: "", thumbsDown: false, refused: false }, null, 25)).toBe("order=newest&limit=25");
    expect(conversationQuery({ botId: BOT_A, thumbsDown: true, refused: true }, "abc", 25)).toBe(
      `order=newest&limit=25&bot_id=${BOT_A}&feedback=down&refused=true&cursor=abc`,
    );
  });
});

describe("the conversation list", () => {
  it("shows a viewer the masked conversations, newest first, with their counts", async () => {
    const s = server("viewer");
    at(`/i/${INSTITUTION.id}/conversations`, s);
    const link = await screen.findByRole("link", { name: "Numaram [TCKN], harç ne kadar?" });
    expect(link.getAttribute("href")).toBe(`/admin/i/${INSTITUTION.id}/conversations/${CNV}`);
    const row = link.closest("tr")!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      "Numaram [TCKN], harç ne kadar?", "Öğrenci İşleri", expect.any(String), "4", "1", "1",
    ]);
    expect(screen.getByRole("link", { name: "Konuşmalar" }).getAttribute("aria-current")).toBe("page");
    expect(listCalls(s)[0]!.toString()).toBe("order=newest&limit=25");
    await noViolations();
  });

  it("asks the server again for each filter, from the first page", async () => {
    const s = server("editor", {
      [`GET ${LIST}`]: (call) => {
        const q = new URLSearchParams(call.path.split("?")[1]);
        if (q.get("cursor")) return json(200, { items: [], next_cursor: null });
        return json(200, { items: [summary(CNV, "Soru")], next_cursor: "next-1" });
      },
    });
    const user = userEvent.setup();
    at(`/i/${INSTITUTION.id}/conversations`, s);
    await screen.findByRole("link", { name: "Soru" });
    await user.click(screen.getByRole("checkbox", { name: "Yalnız 👎 alan cevabı olanlar" }));
    await waitFor(() => expect(listCalls(s).at(-1)!.get("feedback")).toBe("down"));
    await user.click(screen.getByRole("checkbox", { name: "Yalnız cevap verilmeyen sorusu olanlar" }));
    await waitFor(() => expect(listCalls(s).at(-1)!.get("refused")).toBe("true"));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Bot" }), BOT_B);
    await waitFor(() => expect(listCalls(s).at(-1)!.get("bot_id")).toBe(BOT_B));
    // A filter change starts over: no cursor of another filter set is sent.
    expect(listCalls(s).every((q) => q.get("cursor") === null)).toBe(true);
    expect(listCalls(s).at(-1)!.get("feedback")).toBe("down");
  });

  it("shows more with the server's cursor and keeps the rows already shown", async () => {
    const s = server("viewer", {
      [`GET ${LIST}`]: (call) => {
        const q = new URLSearchParams(call.path.split("?")[1]);
        return q.get("cursor") === "page-2"
          ? json(200, { items: [summary(CNV_2, "İkinci")], next_cursor: null })
          : json(200, { items: [summary(CNV, "Birinci")], next_cursor: "page-2" });
      },
    });
    const user = userEvent.setup();
    at(`/i/${INSTITUTION.id}/conversations`, s);
    await screen.findByRole("link", { name: "Birinci" });
    await user.click(screen.getByRole("button", { name: "Daha fazla göster" }));
    await screen.findByRole("link", { name: "İkinci" });
    expect(screen.getByRole("link", { name: "Birinci" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Daha fazla göster" })).toBeNull();
  });

  it("says so when nothing matches", async () => {
    const s = server("viewer", { [`GET ${LIST}`]: () => json(200, { items: [], next_cursor: null }) });
    at(`/i/${INSTITUTION.id}/conversations`, s);
    await screen.findByText("Bu filtrelere uyan konuşma yok.");
  });

  it("names a conversation without a question", async () => {
    const s = server("viewer", { [`GET ${LIST}`]: () => json(200, { items: [summary(CNV, "")], next_cursor: null }) });
    at(`/i/${INSTITUTION.id}/conversations`, s);
    await screen.findByRole("link", { name: "(soru yok)" });
  });
});

describe("a conversation", () => {
  it("shows the masked messages as plain text, safe links only, refusals and feedback", async () => {
    const s = server("viewer");
    at(`/i/${INSTITUTION.id}/conversations/${CNV}`, s);
    await screen.findByRole("heading", { name: "Konuşma: Öğrenci İşleri" });
    const turns = screen.getAllByRole("listitem").filter((li) => li.classList.contains("jb-turn"));
    expect(turns).toHaveLength(4);
    // The stored text is shown, never parsed: no <b> element comes out of it.
    expect(turns[0]!.textContent).toContain("Numaram [TCKN], <b>harç</b> ne kadar?");
    expect(turns[0]!.querySelector("b")).toBeNull();
    const cited = within(turns[1]!).getByRole("link", { name: "Lisans Yönetmeliği" });
    expect(cited.getAttribute("href")).toBe("https://ogrenci.yildiz.edu.tr/yonetmelik");
    expect(cited.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    expect(within(turns[1]!).queryByRole("link", { name: "Duyuru" })).toBeNull();
    expect(within(turns[1]!).getByText("Duyuru")).toBeTruthy();
    expect(turns[1]!.textContent).toContain("Madde 12");
    expect(turns[1]!.textContent).toContain("👎 Yararsız · Güncel değil");
    expect(turns[1]!.textContent).toContain("Ücret değişti, [EPOSTA] adresime yazın");
    expect(turns[2]!.textContent).toContain("Cevap verilmedi: Kaynaklarda yeterli bilgi yok");
    expect(turns[3]!.textContent).toContain("Cevap yarıda kaldı");
    expect(turns[3]!.textContent).not.toContain("Cevap verilmedi");
    expect(document.body.innerHTML).not.toContain("javascript:");
    await noViolations();
  });

  it("goes back to the list with the same filters", async () => {
    const s = server("viewer");
    const user = userEvent.setup();
    at(`/i/${INSTITUTION.id}/conversations`, s);
    await user.click(await screen.findByRole("checkbox", { name: "Yalnız 👎 alan cevabı olanlar" }));
    await waitFor(() => expect(listCalls(s).at(-1)!.get("feedback")).toBe("down"));
    await user.click(await screen.findByRole("link", { name: "Numaram [TCKN], harç ne kadar?" }));
    await user.click(await screen.findByRole("link", { name: "Konuşmalara dön" }));
    expect((await screen.findByRole("checkbox", { name: "Yalnız 👎 alan cevabı olanlar" }) as HTMLInputElement).checked).toBe(true);
  });

  it("forgets the filters at sign-out: the next account starts unfiltered", async () => {
    const s = server("viewer", { "POST /auth/logout": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    const first = at(`/i/${INSTITUTION.id}/conversations`, s);
    await user.click(await screen.findByRole("checkbox", { name: "Yalnız 👎 alan cevabı olanlar" }));
    await waitFor(() => expect(listCalls(s).at(-1)!.get("feedback")).toBe("down"));
    await user.click(screen.getByRole("button", { name: "Çıkış yap" }));
    await waitFor(() => expect(s.calls.some((c) => c.path === "/auth/logout")).toBe(true));
    first.unmount();
    const next = server("viewer");
    at(`/i/${INSTITUTION.id}/conversations`, next);
    expect((await screen.findByRole("checkbox", { name: "Yalnız 👎 alan cevabı olanlar" }) as HTMLInputElement).checked).toBe(false);
    await waitFor(() => expect(listCalls(next)).toHaveLength(1));
    expect(listCalls(next)[0]!.get("feedback")).toBeNull();
  });

  it("loads the next messages with the server's cursor", async () => {
    const s = server("viewer", {
      [`GET ${LIST}/${CNV}`]: (call) => {
        const q = new URLSearchParams(call.path.split("?")[1]);
        if (q.get("cursor") === "m-2") return json(200, { ...detail, messages: detail.messages.slice(2), next_cursor: null });
        return json(200, { ...detail, messages: detail.messages.slice(0, 2), next_cursor: "m-2" });
      },
    });
    const user = userEvent.setup();
    at(`/i/${INSTITUTION.id}/conversations/${CNV}`, s);
    await screen.findByRole("heading", { name: "Konuşma: Öğrenci İşleri" });
    expect(document.querySelectorAll(".jb-turn")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Daha fazla göster" }));
    await waitFor(() => expect(document.querySelectorAll(".jb-turn")).toHaveLength(4));
    const detailCalls = s.calls.filter((c) => c.path.startsWith(`${LIST}/${CNV}`));
    expect(new URLSearchParams(detailCalls.at(-1)!.path.split("?")[1]).get("cursor")).toBe("m-2");
    expect(document.querySelectorAll(".jb-turn")[3]!.textContent).toContain("Cevap yarıda kaldı");
  });

  it("shows the server's not-found answer for a conversation it does not give", async () => {
    const s = server("viewer", { [`GET ${LIST}/${CNV}`]: () => problem(404, "not_found", "Kayıt bulunamadı.") });
    at(`/i/${INSTITUTION.id}/conversations/${CNV}`, s);
    await screen.findByText("Kayıt bulunamadı.");
    expect(document.querySelectorAll(".jb-turn")).toHaveLength(0);
  });
});
