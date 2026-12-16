import type { Api } from "./client";
import { institutionsSchema, type Institution } from "./schemas";

// A member of many institutions (platform staff with support access, a consortium) must reach
// every one of them: all pages are read. The cap only stops a server that never ends the list.
const PAGE = 100;
const MAX_PAGES = 50;

export async function allInstitutions(api: Api, signal?: AbortSignal): Promise<{ items: Institution[] }> {
  const items: Institution[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const query = new URLSearchParams({ limit: String(PAGE) });
    if (cursor) query.set("cursor", cursor);
    const data = await api.get(`/institutions?${query.toString()}`, institutionsSchema, signal);
    items.push(...data.items);
    if (!data.next_cursor || data.next_cursor === cursor) break;
    cursor = data.next_cursor;
  }
  return { items };
}
