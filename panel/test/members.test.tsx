/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// The members and invites screen (#113, SEC-049, SEC-045, API-060, API-061).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { href, parseRoute } from "../src/router";
import { empty, fakeServer, INSTITUTION, json, problem } from "./fakeServer";

const BASE = `/institutions/${INSTITUTION.id}`;
const ME = "usr_" + "M".repeat(22);
const ALI = "usr_" + "L".repeat(22);
const INV = "inv_" + "I".repeat(22);

const member = (id: string, email: string, role: string, over: Record<string, unknown> = {}) => ({
  id, email, role, joined_at: "2026-12-01T09:00:00Z", totp_enabled: true, is_me: id === ME, ...over,
});
const invite = (email: string, role = "viewer") => ({ id: INV, email, role, expires_at: "2026-12-20T09:00:00Z" });

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  let members = [member(ME, "sahip@yildiz.edu.tr", "owner"), member(ALI, "ali@yildiz.edu.tr", "editor", { totp_enabled: false })];
  let invites = [invite("ayse@yildiz.edu.tr")];
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${BASE}/members`]: () => json(200, { items: members, next_cursor: null }),
    [`GET ${BASE}/invites`]: () => json(200, { items: invites, next_cursor: null }),
    [`POST ${BASE}/members/${ALI}/role`]: (call) => {
      const body = call.body as { role: string };
      members = members.map((m) => (m.id === ALI ? { ...m, role: body.role } : m));
      return json(200, members[1]);
    },
    [`POST ${BASE}/members/${ALI}/remove`]: () => {
      members = members.filter((m) => m.id !== ALI);
      return empty();
    },
    [`POST ${BASE}/invites`]: (call) => {
      const body = call.body as { email: string; role: string };
      invites = [...invites, { ...invite(body.email, body.role), id: "inv_" + "J".repeat(22) }];
      return json(201, invites.at(-1));
    },
    [`POST ${BASE}/invites/${INV}/revoke`]: () => {
      invites = invites.filter((i) => i.id !== INV);
      return empty();
    },
    ...extra,
  });
}

function at(path: string, s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", "/admin" + path);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}
const sent = (s: ReturnType<typeof fakeServer>, method: string, path: string) => s.calls.filter((c) => c.method === method && c.path === path);
const PAGE = `/i/${INSTITUTION.id}/members`;

beforeEach(() => window.history.replaceState(null, "", "/admin/"));

describe("routes", () => {
  it("parse and build the members and audit paths; anything longer is not found", () => {
    expect(parseRoute(`/admin${PAGE}`)).toEqual({ name: "members", institutionId: INSTITUTION.id });
    expect(parseRoute(`/admin/i/${INSTITUTION.id}/audit`)).toEqual({ name: "audit", institutionId: INSTITUTION.id });
    expect(href({ name: "members", institutionId: INSTITUTION.id })).toBe(`/admin${PAGE}`);
    expect(href({ name: "audit", institutionId: INSTITUTION.id })).toBe(`/admin/i/${INSTITUTION.id}/audit`);
    expect(parseRoute(`/admin${PAGE}/x`)).toEqual({ name: "notFound" });
    expect(parseRoute(`/admin/i/${INSTITUTION.id}/audit/x`)).toEqual({ name: "notFound" });
    expect(parseRoute("/admin/i/inst_bad/members")).toEqual({ name: "notFound" });
  });
});

describe("who sees it", () => {
  it("is in the menu for owners only", async () => {
    at(`/i/${INSTITUTION.id}/bots`, server("owner", { [`GET ${BASE}/bots`]: () => json(200, { items: [], next_cursor: null }) }));
    const nav = await screen.findByRole("navigation");
    expect(await within(nav).findByRole("link", { name: "Üyeler" })).toBeTruthy();
    expect(within(nav).getByRole("link", { name: "Denetim kaydı" })).toBeTruthy();
  });

  it.each(["editor", "viewer"] as const)("is hidden from a %s, and the page says so without asking the server", async (role) => {
    const s = server(role);
    at(PAGE, s);
    expect(await screen.findByText("Bu sayfayı yalnız kurumun sahipleri (Owner) görebilir.")).toBeTruthy();
    const nav = screen.getByRole("navigation");
    expect(within(nav).queryByRole("link", { name: "Üyeler" })).toBeNull();
    expect(within(nav).queryByRole("link", { name: "Denetim kaydı" })).toBeNull();
    expect(sent(s, "GET", `${BASE}/members?limit=100`)).toHaveLength(0);
    expect(s.calls.some((c) => c.path.includes("/members") || c.path.includes("/invites"))).toBe(false);
  });
});

describe("members", () => {
  it("lists members with role, two-step state and me marked; no axe violations", async () => {
    at(PAGE, server("owner"));
    const table = (await screen.findAllByRole("table"))[0]!;
    const rows = within(table).getAllByRole("row");
    expect(rows[1]!.textContent).toContain("sahip@yildiz.edu.tr");
    expect(rows[1]!.textContent).toContain("siz");
    expect(rows[2]!.textContent).toContain("Kurulmamış");
    expect((within(rows[2]!).getByLabelText("ali@yildiz.edu.tr için rol") as HTMLSelectElement).value).toBe("editor");
    await screen.findByText("ayse@yildiz.edu.tr");
    await noViolations();
  });

  it("changes a role only after a fresh code, then says so", async () => {
    const user = userEvent.setup();
    let asked = 0;
    const s = server("owner", {
      [`POST ${BASE}/members/${ALI}/role`]: () =>
        ++asked === 1 ? problem(403, "step_up_required") : json(200, member(ALI, "ali@yildiz.edu.tr", "viewer")),
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(PAGE, s);
    const select = await screen.findByLabelText("ali@yildiz.edu.tr için rol");
    expect(screen.queryByRole("button", { name: "Kaydet" })).toBeNull(); // nothing to save yet
    await user.selectOptions(select, "viewer");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("ali@yildiz.edu.tr artık İzleyici.")).toBeTruthy();
    expect(asked).toBe(2);
    expect(sent(s, "POST", `${BASE}/members/${ALI}/role`).map((c) => c.body)).toEqual([{ role: "viewer" }, { role: "viewer" }]);
  });

  it("shows the server's refusal for the last owner", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`POST ${BASE}/members/${ME}/role`]: () => problem(409, "last_owner", "Kurumun son sahibi.") });
    at(PAGE, s);
    await user.selectOptions(await screen.findByLabelText("sahip@yildiz.edu.tr için rol"), "editor");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Kurumun son sahibi.");
  });

  it("removes a member only with the e-mail typed in full (case aside)", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    await user.click(await screen.findByRole("button", { name: "ali@yildiz.edu.tr üyesini çıkar" }));
    const form = screen.getByRole("form", { name: "ali@yildiz.edu.tr kurumdan çıkarılsın mı?" });
    const confirm = within(form).getByRole("button", { name: "Çıkar" });
    await user.type(within(form).getByLabelText("Onay için e-posta adresi"), "ali@yildiz");
    expect(confirm).toHaveProperty("disabled", true);
    await user.type(within(form).getByLabelText("Onay için e-posta adresi"), ".EDU.tr ");
    expect(confirm).toHaveProperty("disabled", false);
    await user.click(confirm);
    expect(await screen.findByText("ali@yildiz.edu.tr kurumdan çıkarıldı.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/members/${ALI}/remove`).map((c) => c.body)).toEqual([{ confirm_email: "ali@yildiz.EDU.tr" }]);
    await waitFor(() => expect(screen.queryByRole("button", { name: "ali@yildiz.edu.tr üyesini çıkar" })).toBeNull());
  });

  it("a cancelled removal sends nothing", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    await user.click(await screen.findByRole("button", { name: "ali@yildiz.edu.tr üyesini çıkar" }));
    await user.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(screen.queryByRole("form", { name: "ali@yildiz.edu.tr kurumdan çıkarılsın mı?" })).toBeNull();
    expect(sent(s, "POST", `${BASE}/members/${ALI}/remove`)).toHaveLength(0);
  });

  it("removing myself leaves the institution's pages", async () => {
    const user = userEvent.setup();
    let gone = false;
    const s = server("owner", {
      "GET /institutions": () => json(200, { items: gone ? [] : [{ ...INSTITUTION, role: "owner" }], next_cursor: null }),
      [`POST ${BASE}/members/${ME}/remove`]: () => {
        gone = true;
        return empty();
      },
    });
    at(PAGE, s);
    await user.click(await screen.findByRole("button", { name: "sahip@yildiz.edu.tr üyesini çıkar" }));
    expect(screen.getByText(/Kendinizi çıkarıyorsunuz/)).toBeTruthy();
    await user.type(screen.getByLabelText("Onay için e-posta adresi"), "sahip@yildiz.edu.tr");
    await user.click(within(screen.getByRole("form", { name: /kurumdan çıkarılsın mı/ })).getByRole("button", { name: "Çıkar" }));
    await waitFor(() => expect(window.location.pathname).toBe("/admin/"));
    expect(await screen.findByText(/Henüz bir kuruma üye değilsiniz/)).toBeTruthy();
  });
});

describe("after a member change", () => {
  const invitesRead = (s: ReturnType<typeof fakeServer>) => s.calls.filter((c) => c.method === "GET" && c.path.startsWith(`${BASE}/invites`)).length;

  it("the invites list is read again after a removal (the member's invites are revoked with them)", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    await screen.findByText("ayse@yildiz.edu.tr");
    const before = invitesRead(s);
    await user.click(screen.getByRole("button", { name: "ali@yildiz.edu.tr üyesini çıkar" }));
    await user.type(screen.getByLabelText("Onay için e-posta adresi"), "ali@yildiz.edu.tr");
    await user.click(within(screen.getByRole("form", { name: /kurumdan çıkarılsın mı/ })).getByRole("button", { name: "Çıkar" }));
    await screen.findByText("ali@yildiz.edu.tr kurumdan çıkarıldı.");
    await waitFor(() => expect(invitesRead(s)).toBeGreaterThan(before));
  });

  it("the invites list is read again after a role change (a demoted owner's invites are revoked)", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    await screen.findByText("ayse@yildiz.edu.tr");
    const before = invitesRead(s);
    await user.selectOptions(screen.getByLabelText("ali@yildiz.edu.tr için rol"), "viewer");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await screen.findByText("ali@yildiz.edu.tr artık İzleyici.");
    await waitFor(() => expect(invitesRead(s)).toBeGreaterThan(before));
  });

  it("an earlier role refusal is cleared when a removal starts", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`POST ${BASE}/members/${ME}/role`]: () => problem(409, "last_owner", "Kurumun son sahibi.") });
    at(PAGE, s);
    await user.selectOptions(await screen.findByLabelText("sahip@yildiz.edu.tr için rol"), "editor");
    await user.click(screen.getByRole("button", { name: "Kaydet" }));
    await screen.findByText("Kurumun son sahibi.");
    await user.click(screen.getByRole("button", { name: "ali@yildiz.edu.tr üyesini çıkar" }));
    expect(screen.queryByText("Kurumun son sahibi.")).toBeNull();
  });
});

describe("invites", () => {
  it("checks the address before sending, then sends and lists the invite", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    const form = await screen.findByRole("form", { name: "Yeni davet" });
    await user.type(within(form).getByLabelText("E-posta"), "not an address");
    await user.click(within(form).getByRole("button", { name: "Davet gönder" }));
    expect(within(form).getByText("Geçerli bir e-posta adresi yazın.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/invites`)).toHaveLength(0);
    await user.clear(within(form).getByLabelText("E-posta"));
    await user.type(within(form).getByLabelText("E-posta"), "  mehmet@yildiz.edu.tr ");
    await user.selectOptions(within(form).getByLabelText("Rol"), "editor");
    await user.click(within(form).getByRole("button", { name: "Davet gönder" }));
    expect(await screen.findByText("mehmet@yildiz.edu.tr adresine davet gönderildi.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/invites`).map((c) => c.body)).toEqual([{ email: "mehmet@yildiz.edu.tr", role: "editor" }]);
    expect((within(form).getByLabelText("E-posta") as HTMLInputElement).value).toBe("");
  });

  it("an owner invite asks for a fresh code first", async () => {
    const user = userEvent.setup();
    let asked = 0;
    const s = server("owner", {
      [`POST ${BASE}/invites`]: () => (++asked === 1 ? problem(403, "step_up_required") : json(201, invite("yeni@yildiz.edu.tr", "owner"))),
      "POST /auth/mfa/step-up": () => empty(),
    });
    at(PAGE, s);
    const form = await screen.findByRole("form", { name: "Yeni davet" });
    await user.type(within(form).getByLabelText("E-posta"), "yeni@yildiz.edu.tr");
    await user.selectOptions(within(form).getByLabelText("Rol"), "owner");
    await user.click(within(form).getByRole("button", { name: "Davet gönder" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText(/kod/i), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("yeni@yildiz.edu.tr adresine davet gönderildi.")).toBeTruthy();
    expect(asked).toBe(2);
  });

  it("a cancelled code shows no error and sends nothing more", async () => {
    const user = userEvent.setup();
    const s = server("owner", { [`POST ${BASE}/invites`]: () => problem(403, "step_up_required") });
    at(PAGE, s);
    const form = await screen.findByRole("form", { name: "Yeni davet" });
    await user.type(within(form).getByLabelText("E-posta"), "yeni@yildiz.edu.tr");
    await user.click(within(form).getByRole("button", { name: "Davet gönder" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Vazgeç" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(within(form).queryByRole("alert")).toBeNull();
    expect(sent(s, "POST", `${BASE}/invites`)).toHaveLength(1);
  });

  it("revokes a pending invite", async () => {
    const user = userEvent.setup();
    const s = server("owner");
    at(PAGE, s);
    await user.click(await screen.findByRole("button", { name: "ayse@yildiz.edu.tr davetini iptal et" }));
    expect(await screen.findByText("ayse@yildiz.edu.tr daveti iptal edildi.")).toBeTruthy();
    expect(await screen.findByText("Bekleyen davet yok.")).toBeTruthy();
    expect(sent(s, "POST", `${BASE}/invites/${INV}/revoke`)).toHaveLength(1);
  });

  it("shows member e-mails as text, never as markup", async () => {
    const hostile = '<img src=x onerror="alert(1)">@x.tr';
    at(PAGE, server("owner", { [`GET ${BASE}/invites`]: () => json(200, { items: [invite(hostile)], next_cursor: null }) }));
    expect(await screen.findByText(hostile)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });
});
