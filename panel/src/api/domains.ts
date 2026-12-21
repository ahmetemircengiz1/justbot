// Domains an institution proves to control (ING-080; backend routers/panel_domains.py). Owner only.
import { z } from "zod";

export const DOMAIN_METHODS = ["dns_txt", "meta"] as const;
export type DomainMethod = (typeof DOMAIN_METHODS)[number];
export const MAX_DOMAINS = 20;

export const domainSchema = z.object({
  id: z.string(),
  hostname: z.string(),
  method: z.enum(DOMAIN_METHODS),
  record: z.string(),
  status: z.enum(["pending", "verified", "failed"]),
  checking: z.boolean(),
  last_error: z.enum(["not_found", "unreachable"]).nullable(),
  verified_at: z.string().nullable(),
  last_checked_at: z.string().nullable(),
  created_at: z.string(),
});
export type Domain = z.infer<typeof domainSchema>;
export const domainsSchema = z.object({ items: z.array(domainSchema) });
