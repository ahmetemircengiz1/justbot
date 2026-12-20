// The chat API as the hosted page calls it (Spec 05 section 3). Only JSON goes in and out; text
// from the server is shown with textContent, or as an answer through lib/safeHtml.ts.

import { SseParser } from "./sse";

export interface BotCard {
  id: string;
  name: string;
  description: string;
  sample_questions: string[];
  languages: string[];
}

export interface WidgetConfig {
  id: string;
  name: string;
  theme: { primary_color: string; on_primary: string; position: "right" | "left"; default_language: "tr" | "en" };
  privacy_url: string;
  auto_routing: boolean;
  direct_access: boolean;
  languages: string[];
  bots: BotCard[];
  human_check: { mode: "invisible" | "always"; site_key: string };
}

export interface Usage {
  remaining: number;
  resets_at: string | null;
}

export interface Session {
  session_token: string;
  expires_at: string;
  expires_in: number; // seconds from issue; refresh is timed with it
  usage: Usage;
}

export interface Citation {
  id: string;
  citation_id: string;
  n: number;
  title: string | null;
  article_no: string | null;
  page: number | null;
  date: string | null;
  url: string | null;
  snippet: string | null;
}

export interface Suggestion {
  title: string;
  document_id: string | null;
  url: string | null;
  excerpt: string | null;
}

export interface Refusal {
  message: string;
  contact_heading: string | null;
  contact_info: string | null;
  suggestions_heading: string | null;
  suggestions: Suggestion[];
}

export interface Source {
  id: string;
  title: string | null;
  article_no: string | null;
  page: number | null;
  date: string | null;
  url: string | null;
  snippet: string | null;
}

/** A bot as the stream names it. */
export interface BotRef {
  id: string;
  name: string;
}

export type StreamEvent =
  | { name: "meta"; data: { conversation_id: string | null; message_id: string; bot: BotRef | null } }
  | { name: "routed"; data: { bot: BotRef; confidence: number; alternatives: BotRef[] } }
  | { name: "choose_bot"; data: { candidates: BotRef[] } }
  | { name: "suggest_switch"; data: { bot: BotRef; question: string | null } }
  | { name: "notice"; data: { code: string } }
  | { name: "delta"; data: { text: string } }
  | { name: "replace"; data: { text: string; reason: string; refusal: Refusal | null } }
  | { name: "citations"; data: Citation[] }
  | { name: "done"; data: { usage: Usage | null; refusal: boolean; cached: boolean } }
  | { name: "error"; data: { code: string; status: number; resets_at?: string } };

const STREAM_EVENTS = new Set(["meta", "routed", "choose_bot", "suggest_switch", "notice", "delta", "replace", "citations", "done", "error"]);

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly retryAfter: number | null = null,
    readonly resetsAt: string | null = null,
  ) {
    super(code);
  }
}

export class Api {
  constructor(
    private readonly origin: string,
    private readonly fetcher: typeof fetch = (input, init) => fetch(input, init),
  ) {}

  private async json<T>(path: string, init: RequestInit): Promise<T> {
    const response = await this.fetcher(this.origin + path, { ...init, credentials: "omit", mode: "cors" });
    if (!response.ok) throw await problem(response);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  config(widgetId: string, signal?: AbortSignal): Promise<WidgetConfig> {
    return this.json(`/v1/widget/${encodeURIComponent(widgetId)}/config`, signal ? { signal } : {});
  }

  openSession(body: { key: string; embed_origin: string | null; subject_id: string; human_check_token: string }): Promise<Session> {
    return this.json("/v1/widget/sessions", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body) });
  }

  refresh(token: string): Promise<Session> {
    return this.json("/v1/widget/sessions/refresh", { method: "POST", headers: bearer(token) });
  }

  feedback(token: string, body: { message_id: string; rating: "up" | "down"; reason_code?: string; comment?: string }): Promise<void> {
    return this.json("/v1/chat/feedback", { method: "POST", headers: { ...JSON_HEADERS, ...bearer(token) }, body: JSON.stringify(body) });
  }

  deleteConversation(token: string, conversationId: string): Promise<void> {
    return this.json(`/v1/chat/conversations/${encodeURIComponent(conversationId)}`, { method: "DELETE", headers: bearer(token) });
  }

  source(token: string, citationId: string): Promise<Source> {
    return this.json(`/v1/chat/sources/${encodeURIComponent(citationId)}`, { headers: bearer(token) });
  }

  /** One question; `onEvent` gets each event in order. Rejects with ApiError before the stream. */
  async ask(
    token: string,
    body: { message: string; bot_id?: string; conversation_id?: string; language?: "tr" | "en" },
    onEvent: (event: StreamEvent) => void,
    signal: AbortSignal,
  ): Promise<void> {
    const response = await this.fetcher(this.origin + "/v1/chat/messages", {
      method: "POST",
      headers: { ...JSON_HEADERS, ...bearer(token), Accept: "text/event-stream" },
      body: JSON.stringify(body),
      credentials: "omit",
      mode: "cors",
      signal,
    });
    if (!response.ok || response.body === null) throw await problem(response);
    const parser = new SseParser();
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let finished = false;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      for (const raw of parser.feed(value)) {
        const event = parseEvent(raw.event, raw.data);
        if (!event) continue;
        if (event.name === "done" || event.name === "error") finished = true;
        onEvent(event);
      }
    }
    // A stream cut on the way (proxy, network) is not an answer, however much of it arrived.
    if (!finished) throw new ApiError(0, "stream_incomplete");
  }
}

/** An event the page knows, with JSON data; anything else is dropped. */
export function parseEvent(name: string, data: string): StreamEvent | null {
  if (!STREAM_EVENTS.has(name)) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch {
    return null;
  }
  if (parsed === null || typeof parsed !== "object") return null;
  return { name, data: parsed } as StreamEvent;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

function bearer(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` };
}

async function problem(response: Response): Promise<ApiError> {
  let code = "internal";
  let resetsAt: string | null = null;
  try {
    const body = (await response.json()) as { code?: unknown; resets_at?: unknown };
    if (typeof body.code === "string") code = body.code;
    if (typeof body.resets_at === "string") resetsAt = body.resets_at;
  } catch {
    // not JSON: the status says enough
  }
  const retry = Number(response.headers.get("Retry-After"));
  return new ApiError(response.status, code, Number.isFinite(retry) && retry > 0 ? retry : null, resetsAt);
}
