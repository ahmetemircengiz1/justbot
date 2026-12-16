/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
import { describe, expect, it } from "vitest";
import { storageLock } from "../src/lib/storageLock";

function memoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear: () => map.clear(),
    getItem: (k) => map.get(k) ?? null,
    key: (i) => [...map.keys()][i] ?? null,
    removeItem: (k) => void map.delete(k),
    setItem: (k, v) => void map.set(k, String(v)),
  };
}

const fast = { settleMs: 5, pollMs: 5, leaseMs: 2000 };

describe("the storage lock (browsers without Web Locks; review round 6)", () => {
  it("lets one tab at a time in", async () => {
    const shared = memoryStorage();
    const tabs = [storageLock(shared, fast)!, storageLock(shared, fast)!, storageLock(shared, fast)!];
    let inside = 0;
    let most = 0;
    const work = async () => {
      inside += 1;
      most = Math.max(most, inside);
      await new Promise((r) => setTimeout(r, 30));
      inside -= 1;
      return "done";
    };
    const results = await Promise.all(tabs.map((tab) => tab.request("refresh", work)));
    expect(results).toEqual(["done", "done", "done"]);
    expect(most).toBe(1);
    expect(shared.getItem("jb-lock:refresh")).toBeNull(); // released
  });

  it("keeps only the last writer when two tabs see a free lease at the same moment", async () => {
    const shared = memoryStorage();
    // Both tabs read "free" before either writes: the read-back after the settle time decides.
    let blindReads = 2;
    const racing: Storage = { ...shared, getItem: (k) => (blindReads-- > 0 ? null : shared.getItem(k)), setItem: shared.setItem, removeItem: shared.removeItem };
    const tabs = [storageLock(racing, fast)!, storageLock(racing, fast)!];
    let inside = 0;
    let most = 0;
    const work = async () => {
      inside += 1;
      most = Math.max(most, inside);
      await new Promise((r) => setTimeout(r, 30));
      inside -= 1;
    };
    await Promise.all(tabs.map((tab) => tab.request("refresh", work)));
    expect(most).toBe(1);
  });

  it("treats two requests of one tab as two holders (review round 7)", async () => {
    const shared = memoryStorage();
    let blindReads = 2; // both requests see "free" before either writes
    const racing: Storage = { ...shared, getItem: (k) => (blindReads-- > 0 ? null : shared.getItem(k)), setItem: shared.setItem, removeItem: shared.removeItem };
    const tab = storageLock(racing, fast)!;
    let inside = 0;
    let most = 0;
    const work = async () => {
      inside += 1;
      most = Math.max(most, inside);
      await new Promise((r) => setTimeout(r, 30));
      inside -= 1;
    };
    await Promise.all([tab.request("refresh", work), tab.request("refresh", work)]);
    expect(most).toBe(1);
  });

  it("fails a waiter that never gets the lease instead of running unlocked (review round 7)", async () => {
    const shared = memoryStorage();
    shared.setItem("jb-lock:refresh", JSON.stringify({ owner: "other-tab", until: Date.now() + 60_000 }));
    let ran = false;
    const waiter = storageLock(shared, { settleMs: 1, pollMs: 5, leaseMs: 40 })!;
    await expect(waiter.request("refresh", async () => { ran = true; })).rejects.toMatchObject({ code: "network_error" });
    expect(ran).toBe(false);
  });

  it("holds a lease longer than the client's two bounded calls", () => {
    const shared = memoryStorage();
    let written = "";
    const spy: Storage = { ...shared, getItem: shared.getItem, setItem: (k, v) => { written = v; shared.setItem(k, v); }, removeItem: shared.removeItem };
    const now = 1_000_000;
    void storageLock(spy, { now: () => now, sleep: () => new Promise(() => undefined) })!.request("refresh", async () => undefined);
    expect(JSON.parse(written).until - now).toBeGreaterThan(2 * 15_000);
  });

  it("takes over the lease of a tab that closed while holding it", async () => {
    const shared = memoryStorage();
    shared.setItem("jb-lock:refresh", JSON.stringify({ owner: "gone", until: Date.now() - 1 }));
    expect(await storageLock(shared, fast)!.request("refresh", async () => "mine")).toBe("mine");
  });

  it("releases the lease when the work fails, and still works when storage is blocked", async () => {
    const shared = memoryStorage();
    const tab = storageLock(shared, fast)!;
    await expect(tab.request("refresh", () => Promise.reject(new Error("boom")))).rejects.toThrow("boom");
    expect(shared.getItem("jb-lock:refresh")).toBeNull();
    const blocked = { ...memoryStorage(), getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } } as Storage;
    expect(await storageLock(blocked, fast)!.request("refresh", async () => "ran")).toBe("ran");
    expect(storageLock(null)).toBeNull();
  });
});
