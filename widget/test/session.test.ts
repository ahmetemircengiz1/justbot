import { describe, expect, it, vi } from "vitest";
import type { Api, Session } from "../src/api";
import { ApiError } from "../src/api";
import { embeddingOrigin, readLocation } from "../src/main";
import { SessionKeeper, newSubject, subjectFor } from "../src/session";

const random = (bytes: Uint8Array<ArrayBuffer>) => bytes.fill(7);
const T0 = Date.parse("2026-12-15T10:00:00Z");

function session(token: string, minutes: number): Session {
  return { session_token: token, expires_at: new Date(T0 + minutes * 60_000).toISOString(), usage: { remaining: 10, resets_at: null } };
}

function keeper(api: Partial<Api>, now = () => T0) {
  const timers: Array<() => void> = [];
  const check = vi.fn(async () => "proof");
  const k = new SessionKeeper({
    api: api as Api, key: "pk_abcdefgh", embedOrigin: "https://ytu.edu.tr", subject: "s".repeat(22),
    humanCheck: check, now, setTimer: (fn) => timers.push(fn), clearTimer: () => undefined, onUsage: () => undefined,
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
    const refresh = vi.fn(async () => session("t2", 30));
    const { k, check } = keeper({ openSession: async () => session("t1", 15), refresh }, () => now);
    await k.token();
    now = T0 + 14.5 * 60_000;
    expect(await k.token()).toBe("t2");
    expect(check).toHaveBeenCalledTimes(1);
    now = T0 + 29.5 * 60_000;
    refresh.mockRejectedValueOnce(new ApiError(401, "unauthorized"));
    expect(await k.token()).toBe("t1");
    expect(check).toHaveBeenCalledTimes(2);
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
});
