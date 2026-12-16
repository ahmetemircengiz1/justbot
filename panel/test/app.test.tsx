/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { empty, fakeServer, INSTITUTION, json, OTHER, problem } from "./fakeServer";

const SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function signedInServer(extra: Parameters<typeof fakeServer>[0] = {}) {
  return fakeServer({
    "GET /institutions": () => json(200, { items: [INSTITUTION, OTHER], next_cursor: null }),
    "POST /auth/logout": () => empty(),
    ...extra,
  });
}

function start(server: ReturnType<typeof fakeServer>, languages: string[] = ["tr-TR"]) {
  return render(<App fetch={server.fetch} storage={null} languages={languages} />);
}

describe("signing in (SEC-043, SEC-044)", () => {
  it("checks the fields, shows the server's refusal, and goes on to the second step", async () => {
    const user = userEvent.setup();
    let attempts = 0;
    const server = fakeServer({
      "GET /institutions": () => problem(401, "unauthorized"),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
      "POST /auth/login": () => (++attempts === 1 ? problem(401, "invalid_credentials", "E-posta veya parola hatalı.") : json(200, { mfa: "verify" })),
    });
    start(server);
    const email = await screen.findByLabelText("E-posta");
    await noViolations();
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    expect(screen.getByText("E-posta adresinizi yazın.")).toBeTruthy();
    expect(email.getAttribute("aria-invalid")).toBe("true");
    expect(server.calls.some((c) => c.path === "/auth/login")).toBe(false);

    await user.type(email, "editor@yildiz.edu.tr");
    await user.type(screen.getByLabelText("Parola"), "wrong password");
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    expect((await screen.findByRole("alert")).textContent).toBe("E-posta veya parola hatalı.");
    expect((screen.getByLabelText("Parola") as HTMLInputElement).value).toBe(""); // never kept after a try

    await user.type(screen.getByLabelText("Parola"), "right password");
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    expect(await screen.findByRole("heading", { name: "İki adımlı doğrulama" })).toBeTruthy();
    const login = server.calls.filter((c) => c.path === "/auth/login").at(-1)!;
    expect(login.body).toEqual({ email: "editor@yildiz.edu.tr", password: "right password" });
    expect(login.headers["X-Justbot-CSRF"]).toBe("1");
  });

  it("verifies a code (or a recovery code) and opens the panel on the first institution", async () => {
    const user = userEvent.setup();
    let verified = false;
    const server = fakeServer({
      "GET /institutions": () => (verified ? json(200, { items: [INSTITUTION, OTHER], next_cursor: null }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
      "POST /auth/login": () => json(200, { mfa: "verify" }),
      "POST /auth/mfa/totp/verify": (call) => {
        if ((call.body as { code: string }).code !== "123456") return problem(400, "invalid_mfa_code", "Doğrulama kodu geçersiz.");
        verified = true;
        return empty();
      },
    });
    start(server);
    await user.type(await screen.findByLabelText("E-posta"), "a@b.edu.tr");
    await user.type(screen.getByLabelText("Parola"), "pw");
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    const code = await screen.findByLabelText("Doğrulama kodu");
    await noViolations();
    await user.type(code, "12345");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect(screen.getByText("Kod 6 rakamdan oluşur.")).toBeTruthy();
    await user.clear(code);
    await user.type(code, "000 000");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Doğrulama kodu geçersiz.");
    await user.type(screen.getByLabelText("Doğrulama kodu"), "123 456");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    expect(window.location.pathname).toBe(`/admin/i/${INSTITUTION.id}`);
    expect(screen.getByText("Sahip")).toBeTruthy();
    await noViolations();
  });

  it("uses a recovery code when the phone is gone", async () => {
    const user = userEvent.setup();
    let verified = false;
    const server = fakeServer({
      "GET /institutions": () => (verified ? json(200, { items: [INSTITUTION], next_cursor: null }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
      "POST /auth/login": () => json(200, { mfa: "verify" }),
      "POST /auth/mfa/recovery": () => {
        verified = true;
        return json(200, { remaining_recovery_codes: 7 });
      },
    });
    start(server);
    await user.type(await screen.findByLabelText("E-posta"), "a@b.edu.tr");
    await user.type(screen.getByLabelText("Parola"), "pw");
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    await user.click(await screen.findByRole("button", { name: "Kurtarma kodu kullan" }));
    await user.type(screen.getByLabelText("Kurtarma kodu"), " abcd-efgh ");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    expect(server.calls.find((c) => c.path === "/auth/mfa/recovery")!.body).toEqual({ code: "abcd-efgh" });
    // Review round 5: the count left is said once the panel opens.
    expect(screen.getByText(/Kalan kurtarma kodu: 7/)).toBeTruthy();
  });

  it("enrols TOTP first when there is none, and shows the recovery codes once", async () => {
    const user = userEvent.setup();
    let enrolled = false;
    const server = fakeServer({
      "GET /institutions": () => (enrolled ? json(200, { items: [INSTITUTION], next_cursor: null }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
      "POST /auth/login": () => json(200, { mfa: "enroll" }),
      "POST /auth/mfa/totp/setup": () => json(200, { secret: SECRET, otpauth_uri: `otpauth://totp/justbot:a?secret=${SECRET}&issuer=justbot` }),
      "POST /auth/mfa/totp/confirm": () => {
        enrolled = true;
        return json(200, { recovery_codes: ["aaaa-bbbb", "cccc-dddd"] });
      },
    });
    start(server);
    await user.type(await screen.findByLabelText("E-posta"), "a@b.edu.tr");
    await user.type(screen.getByLabelText("Parola"), "pw");
    await user.click(screen.getByRole("button", { name: "Giriş yap" }));
    expect(await screen.findByText("JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP")).toBeTruthy();
    await noViolations();
    expect(server.calls.filter((c) => c.path === "/auth/mfa/totp/setup")).toHaveLength(1);
    await user.type(screen.getByLabelText("Doğrulama kodu"), "654321");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect(await screen.findByText("aaaa-bbbb")).toBeTruthy();
    expect(screen.queryByText(/JBSW/)).toBeNull(); // the secret is gone from the page
    const go = screen.getByRole("button", { name: "Devam et" });
    expect((go as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByLabelText("Kodları güvenli bir yere kaydettim."));
    await user.click(go);
    expect(await screen.findByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    expect(screen.queryByText("aaaa-bbbb")).toBeNull();
  });

  it("leaves a half-open session alone: another tab may be finishing it (review round 8)", async () => {
    const user = userEvent.setup();
    const server = fakeServer({
      "GET /institutions": () => problem(403, "forbidden"),
      "POST /auth/logout": () => empty(),
    });
    start(server);
    expect(await screen.findByText(/yarım kalmış bir giriş var/)).toBeTruthy();
    expect(server.calls.some((c) => c.path === "/auth/logout")).toBe(false);
    await noViolations();
    await user.click(screen.getByRole("button", { name: "Baştan başla" })); // only when asked
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
    expect(server.calls.some((c) => c.path === "/auth/logout" && c.headers["X-Justbot-CSRF"] === "1")).toBe(true);
  });

  it("offers a retry when the server cannot be reached", async () => {
    const user = userEvent.setup();
    let up = false;
    const server = fakeServer({ "GET /institutions": () => json(200, { items: [INSTITUTION], next_cursor: null }) });
    const flaky = Object.assign(
      (input: string, init: RequestInit) => (up ? server.fetch(input, init) : Promise.reject(new TypeError("offline"))),
      {},
    );
    render(<App fetch={flaky} storage={null} languages={["tr"]} />);
    expect((await screen.findByRole("alert", {}, { timeout: 8000 })).textContent).toContain("Sunucuya ulaşılamadı");
    up = true;
    await user.click(screen.getByRole("button", { name: "Yeniden dene" }));
    expect(await screen.findByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
  }, 15000);
});

describe("the signed-in panel", () => {
  it("switches institution, shows the same 'not found' for one it is not a member of, and switches language", async () => {
    const user = userEvent.setup();
    const server = signedInServer();
    start(server);
    expect(await screen.findByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    await user.selectOptions(screen.getByLabelText("Kurum"), OTHER.id);
    expect(await screen.findByRole("heading", { name: OTHER.name })).toBeTruthy();
    expect(screen.getByText("İzleyici")).toBeTruthy();
    window.history.pushState(null, "", "/admin/i/inst_" + "Z".repeat(22));
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(await screen.findByRole("heading", { name: "Sayfa bulunamadı." })).toBeTruthy();
    await user.selectOptions(screen.getAllByLabelText("Dil")[0]!, "en");
    expect(await screen.findByRole("heading", { name: "Page not found." })).toBeTruthy();
    expect(document.documentElement.lang).toBe("en");
    await noViolations();
  });

  it("lists sessions, ends one, ends the others, and signs out everywhere (SEC-048)", async () => {
    const user = userEvent.setup();
    const sessions = [
      { id: "ses_" + "A".repeat(22), started_at: "2026-12-15T08:00:00Z", last_used_at: "2026-12-15T09:00:00Z", expires_at: "2026-12-22T08:00:00Z", user_agent: "Firefox on Windows", current: true },
      { id: "ses_" + "B".repeat(22), started_at: "2026-12-14T08:00:00Z", last_used_at: "2026-12-14T09:00:00Z", expires_at: "2026-12-21T08:00:00Z", user_agent: null, current: false },
    ];
    const server = signedInServer({
      "GET /sessions": () => json(200, { items: sessions }),
      [`POST /sessions/${sessions[1]!.id}/revoke`]: () => empty(),
      "POST /sessions/revoke-all": () => empty(),
    });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    await user.click(screen.getByRole("link", { name: "Oturumlarım" }));
    expect(window.location.pathname).toBe("/admin/account/sessions");
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Bu cihaz")).toBeTruthy();
    expect(within(table).getByText("Bilinmeyen cihaz")).toBeTruthy();
    expect(within(table).getAllByRole("button", { name: "Oturumu kapat" })).toHaveLength(1); // not the current one
    await noViolations();
    await user.click(within(table).getByRole("button", { name: "Oturumu kapat" }));
    expect(await screen.findByText("Oturum kapatıldı.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Diğer tüm oturumları kapat" }));
    await waitFor(() => expect(server.calls.find((c) => c.path === "/sessions/revoke-all")?.body).toEqual({ keep_current: true }));
    await user.click(screen.getByRole("button", { name: "Her yerden çıkış yap" }));
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
    expect(server.calls.filter((c) => c.path === "/sessions/revoke-all").at(-1)!.body).toEqual({ keep_current: false });
  });

  it("returns to sign-in when the session ends under it", async () => {
    const user = userEvent.setup();
    let alive = true;
    const server = signedInServer({
      "GET /sessions": () => (alive ? json(200, { items: [] }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
    });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    alive = false;
    await user.click(screen.getByRole("link", { name: "Oturumlarım" }));
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
  });

  it("shows the half-open state found on a later refetch without ending it (review rounds 3, 8)", async () => {
    let pending = false;
    const server = fakeServer({
      "GET /institutions": () => (pending ? problem(403, "forbidden") : json(200, { items: [INSTITUTION], next_cursor: null })),
      "POST /auth/logout": () => empty(),
    });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    pending = true; // e.g. another tab's sign-in left this browser's session half-open
    window.dispatchEvent(new Event("offline"));
    window.dispatchEvent(new Event("online"));
    expect(await screen.findByText(/yarım kalmış bir giriş var/)).toBeTruthy();
    expect(server.calls.some((c) => c.path === "/auth/logout")).toBe(false);
  });

  it("keeps the panel when a later refetch fails, showing the error inside it (review round 5)", async () => {
    let failing = false;
    const server = fakeServer({
      "GET /institutions": () => (failing ? problem(503, "service_degraded", "Hizmet geçici olarak kullanılamıyor.") : json(200, { items: [INSTITUTION], next_cursor: null })),
    });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    failing = true;
    window.dispatchEvent(new Event("offline"));
    window.dispatchEvent(new Event("online"));
    expect((await screen.findByRole("alert", {}, { timeout: 8000 })).textContent).toBe("Hizmet geçici olarak kullanılamıyor.");
    expect(screen.getByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    expect(screen.getByRole("navigation")).toBeTruthy();
  }, 15000);

  it("signs out", async () => {
    const user = userEvent.setup();
    const server = signedInServer();
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    await user.click(screen.getByRole("button", { name: "Çıkış yap" }));
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
    expect(server.calls.some((c) => c.path === "/auth/logout")).toBe(true);
  });

  it("reads every page of institutions, so one past the first hundred is reachable (review round 2)", async () => {
    const many = Array.from({ length: 101 }, (_, i) => ({ ...OTHER, id: "inst_" + String(i).padStart(22, "0"), name: `Kurum ${i}` }));
    const server = fakeServer({
      "GET /institutions": (call) =>
        call.path.includes("cursor=c1")
          ? json(200, { items: many.slice(100), next_cursor: null })
          : json(200, { items: many.slice(0, 100), next_cursor: "c1" }),
    });
    window.history.replaceState(null, "", `/admin/i/${many[100]!.id}`);
    start(server);
    expect(await screen.findByRole("heading", { name: "Kurum 100" })).toBeTruthy();
    expect(screen.getAllByRole("option")).toHaveLength(101 + 2); // institutions + the two languages
  });

  it("stays signed in and says so when signing out fails (review round 8)", async () => {
    const user = userEvent.setup();
    let down = true;
    const server = signedInServer({
      "POST /auth/logout": () => (down ? problem(503, "service_degraded", "Hizmet geçici olarak kullanılamıyor.") : empty()),
    });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    await user.click(screen.getByRole("button", { name: "Çıkış yap" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Hizmet geçici olarak kullanılamıyor.");
    expect(screen.queryByLabelText("E-posta")).toBeNull();
    expect(screen.getByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
    down = false;
    await user.click(screen.getByRole("button", { name: "Çıkış yap" }));
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
  });

  it("counts a sign-out with no session left (401) as done", async () => {
    const user = userEvent.setup();
    const server = signedInServer({ "POST /auth/logout": () => problem(401, "unauthorized") });
    start(server);
    await screen.findByRole("heading", { name: INSTITUTION.name });
    await user.click(screen.getByRole("button", { name: "Çıkış yap" }));
    expect(await screen.findByLabelText("E-posta")).toBeTruthy();
  });

  it("tells a member of no institution what to do", async () => {
    const server = fakeServer({ "GET /institutions": () => json(200, { items: [], next_cursor: null }) });
    start(server, ["en-US"]);
    expect(await screen.findByText(/not a member of any institution/)).toBeTruthy();
  });
});
