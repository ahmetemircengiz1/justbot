// Form inputs that hold one item per line (start addresses, patterns, allowed addresses) and the
// host name of a domain. The server checks them again; these only catch typing mistakes early.

export type ListResult = { ok: true; items: string[] } | { ok: false; error: "too_many" | "too_long" };

/** One item per non-empty line, trimmed, duplicates dropped (first kept, order kept). */
export function listLines(text: string, max: number, maxLength: number): ListResult {
  const seen = new Set<string>();
  const items: string[] = [];
  for (const raw of text.split(/\r\n|\r|\n/)) {
    const item = raw.trim();
    if (!item || seen.has(item)) continue;
    if (item.length > maxLength) return { ok: false, error: "too_long" };
    seen.add(item);
    items.push(item);
  }
  if (items.length > max) return { ok: false, error: "too_many" };
  return { ok: true, items };
}

const LABEL = /^(?!-)[a-z0-9-]{1,63}(?<!-)$/;

/** A host name as the server stores it (lower case, no scheme, path, port or trailing dot), or
 * null when it cannot be one. */
export function cleanHostname(text: string): string | null {
  const host = text.trim().toLowerCase().replace(/\.$/, "");
  if (host.length < 1 || host.length > 253) return null;
  const labels = host.split(".");
  if (labels.length < 2) return null;
  return labels.every((label) => LABEL.test(label)) ? host : null;
}
