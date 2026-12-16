// A cross-tab mutex over localStorage, for browsers without the Web Locks API. The panel needs
// one: the refresh token rotates on every use, and two tabs refreshing at once would replay it
// and end the session (SEC-046). A lease (owner + expiry) is written, then read back after a
// short settle time; whoever's write survived holds it. An expired lease (a closed tab) is taken
// over. This is a best effort, not a proof: two writes inside the settle window can still both
// win, and the in-lock "repeat the call first" step makes that case harmless in practice.
import type { LockManagerLike } from "../api/client";

interface Lease {
  owner: string;
  until: number;
}

export interface StorageLockOptions {
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  leaseMs?: number;
  settleMs?: number;
  pollMs?: number;
}

export function storageLock(storage: Storage | null, options: StorageLockOptions = {}): LockManagerLike | null {
  if (!storage) return null;
  const now = options.now ?? (() => Date.now());
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const leaseMs = options.leaseMs ?? 20_000;
  const settleMs = options.settleMs ?? 50;
  const pollMs = options.pollMs ?? 100;
  const me = Math.random().toString(36).slice(2) + now().toString(36);

  const read = (key: string): Lease | null => {
    try {
      const raw = storage.getItem(key);
      const lease = raw ? (JSON.parse(raw) as Partial<Lease>) : null;
      return lease && typeof lease.owner === "string" && typeof lease.until === "number" ? { owner: lease.owner, until: lease.until } : null;
    } catch {
      return null;
    }
  };

  return {
    async request<T>(name: string, work: () => Promise<T>): Promise<T> {
      const key = `jb-lock:${name}`;
      const deadline = now() + leaseMs;
      let held = false;
      try {
        while (!held && now() < deadline) {
          const lease = read(key);
          if (!lease || lease.until <= now()) {
            storage.setItem(key, JSON.stringify({ owner: me, until: now() + leaseMs }));
            await sleep(settleMs);
            held = read(key)?.owner === me;
          }
          if (!held) await sleep(pollMs);
        }
      } catch {
        held = false; // storage blocked or full: run without the lock rather than not at all
      }
      try {
        return await work();
      } finally {
        if (held && read(key)?.owner === me) {
          try {
            storage.removeItem(key);
          } catch {
            // the lease expires on its own
          }
        }
      }
    },
  };
}
