/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The audit log screen (#113, ARC-030, API-006, SEC-045).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { localDayStart } from "../src/api/schemas";
import { empty, fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BASE = `/institutions/${INSTITUTION.id}`;
const ME = "usr_" + "M".repeat(22);
const PAGE = `/i/${INSTITUTION.id}/audit`;

const entry = (index: number, action: string, over: Record<string, unknown> = {}) => ({
  chain_index: index,
  created_at: "2026-12-16T08:00:00Z",
  actor_type: "user",
  actor_id: ME,
  action,
  target: "usr_" + "L".repeat(22),
  metadata: { from: "editor", to: "viewer" },
  ...over,
});

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(extra: Parameters<typeof fakeServer>[0] = {}, role: "owner" | "editor" | "viewer" = "owner") {
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BASE}/members`]: () =>
      json(200, { items: [{ id: ME, email: "sahip@yildiz.edu.tr", role: "owner", joined_at: "2026-12-01T09:00:00Z", totp_enabled: true, is_me: true }], next_cursor: null }),
    [`GET ${BASE}/audit`]: (call) =>
      call.path.includes("cursor=")
        ? json(200, { items: [entry(1, "institution.created", { actor_type: "system", actor_id: null, target: null, metadata: {} })], next_cursor: null })
        : json(200, { items: [entry(3, "member.role_changed"), entry(2, "future.thing", { actor_id: "key_" + "K".repeat(22) })], next_cursor: "c1" }),
    ...extra,
  });
}

function at(s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + PAGE);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const auditCalls = (s: ReturnType<typeof fakeServer>) =>
  s.calls.filter((c) => c.method === "GET" && c.path.startsWith(`${BASE}/audit?`)).map((c) => new URLSearchParams(c.path.split("?")[1]));

beforeEach(() => window.history.replaceState(null, "", "/admin/"));
afterEach(() => vi.restoreAllMocks());

describe("the audit log", () => {
  it("lists entries in the panel's words, actors by e-mail, the rest as recorded; no axe violations", async () => {
    at(server());
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows[1]!.textContent).toContain("Rol değişti");
    expect(rows[1]!.textContent).toContain("sahip@yildiz.edu.tr");
    expect(rows[1]!.textContent).toContain("from: editor, to: viewer");
    expect(rows[2]!.textContent).toContain("future.thing"); // an action the panel has no name for
    expect(rows[2]!.textContent).toContain("key_" + "K".repeat(22)); // an actor that is not a member
    await noViolations();
  });

  it("pages on with the cursor; a system entry names the system", async () => {
    const user = userEvent.setup();
    const s = server();
    at(s);
    await user.click(await screen.findByRole("button", { name: "Daha fazla göster" }));
    expect(await screen.findByText("Kurum oluşturuldu")).toBeTruthy();
    expect(screen.getByText("Sistem")).toBeTruthy();
    expect(auditCalls(s).at(-1)!.get("cursor")).toBe("c1");
    expect(screen.queryByRole("button", { name: "Daha fazla göster" })).toBeNull();
  });

  it("sends the filters: a category, an actor, and whole local days", async () => {
    const user = userEvent.setup();
    const s = server();
    at(s);
    await screen.findByRole("table");
    await user.selectOptions(screen.getByLabelText("Tür"), "member");
    await user.selectOptions(screen.getByLabelText("Kim"), ME);
    await user.type(screen.getByLabelText("Başlangıç günü"), "2026-12-01");
    await user.type(screen.getByLabelText("Bitiş günü"), "2026-12-07");
    await waitFor(() => expect(auditCalls(s).at(-1)!.get("until")).toBe(localDayStart("2026-12-08")));
    const last = auditCalls(s).at(-1)!;
    expect(last.get("action")).toBe("member");
    expect(last.get("actor")).toBe(ME);
    expect(last.get("since")).toBe(localDayStart("2026-12-01"));
  });

  it("a backwards range is pointed out and never sent", async () => {
    const user = userEvent.setup();
    const s = server();
    at(s);
    await screen.findByRole("table");
    await user.type(screen.getByLabelText("Bitiş günü"), "2026-12-01");
    await user.type(screen.getByLabelText("Başlangıç günü"), "2026-12-05");
    expect((await screen.findByRole("alert")).textContent).toBe("Başlangıç günü bitiş gününden sonra olamaz.");
    expect(screen.getByLabelText("Başlangıç günü").getAttribute("aria-invalid")).toBe("true");
    expect(screen.queryByRole("table")).toBeNull();
    expect(auditCalls(s).some((q) => q.get("since") === localDayStart("2026-12-05"))).toBe(false);
    expect(screen.getByRole("button", { name: "Dosyayı indir" })).toHaveProperty("disabled", true);
  });

  it("shows metadata as text, never as markup", async () => {
    const hostile = '<img src=x onerror="alert(1)">';
    at(server({ [`GET ${BASE}/audit`]: () => json(200, { items: [entry(1, "bot.updated", { metadata: { name: hostile } })], next_cursor: null }) }));
    expect(await screen.findByText(`name: ${hostile}`)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("is for owners only: an editor is told, and nothing is asked", async () => {
    const s = server({}, "editor");
    at(s);
    expect(await screen.findByText("Bu sayfayı yalnız kurumun sahipleri (Owner) görebilir.")).toBeTruthy();
    expect(s.calls.some((c) => c.path.includes("/audit") || c.path.includes("/members"))).toBe(false);
  });
});

describe("the export", () => {
  it("asks for a fresh code, sends the filters, and hands the file to the browser", async () => {
    const user = userEvent.setup();
    const created = vi.fn((blob: Blob) => (blob.size >= 0 ? "blob:audit" : ""));
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() }));
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("audit-x.jsonl");
    });
    let asked = 0;
    const s = server({
      [`POST ${BASE}/audit/export`]: () =>
        ++asked === 1
          ? problem(403, "step_up_required")
          : new Response("{}\n", { status: 200, headers: { "Content-Type": "application/x-ndjson", "Content-Disposition": 'attachment; filename="audit-x.jsonl"' } }),
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(s);
    await screen.findByRole("table");
    await user.selectOptions(screen.getByLabelText("Tür"), "widget");
    await user.selectOptions(screen.getByLabelText("Biçim"), "jsonl");
    await user.click(screen.getByRole("button", { name: "Dosyayı indir" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("Dosya indirildi.")).toBeTruthy();
    expect(clicked).toHaveBeenCalledTimes(1);
    expect(created).toHaveBeenCalledTimes(1);
    const posts = s.calls.filter((c) => c.method === "POST" && c.path === `${BASE}/audit/export`);
    expect(posts.map((c) => c.body)).toEqual([
      { format: "jsonl", action: "widget" },
      { format: "jsonl", action: "widget" },
    ]);
    expect(posts[1]!.headers["X-Justbot-CSRF"]).toBe("1");
  });

  it("a refusal is shown and nothing is downloaded", async () => {
    const user = userEvent.setup();
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    at(server({ [`POST ${BASE}/audit/export`]: () => problem(400, "export_too_large", "Çok fazla kayıt.") }));
    await screen.findByRole("table");
    await user.click(screen.getByRole("button", { name: "Dosyayı indir" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Çok fazla kayıt.");
    expect(clicked).not.toHaveBeenCalled();
    expect(screen.queryByText("Dosya indirildi.")).toBeNull();
  });
});
