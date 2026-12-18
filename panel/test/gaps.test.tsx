/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The knowledge gaps screen (#114, RAG-141, API-060).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { href, parseRoute } from "../src/router";
import { fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BASE = `/institutions/${INSTITUTION.id}`;
const PAGE = `/i/${INSTITUTION.id}/gaps`;
const BOT_A = "bot_" + "A".repeat(22);
const BOT_B = "bot_" + "B".repeat(22);
const GAP = "gap_" + "G".repeat(22);
const NOTE_DOC = "doc_" + "N".repeat(22);

const bot = (id: string, name: string) => ({
  id, name, slug: name.toLowerCase(), description: "", topic_profile: "", sample_questions: [], languages: ["tr"],
  status: "published", content_version: 1, published_version: 1, settings: { announcement_ttl_days: 180, contact_info: "", top_k: null },
  created_at: "2026-12-16T08:00:00Z", updated_at: "2026-12-16T08:00:00Z",
});
const gap = (over: Record<string, unknown> = {}) => ({
  id: GAP, bot_id: BOT_A, bot_name: "Öğrenci İşleri", status: "open", count: 4,
  first_seen_at: "2026-12-16T08:00:00Z", last_seen_at: "2026-12-17T08:00:00Z",
  questions: ["Yaz okulu ücreti ne kadar?", "Öğrenci no [OGRENCI_NO] yaz okulu <b>ücret</b>?"],
  resolved_at: null as string | null, resolved_by: null as string | null, note_document_id: null as string | null, note_title: null as string | null,
  ...over,
});
const created = (title: string) => ({
  id: "src_" + "F".repeat(22), kind: "note", tier: 1, title, status: "pending", created_at: "2026-12-17T09:00:00Z",
  document: { id: NOTE_DOC, title, filename: null, content_type: "note", byte_size: 10, pinned: false },
  job: { id: "job_" + "H".repeat(22), state: "queued" }, warnings: [],
});

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  let open = [gap(), gap({ id: "gap_" + "H".repeat(22), bot_id: BOT_B, bot_name: "Kütüphane", count: 1, questions: ["Kitap iadesi?"] })];
  let closed: ReturnType<typeof gap>[] = [];
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BASE}/bots`]: () => json(200, { items: [bot(BOT_A, "Öğrenci İşleri"), bot(BOT_B, "Kütüphane")], next_cursor: null }),
    [`GET ${BASE}/knowledge-gaps`]: (call) => {
      const query = new URLSearchParams(call.path.split("?")[1]);
      const items = (query.get("status") === "resolved" ? closed : open).filter((g) => !query.get("bot_id") || g.bot_id === query.get("bot_id"));
      return json(200, { items });
    },
    [`POST ${BASE}/knowledge-gaps/${GAP}/resolve`]: (call) => {
      const body = call.body as { title: string };
      const target = open.find((g) => g.id === GAP)!;
      open = open.filter((g) => g.id !== GAP);
      closed = [{ ...target, status: "resolved", resolved_at: "2026-12-17T09:00:00Z", resolved_by: "usr_x", note_document_id: NOTE_DOC, note_title: body.title }];
      return json(201, { gap_id: GAP, resolved: true, note: created(body.title) });
    },
    ...extra,
  });
}

function at(s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + PAGE);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const sent = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path.split("?")[0] === path);

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("route and access", () => {
  it("parses and builds the gaps path", () => {
    expect(parseRoute(`/admin${PAGE}`)).toEqual({ name: "gaps", institutionId: INSTITUTION.id });
    expect(href({ name: "gaps", institutionId: INSTITUTION.id })).toBe(`/admin${PAGE}`);
  });

  it("is linked for editors and owners, not for viewers, who are told instead of asked", async () => {
    for (const role of ["owner", "editor"] as const) {
      const view = at(server(role));
      expect(await screen.findByRole("link", { name: "Bilgi boşlukları" })).toBeTruthy();
      view.unmount();
    }
    const s = server("viewer");
    at(s);
    expect(await screen.findByText("Bu sayfayı yalnız kurumun sahipleri ve editörleri görebilir.")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Bilgi boşlukları" })).toBeNull();
    expect(sent(s, "GET", `${BASE}/knowledge-gaps`)).toEqual([]);
  });
});

describe("the list", () => {
  it("shows the most asked first with its masked questions as text, and passes", async () => {
    const s = server("editor");
    at(s);
    const items = await screen.findAllByRole("article");
    expect(items).toHaveLength(2);
    const first = items[0]!;
    expect(within(first).getByRole("heading", { level: 2 }).textContent).toBe("Yaz okulu ücreti ne kadar?");
    // A question is text, never markup.
    expect(within(first).getByText("Öğrenci no [OGRENCI_NO] yaz okulu <b>ücret</b>?")).toBeTruthy();
    expect(first.querySelector("b")).toBeNull();
    expect(within(first).getByText(/Öğrenci İşleri · 4 kez soruldu · son:/)).toBeTruthy();
    expect(sent(s, "GET", `${BASE}/knowledge-gaps`)[0]!.path).toContain("status=open");
    await noViolations();
  });

  it("filters by bot and switches to the closed ones", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(s);
    await screen.findAllByRole("article");
    await user.selectOptions(screen.getByLabelText("Bot"), BOT_B);
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
    expect(screen.getByRole("heading", { level: 2 }).textContent).toBe("Kitap iadesi?");
    expect(sent(s, "GET", `${BASE}/knowledge-gaps`).at(-1)!.path).toContain(`bot_id=${BOT_B}`);
    await user.selectOptions(screen.getByLabelText("Durum"), "resolved");
    expect(await screen.findByText("Henüz kapatılan bilgi boşluğu yok.")).toBeTruthy();
  });

  it("says so when there is nothing open", async () => {
    at(server("owner", { [`GET ${BASE}/knowledge-gaps`]: () => json(200, { items: [] }) }));
    expect(await screen.findByText("Açık bilgi boşluğu yok.")).toBeTruthy();
  });
});

describe("closing with a note", () => {
  it("checks the note, sends only title and body, closes the gap and links the note", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(s);
    const first = (await screen.findAllByRole("article"))[0]!;
    const toggle = within(first).getByRole("button", { name: "Not ekleyerek kapat" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const form = within(first).getByRole("form", { name: "Bu boşluğu kapatan not" });
    await user.click(within(form).getByRole("button", { name: "Notu ekle ve kapat" }));
    expect(sent(s, "POST", `${BASE}/knowledge-gaps/${GAP}/resolve`)).toEqual([]);
    await user.type(within(form).getByLabelText("Başlık"), "Yaz okulu ücreti");
    await user.type(within(form).getByLabelText("Not (Markdown)"), "<script>alert(1)</script>");
    await user.click(within(form).getByRole("button", { name: "Notu ekle ve kapat" }));
    expect(sent(s, "POST", `${BASE}/knowledge-gaps/${GAP}/resolve`)).toEqual([]);
    await user.clear(within(form).getByLabelText("Not (Markdown)"));
    await user.type(within(form).getByLabelText("Not (Markdown)"), "Ders başına **500 TL**.");
    await user.click(within(form).getByRole("button", { name: "Notu ekle ve kapat" }));
    expect(await screen.findByText("“Yaz okulu ücreti” notu eklendi ve boşluk kapatıldı. Not birkaç dakika içinde cevaplarda kullanılır.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/knowledge-gaps/${GAP}/resolve`).map((c) => c.body)).toEqual([
      { title: "Yaz okulu ücreti", body_markdown: "Ders başına **500 TL**." },
    ]);
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
    await user.selectOptions(screen.getByLabelText("Durum"), "resolved");
    const done = await screen.findByRole("article");
    const link = within(done).getByRole("link", { name: "Yaz okulu ücreti" });
    expect(link.getAttribute("href")).toBe(href({ name: "document", institutionId: INSTITUTION.id, botId: BOT_A, documentId: NOTE_DOC }));
    expect(within(done).queryByRole("button", { name: "Not ekleyerek kapat" })).toBeNull();
    await noViolations();
  });

  it("refreshes the list when someone else closed the gap first", async () => {
    const user = userEvent.setup();
    let closedElsewhere = false;
    const s = server("editor", {
      [`POST ${BASE}/knowledge-gaps/${GAP}/resolve`]: () => {
        closedElsewhere = true;
        return problem(409, "gap_resolved", "Bu bilgi boşluğu zaten kapatılmış.");
      },
      [`GET ${BASE}/knowledge-gaps`]: () => json(200, { items: closedElsewhere ? [] : [gap()] }),
    });
    at(s);
    const first = await screen.findByRole("article");
    await user.click(within(first).getByRole("button", { name: "Not ekleyerek kapat" }));
    await user.type(screen.getByLabelText("Başlık"), "Yaz okulu");
    await user.type(screen.getByLabelText("Not (Markdown)"), "500 TL.");
    await user.click(screen.getByRole("button", { name: "Notu ekle ve kapat" }));
    expect(await screen.findByText("Açık bilgi boşluğu yok.")).toBeTruthy();
  });

  it("tells the editor when the note was added but the gap had been closed meanwhile", async () => {
    const user = userEvent.setup();
    const s = server("editor", {
      [`POST ${BASE}/knowledge-gaps/${GAP}/resolve`]: () => json(201, { gap_id: GAP, resolved: false, note: created("Yaz okulu") }),
    });
    at(s);
    const first = (await screen.findAllByRole("article"))[0]!;
    await user.click(within(first).getByRole("button", { name: "Not ekleyerek kapat" }));
    await user.type(screen.getByLabelText("Başlık"), "Yaz okulu");
    await user.type(screen.getByLabelText("Not (Markdown)"), "500 TL.");
    await user.click(screen.getByRole("button", { name: "Notu ekle ve kapat" }));
    expect(await screen.findByText("“Yaz okulu” notu eklendi; bu boşluk bu arada başka biri tarafından kapatılmış.")).toBeTruthy();
  });
});
