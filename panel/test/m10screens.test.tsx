/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The M10 screens (#115): crawl targets, conflicts, shared collections, domains, API keys.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { safeHttps } from "../src/pages/Collections";
import { fakeServer, INSTITUTION, json } from "./fakeServer";

const BOT_ID = "bot_" + "C".repeat(22);
const BOT = `/institutions/${INSTITUTION.id}/bots/${BOT_ID}`;
const COLLECTION = "col_" + "K".repeat(22);
const CONFLICT = "cfl_" + "F".repeat(22);
const TARGET = "crw_" + "T".repeat(22);
type Role = "owner" | "editor" | "viewer";

const bot = {
  id: BOT_ID,
  name: "Öğrenci İşleri",
  slug: "ogrenci-isleri",
  description: "",
  topic_profile: "",
  sample_questions: [],
  languages: ["tr"],
  status: "draft",
  content_version: 3,
  published_version: null,
  settings: { announcement_ttl_days: 180, contact_info: "", top_k: null },
  created_at: "2026-12-16T08:00:00Z",
  updated_at: "2026-12-16T08:00:00Z",
};

const side = (title: string, value: string, excerpt: string) => ({
  document_id: "doc_" + "D".repeat(22),
  document_title: title,
  version_no: 1,
  ordinal: 0,
  published_at: "2026-09-01T00:00:00Z",
  value,
  excerpt,
});

const target = {
  id: TARGET,
  source_id: "src_" + "S".repeat(22),
  name: "Duyurular",
  domain: "ogrenci.example.edu.tr",
  domain_verified: true,
  start_urls: ["https://ogrenci.example.edu.tr/duyurular"],
  include_patterns: [],
  exclude_patterns: ["/arsiv"],
  is_announcement: true,
  max_pages: 500,
  enabled: true,
  awaiting_approval: false,
  pages: 12,
  flagged_chunks: 0,
  next_run_at: "2026-12-22T08:00:00Z",
  last_run_at: "2026-12-21T08:00:00Z",
  last_summary: {
    requests: 14,
    added: 1,
    changed: 1,
    unchanged: 10,
    removed: 0,
    errors: 0,
    refused: 0,
    shell: 0,
    kept: 12,
    stopped: null,
    changes: [{ change: "added", url: "https://ogrenci.example.edu.tr/duyurular/<b>yeni</b>" }],
  },
  job_id: null,
  job_state: "done",
  job_error: null,
};

function server(role: Role) {
  const collections = [
    {
      id: COLLECTION,
      name: "KVKK",
      description: "Kişisel verilerin korunması",
      official_url: "https://www.mevzuat.gov.tr/kvkk",
      effective_date: "2016-04-07",
      documents: 0,
      updated_at: "2026-12-20T08:00:00Z",
      enabled: false,
    },
  ];
  const conflict = {
    id: CONFLICT,
    kind: "date",
    topic: "kayit",
    status: "open",
    detected_at: "2026-12-20T08:00:00Z",
    resolved_at: null,
    a: side("Akademik takvim", "2026-09-15", "Ders kaydı 15 Eylül'de başlar."),
    b: side("Kayıt duyurusu", "2026-09-22", "<img src=x onerror=alert(1)> Ders kayıtları 22 Eylül'de."),
  };
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BOT}`]: () => json(200, bot),
    [`GET ${BOT}/collections`]: () => json(200, { items: collections }),
    [`PUT ${BOT}/collections/${COLLECTION}`]: (call) => {
      collections[0]!.enabled = (call.body as { enabled: boolean }).enabled;
      return new Response(null, { status: 204 });
    },
    [`GET ${BOT}/conflicts`]: () => json(200, { items: conflict.status === "open" ? [conflict] : [], next_cursor: null }),
    [`POST ${BOT}/conflicts/${CONFLICT}`]: (call) => {
      conflict.status = (call.body as { status: string }).status;
      return json(200, conflict);
    },
    [`GET ${BOT}/crawl-targets`]: () => json(200, { items: [target] }),
    [`POST ${BOT}/crawl-targets`]: () => json(201, target),
    [`POST ${BOT}/crawl-targets/${TARGET}/run`]: () => json(202, { ...target, job_state: "queued" }),
    [`GET /institutions/${INSTITUTION.id}/domains`]: () => json(200, { items: [] }),
    [`GET /institutions/${INSTITUTION.id}/api-keys`]: () => json(200, { items: [], next_cursor: null }),
  });
}

function open(s: ReturnType<typeof fakeServer>, path: string) {
  window.history.replaceState(null, "", `/admin/i/${INSTITUTION.id}${path}`);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const calls = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path === path);
async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

describe("shared collections", () => {
  it("an editor turns a collection on; the official link is https only", async () => {
    const s = server("editor");
    open(s, `/bots/${BOT_ID}/collections`);
    const box = await screen.findByRole("checkbox", { name: "Bu botta açık" });
    expect((box as HTMLInputElement).checked).toBe(false);
    expect(screen.getByRole("link", { name: "Resmî kaynak" }).getAttribute("href")).toBe("https://www.mevzuat.gov.tr/kvkk");
    await noViolations();
    await userEvent.click(box);
    await waitFor(() => expect(calls(s, "PUT", `${BOT}/collections/${COLLECTION}`)).toHaveLength(1));
    expect(calls(s, "PUT", `${BOT}/collections/${COLLECTION}`)[0]!.body).toEqual({ enabled: true });
    await waitFor(() => expect((screen.getByRole("checkbox", { name: "Bu botta açık" }) as HTMLInputElement).checked).toBe(true));
  });

  it("a viewer reads but cannot switch", async () => {
    open(server("viewer"), `/bots/${BOT_ID}/collections`);
    expect((await screen.findByRole("checkbox", { name: "Bu botta açık" }) as HTMLInputElement).disabled).toBe(true);
  });

  it("follows only https links", () => {
    expect(safeHttps("https://example.org/a")).toBe("https://example.org/a");
    expect(safeHttps("javascript:alert(1)")).toBeNull();
    expect(safeHttps("http://example.org")).toBeNull();
    expect(safeHttps("not a url")).toBeNull();
  });
});

describe("conflicts", () => {
  it("shows both sides as plain text and an editor resolves", async () => {
    const s = server("editor");
    const { container } = open(s, `/bots/${BOT_ID}/conflicts`);
    expect(await screen.findByText("2026-09-22")).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/onerror=alert/)).toBeTruthy();
    await noViolations();
    await userEvent.click(screen.getByRole("button", { name: "Çözüldü" }));
    await waitFor(() => expect(calls(s, "POST", `${BOT}/conflicts/${CONFLICT}`)).toHaveLength(1));
    expect(calls(s, "POST", `${BOT}/conflicts/${CONFLICT}`)[0]!.body).toEqual({ status: "resolved" });
    expect(await screen.findByText("Bu durumda çelişki yok.")).toBeTruthy();
  });

  it("a viewer gets no decision buttons", async () => {
    open(server("viewer"), `/bots/${BOT_ID}/conflicts`);
    expect(await screen.findByText("2026-09-15")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Çözüldü" })).toBeNull();
  });
});

describe("crawl targets", () => {
  it("lists what the last crawl changed and runs a target", async () => {
    const s = server("editor");
    const { container } = open(s, `/bots/${BOT_ID}/crawl`);
    expect(await screen.findByRole("heading", { name: "Duyurular" })).toBeTruthy();
    expect(screen.getByText(/duyurular\/<b>yeni<\/b>/)).toBeTruthy();
    expect(container.querySelector("b")).toBeNull();
    await noViolations();
    await userEvent.click(screen.getByRole("button", { name: "Şimdi tara" }));
    await waitFor(() => expect(calls(s, "POST", `${BOT}/crawl-targets/${TARGET}/run`)).toHaveLength(1));
  });

  it("sends a new target's lines as lists and refuses an empty one", async () => {
    const s = server("editor");
    open(s, `/bots/${BOT_ID}/crawl`);
    const form = (await screen.findByRole("heading", { name: "Hedef ekle" })).closest("form")!;
    await userEvent.click(within(form).getByRole("button", { name: "Hedef ekle" }));
    expect(calls(s, "POST", `${BOT}/crawl-targets`)).toHaveLength(0);
    await userEvent.type(within(form).getByLabelText("Ad"), "Yönetmelikler");
    await userEvent.type(
      within(form).getByLabelText("Başlangıç adresleri (her satıra bir tane)"),
      "https://ogrenci.example.edu.tr/a\n\nhttps://ogrenci.example.edu.tr/a\nhttps://ogrenci.example.edu.tr/b",
    );
    await userEvent.click(within(form).getByRole("button", { name: "Hedef ekle" }));
    await waitFor(() => expect(calls(s, "POST", `${BOT}/crawl-targets`)).toHaveLength(1));
    expect(calls(s, "POST", `${BOT}/crawl-targets`)[0]!.body).toMatchObject({
      name: "Yönetmelikler",
      start_urls: ["https://ogrenci.example.edu.tr/a", "https://ogrenci.example.edu.tr/b"],
      include_patterns: [],
      exclude_patterns: [],
      max_pages: 500,
    });
  });

  it("a viewer sees no forms", async () => {
    open(server("viewer"), `/bots/${BOT_ID}/crawl`);
    expect(await screen.findByRole("heading", { name: "Duyurular" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Şimdi tara" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Hedef ekle" })).toBeNull();
  });
});

describe("institution screens", () => {
  it("domains and API keys are in the owner's menu only", async () => {
    open(server("owner"), "/domains");
    expect(await screen.findByRole("heading", { level: 1, name: "Alan adları" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "API anahtarları" })).toBeTruthy();
    await noViolations();
  });

  it("an editor neither sees them in the menu nor gets the screen", async () => {
    open(server("editor"), "/api-keys");
    expect(await screen.findByText(/yalnız|only/i)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Alan adları" })).toBeNull();
  });
});
