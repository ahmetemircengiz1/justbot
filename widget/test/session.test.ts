import { describe, expect, it, vi } from "vitest";
import type { Api, Session } from "../src/api";
import { ApiError } from "../src/api";
import { canOpenSessions, embeddingOrigin, readLocation } from "../src/main";
import { SessionKeeper, newSubject, subjectFor } from "../src/session";

const random = (bytes: Uint8Array<ArrayBuffer>) => bytes.fill(7);
const T0 = Date.parse("2026-12-15T10:00:00Z");

function session(token: string, minutes: number, serverOffsetMinutes = 0): Session {
  return {
    session_token: token,
    expires_at: new Date(T0 + (serverOffsetMinutes + minutes) * 60_000).toISOString(),
    expires_in: minutes * 60,
    usage: { remaining: 10, resets_at: null },
  };
}

function keeper(api: Partial<Api>, now = () => T0) {
  const timers: Array<{ fn: () => void; ms: number }> = [];
  const check = vi.fn(async () => "proof");
  const k = new SessionKeeper({
    api: api as Api, key: "pk_abcdefgh", embedOrigin: "https://ytu.edu.tr", subject: "s".repeat(22),
    humanCheck: check, now, setTimer: (fn, ms) => timers.push({ fn, ms }), clearTimer: () => undefined, onUsage: () => undefined,
  });
  return { k, check, timers };
}

describe("subject id", () => {
  it("is 22 base64url characters and kept per widget", () => {
    expect(newSubject(random)).toMatch(/^[A-Za-z0-9_-]{22}$/);
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) } as Storage;
    const first = subjectFor("wdg_x", storage, (b) => crypto.getRandomValues(b));
    expect(subjectFor("wdg_x", storage, (b) => crypto.getRandomValues(b))).toBe(first);
    expect(subjectFor("wdg_y", storage, (b) => crypto.getRandomValues(b))).not.toBe(first);
  });

  it("still works when storage is blocked", () => {
    const blocked = { getItem: () => { throw new Error("denied"); } } as unknown as Storage;
    expect(subjectFor("wdg_x", blocked, random)).toMatch(/^[A-Za-z0-9_-]{22}$/);
  });
});

describe("SessionKeeper", () => {
  it("opens once through the human check, then reuses the token", async () => {
    const openSession = vi.fn(async () => session("t1", 15));
    const { k, check } = keeper({ openSession });
    const [a, b] = await Promise.all([k.token(), k.token()]);
    expect([a, b, await k.token()]).toEqual(["t1", "t1", "t1"]);
    expect(check).toHaveBeenCalledTimes(1);
    expect(openSession).toHaveBeenCalledWith({ key: "pk_abcdefgh", embed_origin: "https://ytu.edu.tr", subject_id: "s".repeat(22), human_check_token: "proof" });
  });

  it("refreshes near expiry and opens anew when the chain has ended", async () => {
    let now = T0;
    const refresh = vi.fn(async () => session("t2", 15));
    const { k, check } = keeper({ openSession: async () => session("t1", 15), refresh }, () => now);
    await k.token();
    now = T0 + 14.5 * 60_000;
    expect(await k.token()).toBe("t2");
    expect(check).toHaveBeenCalledTimes(1);
    now += 14.5 * 60_000;
    refresh.mockRejectedValueOnce(new ApiError(401, "unauthorized"));
    expect(await k.token()).toBe("t1");
    expect(check).toHaveBeenCalledTimes(2);
  });

  it("times the refresh from expires_in, whatever the page's clock says", async () => {
    // The server's expires_at reads as long past on this clock; the timer must not fire at once.
    const { k, timers } = keeper({ openSession: async () => session("t1", 15, -60) });
    expect(await k.token()).toBe("t1");
    expect(await k.token()).toBe("t1");
    expect(timers.map((t) => t.ms)).toEqual([14 * 60_000]);
  });

  it("uses the chain's last short token to its end without refreshing in a loop", async () => {
    let now = T0;
    const refresh = vi.fn(async () => session("t2", 0.75));
    const { k, timers } = keeper({ openSession: async () => session("t1", 15), refresh }, () => now);
    await k.token();
    now += 14.5 * 60_000;
    timers.shift()?.fn();
    await vi.waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(timers).toEqual([]); // nothing more scheduled
    now += 10_000;
    expect(await k.token()).toBe("t2");
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("keeps a live session through a passing refresh failure", async () => {
    let now = T0;
    const refresh = vi.fn(async (): Promise<Session> => {
      throw new ApiError(503, "service_degraded");
    });
    const { k, check, timers } = keeper({ openSession: async () => session("t1", 15), refresh }, () => now);
    await k.token();
    now += 14 * 60_000;
    timers.shift()?.fn();
    await vi.waitFor(() => expect(timers.map((t) => t.ms)).toEqual([15_000]));
    expect(await k.token()).toBe("t1"); // still valid: no new human check
    expect(check).toHaveBeenCalledTimes(1);
  });

  for (const outcome of ["resolves", "rejects"] as const) {
    it(`leaves a session opened meanwhile alone when a late refresh ${outcome}`, async () => {
      let now = T0;
      let settle: (s: Session) => void = () => undefined;
      let fail: (e: unknown) => void = () => undefined;
      const refresh = vi.fn(() => new Promise<Session>((resolve, reject) => ((settle = resolve), (fail = reject))));
      const opened = ["t1", "t-new"];
      const { k, timers } = keeper({ openSession: async () => session(opened.shift() as string, 15), refresh }, () => now);
      await k.token();
      now += 14 * 60_000;
      timers.shift()?.fn(); // the scheduled refresh goes out and hangs
      await vi.waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
      k.drop(); // a call got 401 meanwhile
      expect(await k.token()).toBe("t-new");
      if (outcome === "resolves") settle(session("t-old-chain", 15));
      else fail(new ApiError(401, "unauthorized"));
      await new Promise((r) => setTimeout(r, 0));
      expect(await k.token()).toBe("t-new");
    });
  }
});

describe("the human check's key", () => {
  it("is needed before any session can open", () => {
    expect(canOpenSessions({ human_check: { mode: "invisible", site_key: "" } })).toBe(false);
    expect(canOpenSessions({ human_check: { mode: "always", site_key: "  " } })).toBe(false);
    expect(canOpenSessions({ human_check: { mode: "invisible", site_key: "0x4AAA" } })).toBe(true);
  });
});

describe("the page's address", () => {
  it("takes the widget from the path and the key only from the fragment", () => {
    const id = "wdg_" + "A".repeat(22);
    expect(readLocation({ pathname: `/w/${id}`, search: "?bot=b&lang=en", hash: "#k=pk_abcdefgh123" })).toEqual({
      widgetId: id, key: "pk_abcdefgh123", botId: "b", lang: "en",
    });
    expect(readLocation({ pathname: `/w/${id}`, search: "?k=pk_abcdefgh123", hash: "" }).key).toBeNull();
    expect(readLocation({ pathname: "/w/../x", search: "", hash: "#k=pk_x" })).toMatchObject({ widgetId: null, key: null });
  });

  it("is opened directly when it is the top window", () => {
    expect(embeddingOrigin(window)).toBeNull();
  });

  it("reports a framing page by origin, from ancestorOrigins or else the referrer", () => {
    const framed = (ancestors: string[] | undefined, referrer: string) =>
      ({ top: {}, location: { ancestorOrigins: ancestors }, document: { referrer } }) as unknown as Window;
    expect(embeddingOrigin(framed(["https://ytu.edu.tr"], "https://other.example/x"))).toBe("https://ytu.edu.tr");
    // Firefox has no ancestorOrigins: a long referrer is cut to its origin before it is sent.
    expect(embeddingOrigin(framed(undefined, "https://ytu.edu.tr/a?q=" + "x".repeat(5000)))).toBe("https://ytu.edu.tr");
    expect(embeddingOrigin(framed(undefined, ""))).toBeNull();
  });
});
