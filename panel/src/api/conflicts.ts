// Conflicts between a bot's passages (ING-060, ING-061; backend routers/panel_conflicts.py).
import { z } from "zod";

export const CONFLICT_STATUSES = ["open", "resolved", "dismissed"] as const;
export type ConflictStatus = (typeof CONFLICT_STATUSES)[number];
export const CONFLICT_KINDS = ["date", "amount", "percent", "duration", "count"] as const;
export const CONFLICT_PAGE = 50;

const sideSchema = z.object({
  document_id: z.string(),
  document_title: z.string(),
  version_no: z.number().int(),
  ordinal: z.number().int(),
  published_at: z.string().nullable(),
  value: z.string(),
  excerpt: z.string(),
});
export type ConflictSide = z.infer<typeof sideSchema>;
export const conflictSchema = z.object({
  id: z.string(),
  kind: z.enum(CONFLICT_KINDS),
  topic: z.string(),
  status: z.enum(CONFLICT_STATUSES),
  detected_at: z.string(),
  resolved_at: z.string().nullable(),
  a: sideSchema,
  b: sideSchema,
});
export type Conflict = z.infer<typeof conflictSchema>;
export const conflictsSchema = z.object({ items: z.array(conflictSchema), next_cursor: z.string().nullable() });

export function conflictQuery(status: ConflictStatus, cursor: string | null): string {
  const params = new URLSearchParams({ status, limit: String(CONFLICT_PAGE) });
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}
