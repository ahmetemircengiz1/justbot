// The panel's one door to /admin/api (same origin). Every state-changing call carries the CSRF
// header the backend demands beside SameSite=Strict cookies (SEC-047); the browser adds Origin.
// An expired access cookie is renewed once through /auth/refresh (rotating refresh token,
// SEC-046); when that fails the panel is signed out. Responses are checked against a zod schema:
// the panel never trusts a shape it did not expect.
import { z } from "zod";

export const API_BASE = "/admin/api";
export const CSRF_HEADER = "X-Justbot-CSRF";

/** A refused or failed call. `code` is the problem's machine code (or a client-side one:
 * `network_error`, `bad_response`); `title` is the server's localized sentence, when it sent one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly title: string | null = null,
    readonly retryAfter: number | null = null,
    /** On a 422: the body fields that failed (`settings.top_k`), for a form to mark. */
    readonly fields: readonly string[] = [],
  ) {
    super(code);
    this.name = "ApiError";
  }
}

/** A file sent as the raw request body (the upload endpoints stream it); the name travels
 * percent-encoded in `X-Filename`, as the backend's contract asks. */
export class Upload {
  constructor(
    readonly file: Blob,
    readonly filename: string,
  ) {}
}

type Method = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

const problemSchema = z.object({
  code: z.string().max(64),
  title: z.string().max(300).optional(),
  fields: z.array(z.string().max(200)).max(20).optional(),
});

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

/** The part of the Web Locks API the client uses: one refresh at a time across the panel's tabs. */
export interface LockManagerLike {
  request<T>(name: string, callback: () => Promise<T>): Promise<T>;
}

export interface ApiOptions {
  fetch: FetchLike;
  /** Accept-Language for the server's own messages. */
  lang: string;
  /** Called once a session is gone for good (refresh refused). */
  onSignedOut: () => void;
  /** `navigator.locks` where the browser has it, else `storageLock` (lib/storageLock.ts). */
  locks?: LockManagerLike | null;
  /** Bound on each call made while holding the refresh lock. */
  lockedTimeoutMs?: number;
  /** A cheap signed-in GET sent before an upload, so an ended access cookie is renewed before
   * megabytes go (the server may refuse them early and drop the connection mid-send). */
  probePath?: string;
}

const PROBE_PATH = "/institutions?limit=1";

/** A file the server sent: its bytes and the name it chose (Content-Disposition), if any. */
export interface Download {
  blob: Blob;
  filename: string | null;
}

/** The name in a Content-Disposition header: the UTF-8 `filename*` first, else `filename`. */
export function dispositionName(header: string | null): string | null {
  if (!header) return null;
  const extended = /filename\*\s*=\s*UTF-8''([^;\s]+)/i.exec(header);
  if (extended?.[1]) {
    try {
      return decodeURIComponent(extended[1]);
    } catch {
      // a malformed escape: fall back to the plain name
    }
  }
  const plain = /filename\s*=\s*"([^"]*)"/i.exec(header);
  return plain?.[1] || null;
}

const LOCKED_TIMEOUT_MS = 15_000;

// Calls that must never trigger a refresh: they are the session's own lifecycle.
const NO_REFRESH = new Set(["/auth/login", "/auth/refresh", "/auth/logout"]);

export class Api {
  private refreshing: Promise<void> | null = null;
  // Set once a refresh was refused: calls still waiting then fail at once, without another
  // refresh or another sign-out. A successful sign-in clears it.
  private ended = false;
  private lang: string;

  constructor(private readonly options: ApiOptions) {
    this.lang = options.lang;
  }

  /** The language the server's messages come in; the panel sets it when the visitor switches. */
  setLang(lang: string): void {
    this.lang = lang;
  }

  async get<T>(path: string, schema: z.ZodType<T>, signal?: AbortSignal): Promise<T> {
    return (await this.call("GET", path, schema, undefined, signal)) as T;
  }

  async post<T>(path: string, schema: z.ZodType<T>, body?: unknown, signal?: AbortSignal): Promise<T> {
    return (await this.call("POST", path, schema, body, signal)) as T;
  }

  async patch<T>(path: string, schema: z.ZodType<T>, body: unknown, signal?: AbortSignal): Promise<T> {
    return (await this.call("PATCH", path, schema, body, signal)) as T;
  }

  /** For 204 answers. */
  send(path: string, body?: unknown, signal?: AbortSignal): Promise<void> {
    return this.call("POST", path, null, body, signal) as Promise<void>;
  }

  /** PUT with a 204 answer (a switch). */
  put(path: string, body: unknown, signal?: AbortSignal): Promise<void> {
    return this.call("PUT", path, null, body, signal) as Promise<void>;
  }

  /** DELETE with a 204 answer. */
  remove(path: string, signal?: AbortSignal): Promise<void> {
    return this.call("DELETE", path, null, undefined, signal) as Promise<void>;
  }

  /** A file the server sends (an original document), fetched with the session's renewal like any
   * call: a plain link would save a 401 problem in place of the file once the access cookie ends. */
  async blob(path: string, signal?: AbortSignal): Promise<Download> {
    const response = await this.answered("GET", path, undefined, signal);
    try {
      return { blob: await response.blob(), filename: dispositionName(response.headers.get("Content-Disposition")) };
    } catch {
      throw new ApiError(0, "network_error");
    }
  }

  /** A file made on request (an export): POST, so it carries the CSRF header and is never set off
   * by a prefetch or a plain link. */
  async postBlob(path: string, body: unknown, signal?: AbortSignal): Promise<Download> {
    const response = await this.answered("POST", path, body, signal);
    try {
      return { blob: await response.blob(), filename: dispositionName(response.headers.get("Content-Disposition")) };
    } catch {
      throw new ApiError(0, "network_error");
    }
  }

  private async call<T>(
    method: Method,
    path: string,
    schema: z.ZodType<T> | null,
    body: unknown,
    signal: AbortSignal | undefined,
  ): Promise<T | undefined> {
    const response = await this.answered(method, path, body, signal);
    if (schema === null) return undefined;
    let data: unknown;
    try {
      data = await response.json();
    } catch {
      throw new ApiError(response.status, "bad_response");
    }
    const parsed = schema.safeParse(data);
    if (!parsed.success) throw new ApiError(response.status, "bad_response");
    return parsed.data;
  }

  /** A call that succeeded, renewing the session once on a 401; anything else throws. */
  private async answered(method: Method, path: string, body: unknown, signal: AbortSignal | undefined): Promise<Response> {
    if (body instanceof Upload) await this.answered("GET", this.options.probePath ?? PROBE_PATH, undefined, signal);
    let response = await this.raw(method, path, body, signal);
    if (path === "/auth/login" && response.ok) this.ended = false;
    if (response.status === 401 && !NO_REFRESH.has(path)) {
      // A file is not resent inside the lock: under its time bound a large one would fail, and
      // a probe is not worth sending megabytes. The session is renewed, then the file goes once.
      const replay = body instanceof Upload ? null : (timeoutMs?: number) => this.raw(method, path, body, signal, timeoutMs);
      response = await this.renewAndRetry(replay, () => this.raw(method, path, body, signal));
    }
    if (!response.ok) throw await toError(response);
    return response;
  }

  /** One HTTP call. `timeoutMs` bounds it (calls made while holding the refresh lock: a stalled
   * one must not hold every tab's renewal); a timeout is a network error, a caller's abort stays
   * an abort. */
  private async raw(method: string, path: string, body: unknown, signal: AbortSignal | undefined, timeoutMs?: number): Promise<Response> {
    const headers: Record<string, string> = { Accept: "application/json", "Accept-Language": this.lang };
    if (method !== "GET") headers[CSRF_HEADER] = "1";
    const init: RequestInit = { method, headers, credentials: "same-origin", cache: "no-store", redirect: "error" };
    if (body instanceof Upload) {
      headers["Content-Type"] = "application/octet-stream";
      headers["X-Filename"] = encodeURIComponent(body.filename);
      init.body = body.file;
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stop: (() => void) | undefined;
    if (timeoutMs === undefined) {
      if (signal) init.signal = signal;
    } else {
      const bounded = new AbortController();
      timer = setTimeout(() => bounded.abort(), timeoutMs);
      stop = () => bounded.abort();
      if (signal?.aborted) bounded.abort();
      signal?.addEventListener("abort", stop, { once: true });
      init.signal = bounded.signal;
    }
    try {
      return await this.options.fetch(API_BASE + path, init);
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ApiError(0, "network_error");
    } finally {
      if (timer !== undefined) clearTimeout(timer);
      if (stop) signal?.removeEventListener("abort", stop);
    }
  }

  /** After a 401: renew the session and repeat the call. The refresh token rotates on every use
   * and a second use of the old one ends the whole session (SEC-046), so refreshes never overlap:
   * not within the tab (parallel 401s share one) and not across tabs (a Web Lock). Inside the
   * lock the call is first repeated as it is, since another tab may have renewed the cookies
   * meanwhile (`replay`; an upload has none and refreshes at once). Only a refused refresh (401)
   * signs out; a busy or unreachable server is an error the visitor can retry, with the session
   * left alone. */
  private async renewAndRetry(replay: ((timeoutMs: number) => Promise<Response>) | null, again: () => Promise<Response>): Promise<Response> {
    const bound = this.options.lockedTimeoutMs ?? LOCKED_TIMEOUT_MS;
    const renewed = await this.exclusive(async () => {
      if (this.ended && !replay) throw new ApiError(401, "unauthorized"); // signed out: no file goes
      if (replay) {
        const retried = await replay(bound);
        if (retried.status !== 401 || this.ended) return retried;
      }
      this.refreshing ??= this.refresh(bound).finally(() => {
        this.refreshing = null;
      });
      await this.refreshing;
      return null;
    });
    if (renewed) return renewed;
    const response = await again();
    if (response.status === 401) this.end();
    return response;
  }

  private end(): void {
    if (this.ended) return;
    this.ended = true;
    this.options.onSignedOut();
  }

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const locks = this.options.locks;
    return locks ? locks.request("justbot-panel-refresh", work) : work();
  }

  /** Resolves when the session was renewed; signs out when the refresh is refused; throws (as an
   * ApiError) when the server could not answer it. */
  private async refresh(timeoutMs: number): Promise<void> {
    const response = await this.raw("POST", "/auth/refresh", undefined, undefined, timeoutMs);
    if (response.status === 204) return;
    if (response.status === 401) {
      this.end();
      throw new ApiError(401, "unauthorized");
    }
    throw await toError(response);
  }
}

async function toError(response: Response): Promise<ApiError> {
  const retry = Number.parseInt(response.headers.get("Retry-After") ?? "", 10);
  const retryAfter = Number.isFinite(retry) && retry >= 0 ? retry : null;
  try {
    const parsed = problemSchema.safeParse(await response.json());
    if (parsed.success) {
      return new ApiError(response.status, parsed.data.code, parsed.data.title ?? null, retryAfter, parsed.data.fields ?? []);
    }
  } catch {
    // not JSON: fall through to the generic error
  }
  return new ApiError(response.status, "http_" + response.status, null, retryAfter);
}
