// Knowledge gaps (#114, RAG-141; backend routers/panel_gaps.py).
import { z } from "zod";
import { sourceCreatedSchema } from "./schemas";

export const GAP_STATUSES = ["open", "resolved"] as const;
export type GapStatus = (typeof GAP_STATUSES)[number];
export const MAX_GAPS = 100;

export const gapSchema = z.object({
  id: z.string(),
  bot_id: z.string(),
  bot_name: z.string(),
  status: z.enum(GAP_STATUSES),
  count: z.number().int().nonnegative(),
  first_seen_at: z.string(),
  last_seen_at: z.string(),
  questions: z.array(z.string()),
  resolved_at: z.string().nullable(),
  resolved_by: z.string().nullable(),
  note_document_id: z.string().nullable(),
  note_title: z.string().nullable(),
});
export type Gap = z.infer<typeof gapSchema>;
export const gapsSchema = z.object({ items: z.array(gapSchema) });
export const gapResolvedSchema = z.object({ gap_id: z.string(), resolved: z.boolean(), note: sourceCreatedSchema });
export type GapResolved = z.infer<typeof gapResolvedSchema>;

/** The list's query string: the status, and the bot only when one is chosen. */
export function gapQuery(status: GapStatus, botId: string): string {
  const params = new URLSearchParams({ status, limit: String(MAX_GAPS) });
  if (botId) params.set("bot_id", botId);
  return params.toString();
}
