/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The widget screens (#110, Spec 05 section 6.1, API-033, API-060, API-061, API-070, SEC-090).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { href, parseRoute } from "../src/router";
import { empty, fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const WID = "wdg_" + "W".repeat(22);
const BOT_A = "bot_" + "A".repeat(22);
const BOT_B = "bot_" + "B".repeat(22);
const BASE = `/institutions/${INSTITUTION.id}/widgets`;
const PAGE = `/i/${INSTITUTION.id}/widgets/${WID}`;
const KEY = "pk_live_" + "k".repeat(24);
const INTEGRITY = "sha384-" + "Q".repeat(64);
const CHAT = "https://chat.justbot.test";

function widget(over: Record<string, unknown> = {}) {
  return {
    id: WID, name: "Ana sayfa", allowed_origins: ["https://www.yildiz.edu.tr"],
    theme: { primary_color: "#1F4E79", position: "right", default_language: "tr" },
    usage_limit: { question_allowance: null as number | null, question_window_hours: null as number | null, max_question_allowance: 50, max_question_window_hours: 24 },
    privacy_url: "", auto_routing: false, direct_access: false, human_check_mode: "invisible", status: "active",
    key_prefix: "pk_live_AbCd", key_rotated_at: "2026-12-16T08:00:00Z", bot_ids: [BOT_A],
    created_at: "2026-12-16T08:00:00Z", updated_at: "2026-12-16T08:00:00Z", ...over,
  };
}
const bot = (id: string, name: string, status: string) => ({
  id, name, slug: name.toLowerCase(), description: "", topic_profile: "", sample_questions: [], languages: ["tr"], status,
  content_version: 1, published_version: null, settings: { announcement_ttl_days: 180, contact_info: "", top_k: null },
  created_at: "2026-12-16T08:00:00Z", updated_at: "2026-12-16T08:00:00Z",
});

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}, start = widget()) {
  let current = start;
  const s = fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET /institutions/${INSTITUTION.id}/bots`]: () => json(200, { items: [bot(BOT_A, "Öğrenci İşleri", "published"), bot(BOT_B, "Kütüphane", "draft")], next_cursor: null }),
    [`GET ${BASE}`]: () => json(200, { items: [current], next_cursor: null }),
    [`GET ${BASE}/${WID}`]: () => json(200, current),
    [`PATCH ${BASE}/${WID}`]: (call) => {
      const body = call.body as Record<string, unknown>;
      const limit = { ...current.usage_limit, ...(body.usage_limit as object | undefined) };
      const theme = { ...current.theme, ...(body.theme as object | undefined) }; // the server merges these keys too
      current = { ...current, ...body, usage_limit: limit, theme, updated_at: "2026-12-17T09:00:00Z" } as typeof current;
      return json(200, current);
    },
    [`GET ${BASE}/${WID}/embed`]: () =>
      json(200, {
        widget_id: WID, key_prefix: current.key_prefix,
        loader: { version: "v1", script_url: `${CHAT}/widget/v1/widget.js`, integrity: INTEGRITY },
        hosted_url: current.direct_access ? `${CHAT}/w/${WID}` : null,
      }),
    [`POST ${BASE}`]: () => json(201, { widget: current, key: KEY }),
    [`POST ${BASE}/${WID}/rotate-key`]: () => json(200, { widget: { ...current, key_prefix: "pk_live_NeWw" }, key: KEY }),
    [`POST ${BASE}/${WID}/delete`]: () => empty(),
    ...extra,
  });
  return s;
}

function at(path: string, s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + path);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const sent = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path === path);

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("routes", () => {
  it("parse and build the widget paths; a malformed id is not found", () => {
    expect(parseRoute(`/admin/i/${INSTITUTION.id}/widgets`)).toEqual({ name: "widgets", institutionId: INSTITUTION.id });
    expect(parseRoute(`/admin${PAGE}`)).toEqual({ name: "widget", institutionId: INSTITUTION.id, widgetId: WID });
    expect(href({ name: "widget", institutionId: INSTITUTION.id, widgetId: WID })).toBe(`/admin${PAGE}`);
    expect(parseRoute(`/admin/i/${INSTITUTION.id}/widgets/bot_${"A".repeat(22)}`).name).toBe("notFound");
    expect(parseRoute(`/admin${PAGE}/x`).name).toBe("notFound");
  });
});

describe("creating a widget", () => {
  it("shows the new key once, with the snippet that carries it, and forgets it on the next visit", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    const view = at(`/i/${INSTITUTION.id}/widgets`, s);
    expect(await screen.findByRole("link", { name: "Ana sayfa" })).toBeTruthy();
    await noViolations();
    await user.type(screen.getByLabelText("Widget'ın adı"), "Kütüphane sitesi");
    await user.click(screen.getByRole("button", { name: "Oluştur" }));
    await screen.findByRole("heading", { name: "Yeni anahtar" });
    expect(sent(s, "POST", BASE)[0]!.body).toEqual({ name: "Kütüphane sitesi" });
    expect(screen.getByText(KEY)).toBeTruthy();
    const snippet = (await screen.findByLabelText("Sayfaya eklenecek kod")) as HTMLTextAreaElement;
    expect(snippet.value).toContain(`data-key="${KEY}"`);
    expect(snippet.value).toContain(`integrity="${INTEGRITY}"`);
    expect(snippet.value).toContain(`src="${CHAT}/widget/v1/widget.js"`);
    await noViolations();
    view.unmount();
    at(PAGE, s);
    await screen.findByRole("heading", { name: "Ana sayfa" });
    expect(screen.queryByText(KEY)).toBeNull();
    const again = (await screen.findByLabelText("Sayfaya eklenecek kod")) as HTMLTextAreaElement;
    expect(again.value).toContain('data-key="ANAHTARINIZ"');
    expect(again.value).not.toContain(KEY);
  });
});

describe("the embed section", () => {
  it("makes no snippet while no loader is released, and no link or QR without direct access", async () => {
    const s = server("owner", {
      [`GET ${BASE}/${WID}/embed`]: () => json(200, { widget_id: WID, key_prefix: "pk_live_AbCd", loader: null, hosted_url: null }),
    });
    at(PAGE, s);
    expect(await screen.findByText(/yayımlanmış \(sabitlenmiş\) bir sürümü yok/)).toBeTruthy();
    expect(screen.queryByLabelText("Sayfaya eklenecek kod")).toBeNull();
    expect(screen.getByText("Doğrudan erişim kapalı: bağlantı ve QR kodu yok.")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "Doğrudan bağlantının QR kodu" })).toBeNull();
  });

  it("shows the direct link and its QR code once direct access is on", async () => {
    const s = server("owner", {}, widget({ direct_access: true }));
    at(PAGE, s);
    const link = await screen.findByRole("link", { name: `${CHAT}/w/${WID}` });
    expect(link.getAttribute("rel")).toContain("noopener");
    const qr = screen.getByRole("img", { name: "Doğrudan bağlantının QR kodu" });
    expect(qr.querySelector("path")!.getAttribute("d")!.length).toBeGreaterThan(100);
    await noViolations();
  });

  it("copies the snippet", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const s = server("owner");
    at(PAGE, s);
    const section = (await screen.findByRole("heading", { name: "Gömme kodu" })).closest("section")!;
    // Without the key there is nothing to copy: a placeholder snippet would fail on the site.
    await within(section).findByLabelText("Sayfaya eklenecek kod");
    expect(within(section).queryByRole("button", { name: "Kopyala" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Anahtarı döndür" }));
    await user.click(screen.getByRole("button", { name: "Evet, eski anahtarı durdur" }));
    await user.click(await within(section).findByRole("button", { name: "Kopyala" }));
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining(`data-key="${KEY}"`));
    expect(await within(section).findByText("Kopyalandı.")).toBeTruthy();
  });
});

describe("settings", () => {
  it("saves the sites, theme, limits and the bots in their order", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(PAGE, s);
    const origins = await screen.findByLabelText("İzinli siteler");
    await user.clear(origins);
    await user.type(origins, "https://www.yildiz.edu.tr/\nhttps://kutuphane.yildiz.edu.tr");
    await user.selectOptions(screen.getByLabelText("Eklenecek bot"), BOT_B);
    await user.click(screen.getByRole("button", { name: "Botu ekle" }));
    expect(screen.getByText(/yayımlanmadı/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Kütüphane yukarı" }));
    const color = screen.getByLabelText("Ana renk (#RRGGBB)");
    await user.clear(color);
    await user.type(color, "#7a1f1f");
    await user.selectOptions(screen.getByLabelText("Düğmenin konumu"), "left");
    await user.type(screen.getByLabelText("Soru hakkı"), "20");
    await user.type(screen.getByLabelText("Süre (saat)"), "24");
    await user.click(screen.getByLabelText("Doğrudan erişim (bağlantı, QR kodu, mobil uygulama)"));
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
    // Only what changed goes (#110 review round 5): name, privacy link, status and language stay out.
    expect(sent(s, "PATCH", `${BASE}/${WID}`)[0]!.body).toEqual({
      allowed_origins: ["https://www.yildiz.edu.tr", "https://kutuphane.yildiz.edu.tr"],
      theme: { primary_color: "#7A1F1F", position: "left" },
      usage_limit: { question_allowance: 20, question_window_hours: 24 },
      direct_access: true,
      bot_ids: [BOT_B, BOT_A],
    });
    expect(await screen.findByText("Kaydedildi.")).toBeTruthy();
    await noViolations();
  });

  it("refuses what the server would, field by field, and sends nothing", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    const origins = await screen.findByLabelText("İzinli siteler");
    await user.type(origins, "\nhttps://www.yildiz.edu.tr/duyurular");
    const color = screen.getByLabelText("Ana renk (#RRGGBB)");
    await user.clear(color);
    await user.type(color, "#FFE000");
    await user.type(screen.getByLabelText("Soru hakkı"), "1001");
    await user.type(screen.getByLabelText("Aydınlatma metni bağlantısı"), "http://kvkk.yildiz.edu.tr");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByText(/Her satır yolsuz bir site adresi olmalı/)).toBeTruthy();
    expect(screen.getByText(/yeterli karşıtlık vermiyor/)).toBeTruthy();
    expect(screen.getByText("Değer aralığın dışında.")).toBeTruthy();
    expect(screen.getByText("Bağlantı https ile başlayan bir adres olmalı.")).toBeTruthy();
    await user.clear(origins);
    await user.type(origins, "https://www.yildiz.edu.tr\nhttps://WWW.yildiz.edu.tr/");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByText("Aynı site iki kez yazılmış.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(0);
  });

  it("shows a viewer the settings read-only, with no embed code, rotation or deletion", async () => {
    const s = server("viewer");
    at(PAGE, s);
    expect((await screen.findByLabelText("İzinli siteler")).matches(":disabled")).toBe(true);
    expect(screen.queryByRole("button", { name: "Kaydet" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Gömme kodu" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Anahtarı döndür" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Widget'ı sil" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Kütüphane yukarı" })).toBeNull();
    expect(sent(s, "GET", `${BASE}/${WID}/embed`)).toHaveLength(0);
    await noViolations();
  });
});

describe("review round 1 (#110)", () => {
  it("keeps unsaved settings when the key is rotated", async () => {
    const user = userEvent.setup();
    const s = server("editor", {
      [`POST ${BASE}/${WID}/rotate-key`]: () =>
        json(200, { widget: { ...widget(), key_prefix: "pk_live_NeWw", key_rotated_at: "2026-12-17T10:00:00Z", updated_at: "2026-12-17T10:00:00Z" }, key: KEY }),
    });
    at(PAGE, s);
    const origins = await screen.findByLabelText("İzinli siteler");
    await user.type(origins, "\nhttps://kutuphane.yildiz.edu.tr");
    await user.click(screen.getByRole("button", { name: "Anahtarı döndür" }));
    await user.click(screen.getByRole("button", { name: "Evet, eski anahtarı durdur" }));
    expect(await screen.findByText(KEY)).toBeTruthy();
    expect((screen.getByLabelText("İzinli siteler") as HTMLTextAreaElement).value).toBe("https://www.yildiz.edu.tr\nhttps://kutuphane.yildiz.edu.tr");
  });

  it("refuses the sites the server refuses: plain http off localhost, IPv6, non-ASCII", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    const origins = await screen.findByLabelText("İzinli siteler");
    for (const bad of ["http://www.yildiz.edu.tr", "https://[::1]", "https://öğrenci.edu.tr"]) {
      await user.clear(origins);
      await user.click(origins);
      await user.paste(bad);
      await user.click(screen.getByRole("button", { name: "Kaydet" }));
      expect(screen.getByText(/Her satır yolsuz bir site adresi olmalı/)).toBeTruthy();
    }
    expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(0);
    await user.clear(origins);
    await user.type(origins, "http://localhost:5173");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
  });

  it("never calls a chosen bot deleted while the bots cannot be read", { timeout: 15000 }, async () => {
    const s = server("editor", { [`GET /institutions/${INSTITUTION.id}/bots`]: () => problem(503, "service_degraded", "Hizmet geçici olarak kullanılamıyor.") });
    at(PAGE, s);
    await screen.findByLabelText("İzinli siteler");
    expect(screen.queryByText("Silinmiş bot")).toBeNull(); // still loading (5xx is retried)
    expect(await screen.findByText("Hizmet geçici olarak kullanılamıyor.", {}, { timeout: 8000 })).toBeTruthy();
    expect(screen.queryByText("Silinmiş bot")).toBeNull();
    expect(screen.getByText(BOT_A)).toBeTruthy();
  });

  it("does not turn a mistyped limit into the platform default", async () => {
    const user = userEvent.setup();
    const s = server("editor", {}, widget({ usage_limit: { question_allowance: 30, question_window_hours: 24, max_question_allowance: 50, max_question_window_hours: 24 } }));
    at(PAGE, s);
    const allowance = await screen.findByLabelText("Soru hakkı");
    await user.clear(allowance);
    await user.type(allowance, "50a");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByText("Değer aralığın dışında.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(0);
    await user.clear(allowance);
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect((sent(s, "PATCH", `${BASE}/${WID}`)[0]?.body as { usage_limit: unknown }).usage_limit).toEqual({ question_allowance: null }));
  });
});

describe("review round 2 (#110)", () => {
  it("checks the limits against the server's caps, which the hints name", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(PAGE, s);
    expect(await screen.findByText("Bir ziyaretçinin süre içinde sorabileceği soru sayısı (1–50). Boşsa platform varsayılanı.")).toBeTruthy();
    expect(screen.getByText("Soru hakkının yenilendiği süre (1–24 saat). Boşsa platform varsayılanı.")).toBeTruthy();
    await user.type(screen.getByLabelText("Soru hakkı"), "51");
    await user.type(screen.getByLabelText("Süre (saat)"), "48");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getAllByText("Değer aralığın dışında.")).toHaveLength(2);
    expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(0);
    await user.clear(screen.getByLabelText("Soru hakkı"));
    await user.type(screen.getByLabelText("Soru hakkı"), "50");
    await user.clear(screen.getByLabelText("Süre (saat)"));
    await user.type(screen.getByLabelText("Süre (saat)"), "24");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
  });
});

describe("review round 3 (#110)", () => {
  it("saves other changes when a stored limit is over a lowered cap, sending only the edited limits", async () => {
    const user = userEvent.setup();
    const s = server("editor", {}, widget({ usage_limit: { question_allowance: 50, question_window_hours: 12, max_question_allowance: 30, max_question_window_hours: 24 } }));
    at(PAGE, s);
    const name = await screen.findByLabelText("Ad");
    await user.clear(name);
    await user.type(name, "Kütüphane");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
    const first = sent(s, "PATCH", `${BASE}/${WID}`)[0]!.body as Record<string, unknown>;
    expect(first.name).toBe("Kütüphane");
    expect("usage_limit" in first).toBe(false);
    await screen.findByText("Kaydedildi.");
    const hours = screen.getByLabelText("Süre (saat)");
    await user.clear(hours);
    await user.type(hours, "6");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(2));
    expect((sent(s, "PATCH", `${BASE}/${WID}`)[1]!.body as Record<string, unknown>).usage_limit).toEqual({ question_window_hours: 6 });
  });
});

describe("review round 4 (#110)", () => {
  it("sends a privacy link with Turkish letters in its encoded, ASCII form", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(PAGE, s);
    await user.type(await screen.findByLabelText("Aydınlatma metni bağlantısı"), "https://öğrenci.yildiz.edu.tr/kişisel-verilerin-korunması");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
    const url = (sent(s, "PATCH", `${BASE}/${WID}`)[0]!.body as { privacy_url: string }).privacy_url;
    expect(url).toMatch(/^https:..xn--[a-z0-9-]+\.yildiz\.edu\.tr\/ki%C5%9Fisel-verilerin-korunmas%C4%B1$/);
    expect(/^[\x21-\x7e]+$/.test(url)).toBe(true);
  });
});

describe("review round 5 (#110)", () => {
  it("does not write back what another member changed meanwhile: only the edited fields go", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(PAGE, s);
    const color = await screen.findByLabelText("Ana renk (#RRGGBB)");
    await user.clear(color);
    await user.type(color, "#7A1F1F");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(sent(s, "PATCH", `${BASE}/${WID}`)).toHaveLength(1));
    expect(sent(s, "PATCH", `${BASE}/${WID}`)[0]!.body).toEqual({ theme: { primary_color: "#7A1F1F" } });
  });
});

describe("the key", () => {
  it("is rotated only after a confirmation and a fresh code, and the new one is shown once", async () => {
    const user = userEvent.setup();
    let asked = 0;
    const s = server("editor", {
      [`POST ${BASE}/${WID}/rotate-key`]: () =>
        ++asked === 1 ? problem(403, "step_up_required") : json(200, { widget: { ...widget(), key_prefix: "pk_live_NeWw" }, key: KEY }),
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(PAGE, s);
    await user.click(await screen.findByRole("button", { name: "Anahtarı döndür" }));
    expect(asked).toBe(0);
    await user.click(screen.getByRole("button", { name: "Evet, eski anahtarı durdur" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText(KEY)).toBeTruthy();
    expect(asked).toBe(2);
    const snippet = (await screen.findByLabelText("Sayfaya eklenecek kod")) as HTMLTextAreaElement;
    expect(snippet.value).toContain(`data-key="${KEY}"`);
  });

  it("is deleted only with the widget's name typed in full", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(PAGE, s);
    const remove = await screen.findByRole("button", { name: "Widget'ı kalıcı olarak sil" });
    await user.type(screen.getByLabelText("Widget'ın adı"), "Ana");
    expect(remove).toHaveProperty("disabled", true);
    await user.type(screen.getByLabelText("Widget'ın adı"), " sayfa ");
    await user.click(remove);
    await waitFor(() => expect(sent(s, "POST", `${BASE}/${WID}/delete`)[0]?.body).toEqual({ confirm_name: "Ana sayfa" }));
    await screen.findByRole("heading", { name: "Widget'lar" });
  });
});
