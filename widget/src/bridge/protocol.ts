// The messages between widget.js (on the institution's page) and the hosted chat page in its
// iframe (SEC-103). Both sides send only these shapes and accept only these shapes, and only from
// the exact window and origin they expect; anything else is dropped without a word.
//
// No answer, question history or token ever crosses: the page keeps the conversation to itself
// (API-031). The one piece of user text that crosses goes the other way, from the host's own
// `Justbot.ask(text)` call into the page.

export const SOURCE = "justbot";
export const VERSION = 1;
export const MAX_ASK_CHARS = 1000;

/** Page to loader. `taken`: the `ask` with this text reached the page (the loader keeps a
 * question until then and sends it again after a reload's `ready`, so none is lost while the
 * frame reloads). */
export type PageMessage = { type: "ready" } | { type: "close" } | { type: "taken"; text: string };
/** Loader to page. */
export type LoaderMessage = { type: "init" } | { type: "ask"; text: string };

type Wire<T> = T & { source: typeof SOURCE; v: typeof VERSION };

export function wire<T extends PageMessage | LoaderMessage>(message: T): Wire<T> {
  return { source: SOURCE, v: VERSION, ...message };
}

/** A question the host may pass on: a string, 1 to MAX_ASK_CHARS after trimming. */
export function askText(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  return text.length > 0 && text.length <= MAX_ASK_CHARS ? text : null;
}

/** The plain object's own keys, or null for anything that is not a plain data object. */
function ownKeys(data: unknown): string[] | null {
  if (typeof data !== "object" || data === null || Array.isArray(data)) return null;
  const proto = Object.getPrototypeOf(data) as unknown;
  if (proto !== Object.prototype && proto !== null) return null;
  return Object.keys(data).sort();
}

function envelope(data: unknown, keys: string[]): Record<string, unknown> | null {
  const seen = ownKeys(data);
  if (!seen || seen.join() !== [...keys].sort().join()) return null;
  const record = data as Record<string, unknown>;
  return record.source === SOURCE && record.v === VERSION ? record : null;
}

export function parsePageMessage(data: unknown): PageMessage | null {
  const bare = envelope(data, ["source", "v", "type"]);
  if (bare?.type === "ready" || bare?.type === "close") return { type: bare.type };
  const record = envelope(data, ["source", "v", "type", "text"]);
  if (record?.type !== "taken") return null;
  const text = askText(record.text);
  return text === null || text !== record.text ? null : { type: "taken", text };
}

export function parseLoaderMessage(data: unknown): LoaderMessage | null {
  if (envelope(data, ["source", "v", "type"])?.type === "init") return { type: "init" };
  const record = envelope(data, ["source", "v", "type", "text"]);
  if (record?.type !== "ask") return null;
  const text = askText(record.text);
  return text === null ? null : { type: "ask", text };
}
