/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The bot screens (#107, Spec 05 section 6.1, API-060, API-061).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { empty, fakeServer, gateRun, INSTITUTION, json, problem } from "./fakeServer";

const BOT_ID = "bot_" + "C".repeat(22);
const BASE = `/institutions/${INSTITUTION.id}/bots`;

function bot(over: Record<string, unknown> = {}) {
  return {
    id: BOT_ID,
    name: "Öğrenci İşleri Asistanı",
    slug: "ogrenci-isleri",
    description: "Kayıt ve staj soruları",
    topic_profile: "",
    sample_questions: ["Staj ne zaman?"],
    languages: ["tr"],
    status: "draft",
    content_version: 3,
    published_version: null as number | null,
    settings: { announcement_ttl_days: 180, contact_info: "oidb@uni.edu.tr", top_k: null as number | null },
    created_at: "2026-12-16T08:00:00Z",
    updated_at: "2026-12-16T08:00:00Z",
    ...over,
  };
}

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  let current = bot();
  const history: unknown[] = [];
  const s = fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BASE}`]: () => json(200, { items: [current], next_cursor: null }),
    [`GET ${BASE}/${BOT_ID}`]: () => json(200, current),
    [`GET ${BASE}/${BOT_ID}/status-changes`]: () => json(200, { items: history }),
    [`GET ${BASE}/${BOT_ID}/gate`]: () => json(200, { run: gateRun(), governing: gateRun(), startable: false }),
    [`GET ${BASE}/${BOT_ID}/gate/estimate`]: () => json(200, { tokens: 525_000, micro_usd: null }),
    [`PATCH ${BASE}/${BOT_ID}`]: (call) => {
      const body = call.body as Record<string, unknown>;
      current = { ...current, ...body, settings: { ...current.settings, ...(body.settings as object) }, updated_at: "2026-12-16T09:00:00Z" } as typeof current;
      return json(200, current);
    },
    [`POST ${BASE}/${BOT_ID}/publish`]: (call) => {
      current = { ...current, status: "published", published_version: 3, updated_at: "2026-12-16T10:00:00Z" };
      history.unshift({ status: "published", reason: (call.body as { reason?: string }).reason ?? null, gate: "passed", content_version: 3, actor_id: "usr_x", created_at: "2026-12-16T10:00:00Z" });
      return json(200, current);
    },
    [`POST ${BASE}/${BOT_ID}/pause`]: () => {
      current = { ...current, status: "paused", updated_at: "2026-12-16T11:00:00Z" };
      return json(200, current);
    },
    ...extra,
  });
  return s;
}

function at(path: string, s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + path);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}

const calls = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path === path);

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("the bot list", () => {
  it("lists bots with their status and lets an editor create one by name", async () => {
    const user = userEvent.setup();
    const s = server("editor", { [`POST ${BASE}`]: () => json(201, bot({ name: "Kütüphane" })) });
    at(`/i/${INSTITUTION.id}/bots`, s);
    const row = (await screen.findByRole("link", { name: "Öğrenci İşleri Asistanı" })).closest("tr")!;
    expect(within(row).getByText("Taslak")).toBeTruthy();
    await noViolations();
    await user.click(screen.getByRole("button", { name: "Oluştur" }));
    expect(screen.getByText("Bir ad yazın.")).toBeTruthy();
    expect(calls(s, "POST", BASE)).toHaveLength(0);
    await user.type(screen.getByLabelText("Botun adı"), "Kütüphane");
    await user.click(screen.getByRole("button", { name: "Oluştur" }));
    await screen.findByRole("heading", { name: "Ayarlar" });
    expect(calls(s, "POST", BASE)[0]!.body).toEqual({ name: "Kütüphane" });
    expect(window.location.pathname).toBe(`/admin/i/${INSTITUTION.id}/bots/${BOT_ID}`);
  });

  it("shows a viewer the list and the settings without any way to change them (API-060)", async () => {
    const s = server("viewer");
    at(`/i/${INSTITUTION.id}/bots`, s);
    await screen.findByRole("link", { name: "Öğrenci İşleri Asistanı" });
    expect(screen.queryByRole("button", { name: "Oluştur" })).toBeNull();
    await userEvent.setup().click(screen.getByRole("link", { name: "Öğrenci İşleri Asistanı" }));
    await screen.findByRole("heading", { name: "Ayarlar" });
    expect(screen.getByText("Bu ayarları yalnız Owner ve Editor değiştirebilir.")).toBeTruthy();
    expect(screen.getByLabelText("Ad").matches(":disabled")).toBe(true);
    expect(screen.getByLabelText("Cevapta kullanılan kaynak parça sayısı").matches(":disabled")).toBe(true);
    expect(screen.queryByRole("button", { name: "Kaydet" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Yayınla" })).toBeNull();
    expect(screen.getByText("Botu yalnız Owner yayınlayabilir ya da duraklatabilir.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Botu sil" })).toBeNull();
    await noViolations();
  });
});

describe("the settings form", () => {
  it("checks fields before sending, then saves everything with top_k", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    const name = await screen.findByLabelText("Ad");
    await noViolations();
    await user.clear(name);
    await user.clear(screen.getByLabelText("Kısa ad"));
    await user.type(screen.getByLabelText("Kısa ad"), "Kötü Ad");
    await user.click(screen.getByRole("checkbox", { name: "Türkçe" }));
    await user.clear(screen.getByLabelText("Duyuru süresi (gün)"));
    await user.type(screen.getByLabelText("Duyuru süresi (gün)"), "0");
    const questions = screen.getByLabelText("Örnek sorular");
    await user.clear(questions);
    await user.type(questions, Array.from({ length: 9 }, (_, i) => `Soru ${i + 1}?`).join("{enter}"));
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByText("Bir ad yazın.")).toBeTruthy();
    expect(screen.getByText("Küçük harf, rakam ve tek tire kullanın.")).toBeTruthy();
    expect(screen.getByText("En az bir dil seçin.")).toBeTruthy();
    expect(screen.getByText("1 ile 3650 arasında bir gün sayısı yazın.")).toBeTruthy();
    expect(screen.getByText("En çok 8 örnek soru eklenebilir.")).toBeTruthy();
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(calls(s, "PATCH", `${BASE}/${BOT_ID}`)).toHaveLength(0);

    await user.type(name, "Yeni Ad");
    await user.clear(screen.getByLabelText("Kısa ad"));
    await user.type(screen.getByLabelText("Kısa ad"), "yeni-ad");
    await user.click(screen.getByRole("checkbox", { name: "İngilizce" }));
    await user.clear(screen.getByLabelText("Duyuru süresi (gün)"));
    await user.type(screen.getByLabelText("Duyuru süresi (gün)"), "90");
    await user.clear(questions);
    await user.type(questions, "Staj ne zaman?{enter}{enter}  Burs var mı?  ");
    await user.selectOptions(screen.getByLabelText("Cevapta kullanılan kaynak parça sayısı"), "8");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Kaydedildi.")).toBeTruthy();
    expect(calls(s, "PATCH", `${BASE}/${BOT_ID}`)[0]!.body).toEqual({
      name: "Yeni Ad",
      slug: "yeni-ad",
      description: "Kayıt ve staj soruları",
      topic_profile: "",
      sample_questions: ["Staj ne zaman?", "Burs var mı?"],
      languages: ["en"],
      settings: { announcement_ttl_days: 90, contact_info: "oidb@uni.edu.tr", top_k: 8 },
    });
    expect(screen.getByRole("heading", { name: "Yeni Ad" })).toBeTruthy();
  });

  it("marks the field the server refused: a taken slug, a field a 422 names", async () => {
    const user = userEvent.setup();
    let answer: () => Response = () => problem(409, "slug_taken", "Bu kısa ad bu kurumda zaten kullanılıyor.");
    const s = server("owner", { [`PATCH ${BASE}/${BOT_ID}`]: () => answer() });
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    await screen.findByLabelText("Ad");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Bu kısa ad bu kurumda zaten kullanılıyor.")).toBeTruthy();
    expect(screen.getByLabelText("Kısa ad").getAttribute("aria-invalid")).toBe("true");
    expect(screen.queryByRole("alert")).toBeNull(); // shown at the field, not twice

    answer = () =>
      new Response(JSON.stringify({ type: "x", title: "İstek geçersiz.", status: 422, code: "invalid_request", request_id: "r", fields: ["settings.top_k", "sample_questions.0"] }), {
        status: 422,
        headers: { "Content-Type": "application/problem+json" },
      });
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(screen.getByLabelText("Cevapta kullanılan kaynak parça sayısı").getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByLabelText("Örnek sorular").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getAllByText("Bu alanın değeri kabul edilmedi.")).toHaveLength(2);

    answer = () => problem(400, "invalid_request", "İstek geçersiz.");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect((await screen.findByRole("alert")).textContent).toBe("İstek geçersiz."); // no field named: said once, above
  });
});

describe("publishing and pausing", () => {
  it("checks a reason that is given, asks for a fresh code when the server wants one, and shows the history", async () => {
    const user = userEvent.setup();
    let fresh = false;
    const s = server("owner", {
      "POST /auth/mfa/step-up": () => {
        fresh = true;
        return empty();
      },
    });
    const publish = s.routes[`POST ${BASE}/${BOT_ID}/publish`]!;
    s.routes[`POST ${BASE}/${BOT_ID}/publish`] = (call) => (fresh ? publish(call) : problem(403, "step_up_required"));
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    await screen.findByText("Henüz bir durum değişikliği yok.");
    await user.type(await screen.findByLabelText("Gerekçe (isteğe bağlı)"), "Kaynak");
    await user.click(screen.getByRole("button", { name: "Yayınla" }));
    expect(screen.getByText("Gerekçe en az 10 karakter olmalı.")).toBeTruthy();
    expect(calls(s, "POST", `${BASE}/${BOT_ID}/publish`)).toHaveLength(0);

    await user.type(screen.getByLabelText("Gerekçe (isteğe bağlı)"), "lar elle kontrol edildi.");
    await user.click(screen.getByRole("button", { name: "Yayınla" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Doğrulama kodu"), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("Bot yayına alındı.")).toBeTruthy();
    expect(calls(s, "POST", `${BASE}/${BOT_ID}/publish`).map((c) => c.body)).toEqual([
      { reason: "Kaynaklar elle kontrol edildi." },
      { reason: "Kaynaklar elle kontrol edildi." },
    ]);
    expect(screen.getByText("Yayında", { selector: ".jb-status" })).toBeTruthy();
    expect(await screen.findByText("Kaynaklar elle kontrol edildi.", { selector: "p" })).toBeTruthy();
    expect((screen.getByLabelText("Gerekçe") as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByRole("button", { name: "Duraklat" })).toBeTruthy();
    await noViolations();
  });

  it("pauses a published bot with a reason", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`GET ${BASE}/${BOT_ID}`]: () => json(200, bot({ status: "published", published_version: 3 })) });
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    expect(await screen.findByText("Yayındaki içerik sürümü: 3")).toBeTruthy();
    await user.type(screen.getByLabelText("Gerekçe"), "Yanlış duyuru düzeltiliyor.");
    await user.click(screen.getByRole("button", { name: "Duraklat" }));
    expect(await screen.findByText("Bot duraklatıldı.")).toBeTruthy();
    expect(calls(s, "POST", `${BASE}/${BOT_ID}/pause`)[0]!.body).toEqual({ reason: "Yanlış duyuru düzeltiliyor." });
  });

  it("shows an editor the status but no way to change it", async () => {
    const s = server("editor");
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    expect(await screen.findByText("Botu yalnız Owner yayınlayabilir ya da duraklatabilir.")).toBeTruthy();
    expect(screen.queryByLabelText("Gerekçe")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Botu sil" })).toBeNull();
  });
});

describe("review round 1", () => {
  it("keeps unsaved settings edits across a publish, and drops the stale saved notice", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    const description = await screen.findByLabelText("Açıklama");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Kaydedildi.")).toBeTruthy();
    await user.clear(screen.getByLabelText("Açıklama"));
    await user.type(screen.getByLabelText("Açıklama"), "Henüz kaydedilmedi");
    await user.type(await screen.findByLabelText("Gerekçe (isteğe bağlı)"), "Kaynaklar elle kontrol edildi.");
    await user.click(screen.getByRole("button", { name: "Yayınla" }));
    expect(await screen.findByText("Bot yayına alındı.")).toBeTruthy();
    expect((screen.getByLabelText("Açıklama") as HTMLTextAreaElement).value).toBe("Henüz kaydedilmedi");
    expect(screen.queryByText("Kaydedildi.")).toBeNull();
    expect(description.isConnected).toBe(true); // the same form, not a new one
  });

  it("counts lengths as the server does: an emoji is one character", async () => {
    const user = userEvent.setup();
    const wide = "🎓".repeat(70); // 70 code points, 140 UTF-16 units
    const s = server("owner", {
      [`GET ${BASE}`]: () => json(200, { items: [bot({ name: wide })], next_cursor: null }),
      [`GET ${BASE}/${BOT_ID}`]: () => json(200, bot({ name: wide })),
    });
    at(`/i/${INSTITUTION.id}/bots`, s);
    await user.click(await screen.findByRole("link", { name: wide }));
    const name = await screen.findByLabelText("Ad");
    await user.clear(name);
    await user.type(name, "🎓".repeat(121));
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByText("Bu alan çok uzun.")).toBeTruthy();
    await user.type(name, "{backspace}{backspace}"); // one emoji is two UTF-16 units
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(calls(s, "PATCH", `${BASE}/${BOT_ID}`)).toHaveLength(1));
    expect([...(calls(s, "PATCH", `${BASE}/${BOT_ID}`)[0]!.body as { name: string }).name]).toHaveLength(120);
  });
});

describe("deleting (API-061)", () => {
  it("is possible only once the name is typed in full, then returns to the list", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`POST ${BASE}/${BOT_ID}/delete`]: () => empty() });
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    await screen.findByRole("heading", { name: "Botu sil" });
    const button = screen.getByRole("button", { name: "Botu kalıcı olarak sil" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await user.type(screen.getByLabelText("Botun adı"), "Öğrenci İşleri");
    expect(button.disabled).toBe(true);
    await user.type(screen.getByLabelText("Botun adı"), " Asistanı");
    expect(button.disabled).toBe(false);
    await user.click(button);
    await waitFor(() => expect(window.location.pathname).toBe(`/admin/i/${INSTITUTION.id}/bots`));
    expect(calls(s, "POST", `${BASE}/${BOT_ID}/delete`)[0]!.body).toEqual({ confirm_name: "Öğrenci İşleri Asistanı" });
  });

  it("says a bot that is gone (or another institution's) is not found", async () => {
    const s = server("owner", { [`GET ${BASE}/${BOT_ID}`]: () => problem(404, "not_found") });
    at(`/i/${INSTITUTION.id}/bots/${BOT_ID}`, s);
    expect(await screen.findByRole("heading", { name: "Sayfa bulunamadı." })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Botlara dön" })).toBeTruthy();
  });
});
