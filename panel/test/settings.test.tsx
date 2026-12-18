/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The institution settings screen (#113, SEC-030, SEC-045, SEC-050, SEC-132, API-060).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { href, parseRoute } from "../src/router";
import { empty, fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BASE = `/institutions/${INSTITUTION.id}`;
const PAGE = `/i/${INSTITUTION.id}/settings`;
const GRANT = "sag_" + "G".repeat(22);

const grant = (over: Record<string, unknown> = {}) => ({
  id: GRANT, staff_email: "destek@justbot.test", scope: "metadata", reason: "Bot cevapları yavaş, inceleme",
  created_at: "2026-12-17T09:00:00Z", expires_at: "2026-12-18T09:00:00Z", revoked_at: null as string | null, active: true, ...over,
});

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  let settings = { student_number_format: null as string | null, conversation_retention_days: 90, max_retention_days: 90 };
  let grants = [grant()];
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BASE}/settings`]: () => json(200, settings),
    [`PATCH ${BASE}/settings`]: (call) => {
      settings = { ...settings, ...(call.body as object) };
      return json(200, { ...settings, conversations_capped: 0 });
    },
    [`GET ${BASE}/support-grants`]: () => json(200, { items: grants, next_cursor: null }),
    [`POST ${BASE}/support-grants`]: (call) => {
      const body = call.body as { staff_email: string; scope: string; reason: string };
      const made = grant({ id: "sag_" + "H".repeat(22), staff_email: body.staff_email, scope: body.scope, reason: body.reason });
      grants = [made, ...grants];
      return json(201, made);
    },
    [`POST ${BASE}/support-grants/${GRANT}/revoke`]: () => {
      grants = grants.map((g) => ({ ...g, active: false, revoked_at: "2026-12-17T10:00:00Z" }));
      return empty();
    },
    ...extra,
  });
}

function at(s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + PAGE);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const sent = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path === path);

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("route and access", () => {
  it("parses and builds the settings path", () => {
    expect(parseRoute(`/admin${PAGE}`)).toEqual({ name: "settings", institutionId: INSTITUTION.id });
    expect(href({ name: "settings", institutionId: INSTITUTION.id })).toBe(`/admin${PAGE}`);
    expect(parseRoute(`/admin${PAGE}/x`)).toEqual({ name: "notFound" });
  });

  it("is in the menu for owners; no axe violations", async () => {
    at(server("owner"));
    const nav = await screen.findByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Kurum ayarları" })).toBeTruthy();
    await screen.findByLabelText("Öğrenci numarası deseni");
    await screen.findByText("destek@justbot.test");
    await noViolations();
  });

  it.each(["editor", "viewer"] as const)("a %s is told, and nothing is asked", async (role) => {
    const s = server(role);
    at(s);
    expect(await screen.findByText("Bu sayfayı yalnız kurumun sahipleri (Owner) görebilir.")).toBeTruthy();
    expect(within(screen.getByRole("navigation")).queryByRole("link", { name: "Kurum ayarları" })).toBeNull();
    expect(s.calls.some((c) => c.path.includes("/settings") || c.path.includes("/support-grants"))).toBe(false);
  });
});

describe("settings", () => {
  it("checks the format before sending, shows an example, and sends only what changed after a fresh code", async () => {
    const user = userEvent.setup();
    let asked = 0;
    const s = server("owner", {
      [`PATCH ${BASE}/settings`]: (call) =>
        ++asked === 1
          ? problem(403, "step_up_required")
          : json(200, { student_number_format: (call.body as { student_number_format: string }).student_number_format, conversation_retention_days: 90, max_retention_days: 90, conversations_capped: 0 }),
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(s);
    const box = await screen.findByLabelText("Öğrenci numarası deseni");
    await user.type(box, "20###");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Desende en az altı # (rakam yeri) olmalı.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/settings`)).toHaveLength(0);
    await user.type(box, "###");
    expect(screen.getByText(/Örnek: 20258147/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    const dialog = await screen.findByRole("dialog");
    // Its code form must not sit inside the settings form: a nested form submits the page.
    expect(dialog.parentElement?.closest("form")).toBeNull();
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("Ayarlar kaydedildi.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/settings`).map((c) => c.body)).toEqual([{ student_number_format: "20######" }, { student_number_format: "20######" }]);
  });

  it("refuses a malformed format and an out-of-range period without sending", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(s);
    await user.type(await screen.findByLabelText("Öğrenci numarası deseni"), "<script>");
    const days = screen.getByLabelText("Konuşma saklama süresi (gün)");
    await user.clear(days);
    await user.type(days, "91");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText(/Desen yalnız/)).toBeTruthy();
    expect(screen.getByText("Saklama süresi 1 ile 90 gün arasında olmalı.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/settings`)).toHaveLength(0);
  });

  it("warns before shortening, and says how many conversations were brought forward", async () => {
    const user = userEvent.setup();
    const s = server("owner", {
      [`PATCH ${BASE}/settings`]: () => json(200, { student_number_format: null, conversation_retention_days: 30, max_retention_days: 90, conversations_capped: 12 }),
    });
    at(s);
    const days = await screen.findByLabelText("Konuşma saklama süresi (gün)");
    expect(screen.queryByText(/geri alınamaz/)).toBeNull();
    await user.clear(days);
    await user.type(days, "30");
    expect(screen.getByText(/geri alınamaz/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Ayarlar kaydedildi. 12 konuşmanın silinme zamanı öne çekildi.")).toBeTruthy();
    expect(sent(s, "PATCH", `${BASE}/settings`).map((c) => c.body)).toEqual([{ conversation_retention_days: 30 }]);
    await waitFor(() => expect((screen.getByLabelText("Konuşma saklama süresi (gün)") as HTMLInputElement).value).toBe("30"));
  });

  it("an unchanged form sends nothing; clearing the format sends null", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`GET ${BASE}/settings`]: () => json(200, { student_number_format: "20######", conversation_retention_days: 90, max_retention_days: 90 }) });
    at(s);
    const box = await screen.findByLabelText("Öğrenci numarası deseni");
    expect((box as HTMLInputElement).value).toBe("20######");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Değişiklik yok.")).toBeTruthy();
    await user.clear(box);
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await screen.findByText("Ayarlar kaydedildi.");
    expect(sent(s, "PATCH", `${BASE}/settings`).map((c) => c.body)).toEqual([{ student_number_format: null }]);
  });

  it("shows the server's refusal", async () => {
    const user = userEvent.setup();
    at(server("owner", { [`PATCH ${BASE}/settings`]: () => problem(422, "invalid_student_number_format", "Desen geçersiz.") }));
    await user.type(await screen.findByLabelText("Öğrenci numarası deseni"), "20######");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Desen geçersiz.");
  });
});

describe("support access", () => {
  it("grants after checking the form and a fresh code, and lists the grant", async () => {
    const user = userEvent.setup();
    let asked = 0;
    const s = server("owner", {
      [`POST ${BASE}/support-grants`]: (call) => {
        if (++asked === 1) return problem(403, "step_up_required");
        const body = call.body as { staff_email: string; scope: string; reason: string };
        return json(201, grant({ id: "sag_" + "H".repeat(22), ...body }));
      },
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(s);
    const form = await screen.findByRole("form", { name: "Yeni destek izni" });
    await user.type(within(form).getByLabelText("Personel e-postası"), "destek2@justbot.test");
    await user.type(within(form).getByLabelText("Gerekçe"), "kısa");
    await user.click(within(form).getByRole("button", { name: "Erişim ver" }));
    expect(within(form).getByText("Gerekçe en az 10 karakter olmalı.")).toBeTruthy();
    await user.type(within(form).getByLabelText("Gerekçe"), " değil, yavaşlık incelemesi");
    await user.selectOptions(within(form).getByLabelText("Kapsam"), "content");
    const hours = within(form).getByLabelText("Süre (saat, en çok 72)");
    await user.clear(hours);
    await user.type(hours, "73");
    await user.click(within(form).getByRole("button", { name: "Erişim ver" }));
    expect(within(form).getByText("Süre 1 ile 72 saat arasında olmalı.")).toBeTruthy();
    await user.clear(hours);
    await user.type(hours, "8");
    await user.click(within(form).getByRole("button", { name: "Erişim ver" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.parentElement?.closest("form")).toBeNull();
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText(/destek2@justbot.test için .* erişimi verildi/)).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/support-grants`).at(-1)!.body).toEqual({
      staff_email: "destek2@justbot.test", scope: "content", hours: 8, reason: "kısa değil, yavaşlık incelemesi",
    });
  });

  it("revokes an active grant; the reason shows as text", async () => {
    const user = userEvent.setup();
    const hostile = '<img src=x onerror="alert(1)"> gerekçe';
    const s = server("owner", { [`GET ${BASE}/support-grants`]: () => json(200, { items: [grant({ reason: hostile })], next_cursor: null }) });
    at(s);
    expect(await screen.findByText(hostile)).toBeTruthy();
    expect(document.querySelector("main img")).toBeNull();
    await user.click(screen.getByRole("button", { name: "destek@justbot.test erişimini kaldır" }));
    expect(await screen.findByText("Destek erişimi kaldırıldı.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/support-grants/${GRANT}/revoke`)).toHaveLength(1);
  });

  it("a past grant has no revoke button", async () => {
    at(server("owner", { [`GET ${BASE}/support-grants`]: () => json(200, { items: [grant({ active: false })], next_cursor: null }) }));
    expect(await screen.findByText("Süresi doldu")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /erişimini kaldır/ })).toBeNull();
  });
});
