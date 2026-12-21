// Crawl targets of a bot (ING-081, ING-090, ING-094; backend routers/panel_crawl.py).
import { z } from "zod";
import { jobStateSchema } from "./schemas";

export const MAX_START_URLS = 10;
export const MAX_PATTERNS = 50;
export const MAX_PAGES = 500;

export const crawlSummarySchema = z.object({
  requests: z.number().int(),
  added: z.number().int(),
  changed: z.number().int(),
  unchanged: z.number().int(),
  removed: z.number().int(),
  errors: z.number().int(),
  refused: z.number().int(),
  shell: z.number().int(),
  kept: z.number().int(),
  stopped: z.enum(["pages", "requests", "time", "storage"]).nullable(),
  changes: z.array(z.object({ change: z.enum(["added", "changed", "removed"]), url: z.string() })),
});
export type CrawlSummary = z.infer<typeof crawlSummarySchema>;

export const crawlTargetSchema = z.object({
  id: z.string(),
  source_id: z.string(),
  name: z.string(),
  domain: z.string(),
  domain_verified: z.boolean(),
  start_urls: z.array(z.string()),
  include_patterns: z.array(z.string()),
  exclude_patterns: z.array(z.string()),
  is_announcement: z.boolean(),
  max_pages: z.number().int(),
  enabled: z.boolean(),
  awaiting_approval: z.boolean(),
  pages: z.number().int(),
  flagged_chunks: z.number().int(),
  next_run_at: z.string().nullable(),
  last_run_at: z.string().nullable(),
  last_summary: crawlSummarySchema.nullable(),
  job_id: z.string().nullable(),
  job_state: jobStateSchema.nullable(),
  job_error: z.object({ code: z.string(), message: z.string(), warning: z.boolean() }).nullable(),
});
export type CrawlTarget = z.infer<typeof crawlTargetSchema>;
export const crawlTargetsSchema = z.object({ items: z.array(crawlTargetSchema) });
