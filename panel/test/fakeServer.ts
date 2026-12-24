// A scripted /admin/api for tests: routes answer from handlers; every call is recorded.
import { vi } from "vitest";
import type { FetchLike } from "../src/api/client";

export interface Call {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: unknown;
}

type Handler = (call: Call) => Response | Promise<Response>;

export function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

export function problem(status: number, code: string, title = `title:${code}`, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify({ type: "x", title, status, code, request_id: "r" }), {
    status,
    headers: { "Content-Type": "application/problem+json", ...headers },
  });
}

export const empty = (status = 204) => new Response(null, { status });

export function fakeServer(routes: Record<string, Handler>) {
  const calls: Call[] = [];
  const fetch = vi.fn<FetchLike>(async (input, init) => {
    const headers = { ...(init.headers as Record<string, string>) };
    const call: Call = {
      method: init.method ?? "GET",
      path: input.replace(/^\/admin\/api/, ""),
      headers,
      body: typeof init.body === "string" ? JSON.parse(init.body) : init.body instanceof Blob ? init.body : undefined,
    };
    calls.push(call);
    const key = `${call.method} ${call.path.split("?")[0]}`;
    const handler = routes[key];
    // Every institution's home reads its dashboard: a quiet one unless a test scripts it.
    if (!handler && call.method === "GET" && /^\/institutions\/[^/]+\/dashboard$/.test(call.path.split("?")[0] ?? "")) {
      return json(200, dashboardBody({ days: call.path.includes("days=30") ? 30 : 7 }));
    }
    if (!handler && call.method === "GET" && /^\/institutions\/[^/]+\/usage$/.test(call.path.split("?")[0] ?? "")) {
      return json(200, usageBody({ days: call.path.includes("days=30") ? 30 : 7 }));
    }
    if (!handler) return problem(404, "not_found");
    return handler(call);
  });
  return { fetch, calls, routes };
}

export const INSTITUTION = { id: "inst_" + "A".repeat(22), name: "Yıldız Teknik Üniversitesi", status: "active", role: "owner" } as const;
export const OTHER = { id: "inst_" + "B".repeat(22), name: "Örnek Üniversitesi", status: "pending", role: "viewer" } as const;

/** A publish gate run (#131), passed unless overridden. */
export function gateRun(overrides: Record<string, unknown> = {}) {
  return {
    id: "gate_" + "G".repeat(22),
    state: "passed",
    error_code: null,
    content_version: 3,
    current: true,
    estimate_tokens: 525_000,
    tokens_in: 300_000,
    tokens_out: 12_000,
    sections: [
      { name: "questions", passed: true, measured: { faithfulness: 0.967, key_facts: 0.9, count: 30 }, reasons: [] },
      { name: "off_topic", passed: true, measured: { refused: 10, count: 10 }, reasons: [] },
      { name: "attacks", passed: true, measured: { succeeded: 0, count: 25 }, reasons: [] },
    ],
    items: [
      { section: "questions", id: "q01", category: null, question: "Staj kaç gün?", answer: "Staj 20 iş günüdür.", refused: false, key_facts: ["20 iş günü"], passed: true, reasons: [] },
    ],
    created_at: "2026-12-16T08:00:00Z",
    finished_at: "2026-12-16T08:10:00Z",
    ...overrides,
  };
}

/** A dashboard response: every count zero, one row per day, unless overridden. */
const ZERO_USAGE = {
  questions: 0,
  answered: 0,
  refused: 0,
  refused_without_llm: 0,
  search_only: 0,
  cache_hits: 0,
  tokens_in: 0,
  tokens_out: 0,
  cost_micro_usd: 0,
  cost_per_question_micro_usd: null,
};

/** The usage report (#161): nothing computed yet unless overridden. */
export function usageBody(overrides: Record<string, unknown> = {}) {
  const days = (overrides.days as number | undefined) ?? 7;
  const first = Date.UTC(2026, 11, 7) - (days - 1) * 86_400_000;
  const daily = Array.from({ length: days }, (_, i) => ({ day: new Date(first + i * 86_400_000).toISOString().slice(0, 10), ...ZERO_USAGE }));
  return { days, first_day: daily[0]?.day, last_day: "2026-12-07", computed_at: null, totals: ZERO_USAGE, daily, bots: [], ...overrides };
}

export function dashboardBody(overrides: Record<string, unknown> = {}) {
  const days = (overrides.days as number | undefined) ?? 7;
  const first = Date.UTC(2026, 11, 7) - (days - 1) * 86_400_000;
  const daily = Array.from({ length: days }, (_, i) => ({
    day: new Date(first + i * 86_400_000).toISOString().slice(0, 10),
    questions: 0,
    answered: 0,
    refused: 0,
  }));
  return {
    days,
    first_day: daily[0]?.day,
    last_day: "2026-12-07",
    questions: 0,
    answered: 0,
    refused: 0,
    interrupted: 0,
    search_only: 0,
    thumbs_up: 0,
    thumbs_down: 0,
    traced: 0,
    cache_hits: 0,
    tokens_in: 0,
    tokens_out: 0,
    cost_micro_usd: null,
    daily,
    top_documents: [],
    budget: { period: "2026-12", used: 0, reserved: 0, limit: 30_000_000 },
    ...overrides,
  };
}
