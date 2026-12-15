// The widget session (decision record 2026-12-14-widget-oturumu): a random subject id kept in
// the page's own (partitioned) storage, a Turnstile token for each opening, and a silent
// refresh before the 15-minute token runs out.
//
// Times are kept on this page's clock from the moment a session arrives (`expires_in`), never by
// comparing the server's `expires_at` with a clock that may be off.

import type { Api, Session, Usage } from "./api";
import { ApiError } from "./api";

const SUBJECT_BYTES = 16; // 22 base64url characters
const REFRESH_EARLY_MS = 60_000;
const USABLE_MARGIN_MS = 5_000; // a token this close to its end is not sent
const RETRY_MS = 15_000;

export function newSubject(random: (bytes: Uint8Array<ArrayBuffer>) => Uint8Array): string {
  const bytes = random(new Uint8Array(SUBJECT_BYTES));
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** The subject id of this widget, kept across visits when storage allows it. */
export function subjectFor(widgetId: string, storage: Storage | null, random: (bytes: Uint8Array<ArrayBuffer>) => Uint8Array): string {
  const key = `justbot.subject.${widgetId}`;
  try {
    const kept = storage?.getItem(key);
    if (kept && /^[A-Za-z0-9_-]{22,64}$/.test(kept)) return kept;
    const made = newSubject(random);
    storage?.setItem(key, made);
    return made;
  } catch {
    return newSubject(random); // storage blocked: one subject for this page's life
  }
}

export interface SessionDeps {
  api: Api;
  key: string;
  embedOrigin: string | null;
  subject: string;
  humanCheck: () => Promise<string>;
  now: () => number;
  setTimer: (fn: () => void, ms: number) => unknown;
  clearTimer: (handle: unknown) => void;
  onUsage: (usage: Usage) => void;
}

interface Held {
  token: string;
  endsAt: number; // on this page's clock
  final: boolean; // the chain's last token: a refresh would not extend it
}

export class SessionKeeper {
  private held: Held | null = null;
  private timer: unknown = null;
  private opening: Promise<string> | null = null;
  private refreshing: Promise<string> | null = null;

  constructor(private readonly deps: SessionDeps) {}

  /** A valid token, opened (through the human check) or refreshed as needed. */
  async token(): Promise<string> {
    const held = this.held;
    const left = held ? held.endsAt - this.deps.now() : 0;
    if (held && left > USABLE_MARGIN_MS && (held.final || left > REFRESH_EARLY_MS)) return held.token;
    if (held && left > USABLE_MARGIN_MS) {
      try {
        return await this.refresh();
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) this.drop();
        else if (this.held && this.held.endsAt - this.deps.now() > USABLE_MARGIN_MS) return this.held.token;
      }
    } else if (held) {
      this.drop(); // ran out: the next one is opened anew
    }
    this.opening ??= this.open().finally(() => {
      this.opening = null;
    });
    return this.opening;
  }

  /** The session ended on the server (401 on a call): the next `token()` opens a new one. */
  drop(): void {
    this.held = null;
    this.stopTimer();
  }

  private refresh(): Promise<string> {
    const current = this.held as Held;
    // The outcome concerns `current` only: a session opened meanwhile (after a drop) is neither
    // replaced by a late refresh nor dropped by its failure.
    this.refreshing ??= this.deps.api
      .refresh(current.token)
      .then(
        (session) => (this.held === current ? this.accept(session) : this.token()),
        (error: unknown) => {
          if (this.held !== current) return this.token();
          throw error;
        },
      )
      .finally(() => {
        this.refreshing = null;
      });
    return this.refreshing;
  }

  private async open(): Promise<string> {
    const proof = await this.deps.humanCheck();
    return this.accept(
      await this.deps.api.openSession({
        key: this.deps.key,
        embed_origin: this.deps.embedOrigin,
        subject_id: this.deps.subject,
        human_check_token: proof,
      }),
    );
  }

  private accept(session: Session): string {
    const lifetime = Math.max(0, session.expires_in * 1000);
    // Near the 12-hour cap a refresh no longer extends the token: it is used to its end,
    // never refreshed in a loop.
    const final = lifetime <= 2 * REFRESH_EARLY_MS;
    this.held = { token: session.session_token, endsAt: this.deps.now() + lifetime, final };
    this.deps.onUsage(session.usage);
    this.stopTimer();
    if (!final) this.schedule(lifetime - REFRESH_EARLY_MS);
    return session.session_token;
  }

  /** Refreshed ahead of time, so a question never waits for it; a passing failure is retried
   * while the token still lives, and only a 401 ends it. */
  private schedule(wait: number): void {
    this.timer = this.deps.setTimer(() => {
      this.timer = null;
      if (!this.held) return;
      this.refresh().catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 401) {
          this.drop();
        } else if (this.held && this.held.endsAt - this.deps.now() > RETRY_MS + USABLE_MARGIN_MS) {
          this.schedule(RETRY_MS);
        }
      });
    }, Math.max(USABLE_MARGIN_MS, wait));
  }

  private stopTimer(): void {
    if (this.timer !== null) this.deps.clearTimer(this.timer);
    this.timer = null;
  }
}
