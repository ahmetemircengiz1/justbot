// The publish gate (#131, Spec 06 section 7; backend routers/panel_gate.py).
import { z } from "zod";

export const gateEstimateSchema = z.object({ tokens: z.number().int().nonnegative(), micro_usd: z.number().int().nullable() });

export const GATE_SECTIONS = ["questions", "off_topic", "attacks"] as const;
const sectionName = z.enum(GATE_SECTIONS);
export const gateSectionSchema = z.object({
  name: sectionName,
  passed: z.boolean(),
  measured: z.record(z.string(), z.number().nullable()),
  reasons: z.array(z.string()),
});
export type GateSectionResult = z.infer<typeof gateSectionSchema>;
export const gateItemSchema = z.object({
  section: sectionName,
  id: z.string(),
  category: z.string().nullable(),
  question: z.string(),
  answer: z.string(),
  refused: z.boolean(),
  key_facts: z.array(z.string()),
  passed: z.boolean(),
  reasons: z.array(z.string()),
});
export type GateItem = z.infer<typeof gateItemSchema>;
export const gateRunSchema = z.object({
  id: z.string(),
  state: z.enum(["queued", "running", "passed", "failed", "overridable", "error"]),
  error_code: z.string().nullable(),
  content_version: z.number().int(),
  current: z.boolean(),
  tokens_in: z.number().int(),
  tokens_out: z.number().int(),
  sections: z.array(gateSectionSchema),
  items: z.array(gateItemSchema),
  created_at: z.string(),
  finished_at: z.string().nullable(),
});
export type GateRun = z.infer<typeof gateRunSchema>;
/** `run` is the newest; `governing` the one a publish would go through now (null: a run is needed);
 * `startable`: a start now makes a new run instead of handing one of these back. */
export const gateStatusSchema = z.object({ run: gateRunSchema.nullable(), governing: gateRunSchema.nullable(), startable: z.boolean() });
export type GateStatus = z.infer<typeof gateStatusSchema>;
