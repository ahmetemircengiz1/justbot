// Shared legislation collections of the platform, turned on per bot (ING-110, ING-111; backend
// routers/panel_collections.py).
import { z } from "zod";

export const collectionSchema = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  official_url: z.string(),
  effective_date: z.string().nullable(),
  documents: z.number().int().nonnegative(),
  updated_at: z.string(),
  enabled: z.boolean(),
});
export type Collection = z.infer<typeof collectionSchema>;
export const collectionsSchema = z.object({ items: z.array(collectionSchema) });
