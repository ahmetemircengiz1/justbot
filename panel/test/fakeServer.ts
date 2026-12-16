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
    if (!handler) return problem(404, "not_found");
    return handler(call);
  });
  return { fetch, calls, routes };
}

export const INSTITUTION = { id: "inst_" + "A".repeat(22), name: "Yıldız Teknik Üniversitesi", status: "active", role: "owner" } as const;
export const OTHER = { id: "inst_" + "B".repeat(22), name: "Örnek Üniversitesi", status: "pending", role: "viewer" } as const;
