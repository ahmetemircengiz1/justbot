// The widget session (decision record 2026-12-14-widget-oturumu): a random subject id kept in
// the page's own (partitioned) storage, a Turnstile token for each opening, and a silent
// refresh before the 15-minute token runs out.

import type { Api, Session, Usage } from "./api";
import { ApiError } from "./api";

const SUBJECT_BYTES = 16; // 22 base64url characters
const REFRESH_EARLY_MS = 60_000;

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

export class SessionKeeper {
  private session: Session | null = null;
  private timer: unknown = null;
  private opening: Promise<string> | null = null;

  constructor(private readonly deps: SessionDeps) {}

  /** A valid token, opened (through the human check) or refreshed as needed. */
  async token(): Promise<string> {
    if (this.session && Date.parse(this.session.expires_at) - this.deps.now() > REFRESH_EARLY_MS) {
      return this.session.session_token;
    }
    if (this.session) {
      try {
        return this.accept(await this.deps.api.refresh(this.session.session_token));
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 401) throw error;
        this.session = null; // the chain ended (12 hours, a rotated key): open anew
      }
    }
    this.opening ??= this.open().finally(() => {
      this.opening = null;
    });
    return this.opening;
  }

  /** The session ended on the server (401 on a call): the next `token()` opens a new one. */
  drop(): void {
    this.session = null;
    if (this.timer !== null) this.deps.clearTimer(this.timer);
    this.timer = null;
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
    this.session = session;
    this.deps.onUsage(session.usage);
    if (this.timer !== null) this.deps.clearTimer(this.timer);
    const wait = Math.max(0, Date.parse(session.expires_at) - this.deps.now() - REFRESH_EARLY_MS);
    // Refreshed ahead of time, so a question never waits for it.
    this.timer = this.deps.setTimer(() => {
      this.timer = null;
      this.token().catch(() => this.drop());
    }, wait);
    return session.session_token;
  }
}
