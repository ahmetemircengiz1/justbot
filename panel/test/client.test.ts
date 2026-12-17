/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
import { describe, expect, it, vi } from "vitest";
import { z } from "zod";
import { Api, ApiError, CSRF_HEADER, dispositionName, Upload } from "../src/api/client";
import { empty, fakeServer, json, problem } from "./fakeServer";

const ok = z.object({ ok: z.boolean() });

function api(routes: Parameters<typeof fakeServer>[0]) {
  const server = fakeServer(routes);
  const onSignedOut = vi.fn();
  const client = new Api({ fetch: server.fetch, lang: "tr", onSignedOut });
  return { server, client, onSignedOut };
}

describe("the API client", () => {
  it("sends the CSRF header on state changes only, and the language always", async () => {
    const { server, client } = api({ "GET /x": () => json(200, { ok: true }), "POST /y": () => empty() });
    await client.get("/x", ok);
    await client.send("/y", { a: 1 });
    expect(server.calls[0]!.headers[CSRF_HEADER]).toBeUndefined();
    expect(server.calls[1]!.headers[CSRF_HEADER]).toBe("1");
    expect(server.calls[1]!.headers["Content-Type"]).toBe("application/json");
    expect(server.calls[1]!.body).toEqual({ a: 1 });
    expect(server.calls.every((c) => c.headers["Accept-Language"] === "tr")).toBe(true);
    client.setLang("en");
    await client.get("/x", ok);
    expect(server.calls[2]!.headers["Accept-Language"]).toBe("en");
    const init = server.fetch.mock.calls[0]![1];
    expect(init).toMatchObject({ credentials: "same-origin", cache: "no-store", redirect: "error" });
    expect(server.fetch.mock.calls[0]![0]).toBe("/admin/api/x");
  });

  it("renews an expired session once and retries, sharing one refresh between parallel calls", async () => {
    let fresh = false;
    const { server, client, onSignedOut } = api({
      "GET /x": () => (fresh ? json(200, { ok: true }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => {
        fresh = true;
        return empty();
      },
    });
    const results = await Promise.all([client.get("/x", ok), client.get("/x", ok), client.get("/x", ok)]);
    expect(results).toEqual([{ ok: true }, { ok: true }, { ok: true }]);
    // The refresh token rotates on use: a second refresh would look like a replay.
    expect(server.calls.filter((c) => c.path === "/auth/refresh")).toHaveLength(1);
    expect(onSignedOut).not.toHaveBeenCalled();
  });

  it("signs out when the refresh is refused, and never refreshes for the session's own calls", async () => {
    const { server, client, onSignedOut } = api({
      "GET /x": () => problem(401, "unauthorized"),
      "POST /auth/refresh": () => problem(401, "unauthorized"),
      "POST /auth/login": () => problem(401, "invalid_credentials", "E-posta veya parola hatalı."),
    });
    await expect(client.get("/x", ok)).rejects.toMatchObject({ status: 401, code: "unauthorized" });
    expect(onSignedOut).toHaveBeenCalledTimes(1);
    const before = server.calls.length;
    await expect(client.post("/auth/login", ok, {})).rejects.toMatchObject({ code: "invalid_credentials", title: "E-posta veya parola hatalı." });
    expect(server.calls.slice(before).map((c) => c.path)).toEqual(["/auth/login"]);
    expect(onSignedOut).toHaveBeenCalledTimes(1);
  });

  it("keeps the session when the refresh cannot be answered: busy, down or offline (review round 2)", async () => {
    for (const [answer, code] of [
      [() => problem(429, "rate_limited", "Çok fazla istek", { "Retry-After": "5" }), "rate_limited"],
      [() => problem(503, "service_degraded"), "service_degraded"],
      [() => Promise.reject(new TypeError("offline")), "network_error"],
    ] as const) {
      const { server, client, onSignedOut } = api({ "GET /x": () => problem(401, "unauthorized"), "POST /auth/refresh": answer });
      await expect(client.get("/x", ok)).rejects.toMatchObject({ code });
      expect(onSignedOut).not.toHaveBeenCalled();
      expect(server.calls.filter((c) => c.path === "/auth/refresh")).toHaveLength(1);
    }
  });

  it("never lets two tabs refresh at once: the second finds the cookies already renewed (review round 2)", async () => {
    // A browser-wide session: the refresh token rotates; using a spent one ends the session.
    let token = 0;
    let dead = false;
    const cookie = { access: false };
    const server = fakeServer({
      "GET /x": () => (cookie.access && !dead ? json(200, { ok: true }) : problem(401, "unauthorized")),
      "POST /auth/refresh": (call) => {
        const used = Number(call.headers["X-Test-Token"] ?? token);
        if (used !== token) {
          dead = true; // replay of a rotated token: the family is revoked
          return problem(401, "unauthorized");
        }
        token += 1;
        cookie.access = true;
        return empty();
      },
    });
    // Both tabs read the refresh cookie when they send; the lock decides who sends first.
    const tabFetch: typeof server.fetch = vi.fn((input: string, init: RequestInit) => {
      const headers = { ...(init.headers as Record<string, string>), "X-Test-Token": String(token) };
      return server.fetch(input, { ...init, headers });
    }) as typeof server.fetch;
    let chain = Promise.resolve();
    const locks = {
      request<T>(_name: string, work: () => Promise<T>): Promise<T> {
        const run = chain.then(work);
        chain = run.then(() => undefined, () => undefined);
        return run;
      },
    };
    const signedOut = vi.fn();
    const tabs = [1, 2].map(() => new Api({ fetch: tabFetch, lang: "tr", onSignedOut: signedOut, locks }));
    const results = await Promise.all(tabs.map((tab) => tab.get("/x", ok)));
    expect(results).toEqual([{ ok: true }, { ok: true }]);
    expect(dead).toBe(false);
    expect(signedOut).not.toHaveBeenCalled();
    expect(server.calls.filter((c) => c.path === "/auth/refresh")).toHaveLength(1);
  });

  it("refuses a session once: waiting calls neither refresh again nor sign out twice (review round 3)", async () => {
    let signedIn = false;
    let chain = Promise.resolve();
    const locks = {
      request<T>(_name: string, work: () => Promise<T>): Promise<T> {
        const run = chain.then(work);
        chain = run.then(() => undefined, () => undefined);
        return run;
      },
    };
    const server = fakeServer({
      "GET /x": () => (signedIn ? json(200, { ok: true }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => (signedIn ? empty() : problem(401, "unauthorized")),
      "POST /auth/login": () => {
        signedIn = true;
        return json(200, { ok: true });
      },
    });
    const onSignedOut = vi.fn();
    const client = new Api({ fetch: server.fetch, lang: "tr", onSignedOut, locks });
    const results = await Promise.allSettled([client.get("/x", ok), client.get("/x", ok), client.get("/x", ok)]);
    expect(results.every((r) => r.status === "rejected")).toBe(true);
    expect(server.calls.filter((c) => c.path === "/auth/refresh")).toHaveLength(1);
    expect(onSignedOut).toHaveBeenCalledTimes(1);
    // Signing in again brings the refresh back.
    await client.post("/auth/login", ok, {});
    signedIn = false;
    await expect(client.get("/x", ok)).rejects.toMatchObject({ status: 401 });
    expect(server.calls.filter((c) => c.path === "/auth/refresh")).toHaveLength(2);
    expect(onSignedOut).toHaveBeenCalledTimes(2);
  });

  it("bounds the calls made while holding the refresh lock, so a stalled one frees it (review round 6)", async () => {
    let stalled = true;
    const server = fakeServer({
      "GET /x": () => problem(401, "unauthorized"),
      "POST /auth/refresh": () => (stalled ? new Promise<Response>(() => undefined) : problem(401, "unauthorized")),
    });
    const hanging: typeof server.fetch = vi.fn((input: string, init: RequestInit) =>
      input.endsWith("/auth/refresh") && stalled
        ? new Promise<Response>((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))
        : server.fetch(input, init),
    ) as typeof server.fetch;
    let chain = Promise.resolve();
    const locks = {
      request<T>(_name: string, work: () => Promise<T>): Promise<T> {
        const run = chain.then(work);
        chain = run.then(() => undefined, () => undefined);
        return run;
      },
    };
    const onSignedOut = vi.fn();
    const client = new Api({ fetch: hanging, lang: "tr", onSignedOut, locks, lockedTimeoutMs: 30 });
    await expect(client.get("/x", ok)).rejects.toMatchObject({ code: "network_error" });
    expect(onSignedOut).not.toHaveBeenCalled();
    stalled = false;
    await expect(client.get("/x", ok)).rejects.toMatchObject({ status: 401 }); // the lock was free again
    expect(onSignedOut).toHaveBeenCalledTimes(1);
  });

  it("bounds the repeated call inside the lock too", async () => {
    let calls = 0;
    const hanging = vi.fn((input: string, init: RequestInit) => {
      calls += 1;
      if (calls === 2) {
        return new Promise<Response>((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
      }
      return Promise.resolve(input.endsWith("/auth/refresh") ? empty() : problem(401, "unauthorized"));
    });
    const client = new Api({ fetch: hanging, lang: "tr", onSignedOut: () => undefined, lockedTimeoutMs: 30 });
    await expect(client.get("/x", ok)).rejects.toMatchObject({ code: "network_error" });
  });

  it("refuses answers of an unexpected shape, and names network failures", async () => {
    const { client } = api({
      "GET /bad": () => json(200, { ok: "yes" }),
      "GET /text": () => new Response("<html>", { status: 200 }),
    });
    await expect(client.get("/bad", ok)).rejects.toMatchObject({ code: "bad_response" });
    await expect(client.get("/text", ok)).rejects.toMatchObject({ code: "bad_response" });
    const offline = new Api({ fetch: () => Promise.reject(new TypeError("Failed to fetch")), lang: "tr", onSignedOut: () => undefined });
    await expect(offline.get("/x", ok)).rejects.toMatchObject({ status: 0, code: "network_error" });
  });

  it("keeps Retry-After and copes with a body that is not a problem", async () => {
    const { client } = api({
      "GET /limited": () => problem(429, "rate_limited", "Çok fazla istek", { "Retry-After": "30" }),
      "GET /plain": () => new Response("oops", { status: 502 }),
    });
    const limited = await client.get("/limited", ok).catch((e: unknown) => e);
    expect(limited).toBeInstanceOf(ApiError);
    expect(limited).toMatchObject({ status: 429, retryAfter: 30 });
    await expect(client.get("/plain", ok)).rejects.toMatchObject({ status: 502, code: "http_502", title: null });
  });

  it("lets an aborted call stay an abort", async () => {
    const controller = new AbortController();
    const aborting = new Api({
      fetch: () => {
        controller.abort();
        return Promise.reject(new DOMException("aborted", "AbortError"));
      },
      lang: "tr",
      onSignedOut: () => undefined,
    });
    await expect(aborting.get("/x", ok, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
  });
  it("sends an upload once more only after the session is renewed, without a time bound (#108 review round 1)", async () => {
    let fresh = false;
    const { server, client, onSignedOut } = api({
      "GET /institutions": () => json(200, { items: [], next_cursor: null }), // the probe passes; the cookie ends just after
      "POST /up": () => (fresh ? json(201, { ok: true }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => {
        fresh = true;
        return empty();
      },
    });
    const file = new Blob([new Uint8Array(64)]);
    expect(await client.post("/up", ok, new Upload(file, "ğ ş.pdf"))).toEqual({ ok: true });
    expect(server.calls.map((c) => c.path)).toEqual(["/institutions?limit=1", "/up", "/auth/refresh", "/up"]);
    const resend = server.fetch.mock.calls[3]![1];
    expect(resend.signal).toBeUndefined(); // the 15 s lock bound would cut a large file short
    expect(resend.body).toBe(file);
    expect(onSignedOut).not.toHaveBeenCalled();
  });

  it("fetches a file as a blob, renewing the session on the way (#108 review round 1)", async () => {
    let fresh = false;
    const { server, client } = api({
      "GET /f": () =>
        fresh
          ? new Response("%PDF", { status: 200, headers: { "Content-Disposition": "attachment; filename=\"notlar.txt.md\"; filename*=UTF-8''not%C4%9Flar.txt.md" } })
          : problem(401, "unauthorized"),
      "POST /auth/refresh": () => {
        fresh = true;
        return empty();
      },
    });
    const download = await client.blob("/f");
    expect(await download.blob.text()).toBe("%PDF");
    expect(download.filename).toBe("notğlar.txt.md");
    expect(server.calls.map((c) => c.path)).toEqual(["/f", "/f", "/auth/refresh", "/f"]);
    const refused = api({ "GET /f": () => problem(404, "not_found") });
    await expect(refused.client.blob("/f")).rejects.toMatchObject({ status: 404, code: "not_found" });
  });
  it("renews an ended session with a small probe before an upload sends its bytes (#108 review round 4)", async () => {
    let fresh = false;
    const { server, client } = api({
      "GET /institutions": () => (fresh ? json(200, { items: [], next_cursor: null }) : problem(401, "unauthorized")),
      "POST /auth/refresh": () => {
        fresh = true;
        return empty();
      },
      "POST /up": () => (fresh ? json(201, { ok: true }) : problem(401, "unauthorized")),
    });
    expect(await client.post("/up", ok, new Upload(new Blob(["x"]), "a.pdf"))).toEqual({ ok: true });
    expect(server.calls.filter((c) => c.path === "/up")).toHaveLength(1); // the file went once, after the renewal
    expect(server.calls.findIndex((c) => c.path === "/auth/refresh")).toBeLessThan(server.calls.findIndex((c) => c.path === "/up"));
  });

  it("reads the server's download name: the UTF-8 one first, then the plain one", () => {
    expect(dispositionName("attachment; filename=\"a.pdf\"; filename*=UTF-8''%C3%B6%C4%9F.pdf")).toBe("öğ.pdf");
    expect(dispositionName('attachment; filename="yonetmelik.pdf"')).toBe("yonetmelik.pdf");
    expect(dispositionName("attachment; filename=\"b.pdf\"; filename*=UTF-8''%E0%A4%A")).toBe("b.pdf");
    expect(dispositionName("attachment")).toBeNull();
    expect(dispositionName(null)).toBeNull();
  });
});
