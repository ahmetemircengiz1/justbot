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
  ) {
    super(code);
    this.name = "ApiError";
  }
}

const problemSchema = z.object({ code: z.string().max(64), title: z.string().max(300).optional() });

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

export interface ApiOptions {
  fetch: FetchLike;
  /** Accept-Language for the server's own messages. */
  lang: string;
  /** Called once a session is gone for good (refresh refused). */
  onSignedOut: () => void;
}

// Calls that must never trigger a refresh: they are the session's own lifecycle.
const NO_REFRESH = new Set(["/auth/login", "/auth/refresh", "/auth/logout"]);

export class Api {
  private refreshing: Promise<boolean> | null = null;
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

  /** For 204 answers. */
  send(path: string, body?: unknown, signal?: AbortSignal): Promise<void> {
    return this.call("POST", path, null, body, signal) as Promise<void>;
  }

  private async call<T>(
    method: "GET" | "POST",
    path: string,
    schema: z.ZodType<T> | null,
    body: unknown,
    signal: AbortSignal | undefined,
  ): Promise<T | undefined> {
    let response = await this.raw(method, path, body, signal);
    if (response.status === 401 && !NO_REFRESH.has(path)) {
      if (await this.refresh()) {
        response = await this.raw(method, path, body, signal);
      }
      if (response.status === 401) {
        this.options.onSignedOut();
      }
    }
    if (!response.ok) throw await toError(response);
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

  private async raw(method: string, path: string, body: unknown, signal: AbortSignal | undefined): Promise<Response> {
    const headers: Record<string, string> = { Accept: "application/json", "Accept-Language": this.lang };
    if (method !== "GET") headers[CSRF_HEADER] = "1";
    const init: RequestInit = { method, headers, credentials: "same-origin", cache: "no-store", redirect: "error" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (signal) init.signal = signal;
    try {
      return await this.options.fetch(API_BASE + path, init);
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ApiError(0, "network_error");
    }
  }

  /** One refresh at a time: parallel 401s share it (the refresh token rotates on every use, so
   * two refreshes would make the second look like a replay and end the session). */
  private refresh(): Promise<boolean> {
    this.refreshing ??= this.raw("POST", "/auth/refresh", undefined, undefined)
      .then((r) => r.status === 204)
      .catch(() => false)
      .finally(() => {
        this.refreshing = null;
      });
    return this.refreshing;
  }
}

async function toError(response: Response): Promise<ApiError> {
  const retry = Number.parseInt(response.headers.get("Retry-After") ?? "", 10);
  const retryAfter = Number.isFinite(retry) && retry >= 0 ? retry : null;
  try {
    const parsed = problemSchema.safeParse(await response.json());
    if (parsed.success) return new ApiError(response.status, parsed.data.code, parsed.data.title ?? null, retryAfter);
  } catch {
    // not JSON: fall through to the generic error
  }
  return new ApiError(response.status, "http_" + response.status, null, retryAfter);
}
