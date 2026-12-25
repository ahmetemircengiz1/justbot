// Secret API keys (`sk_`, ING-090; backend routers/panel_api_keys.py). Owner only; making or
// rotating one asks for a fresh TOTP, revoking does not.
import { z } from "zod";

export const API_KEY_SCOPES = ["chat", "sources:write"] as const;
export type ApiKeyScope = (typeof API_KEY_SCOPES)[number];
export const DEFAULT_KEY_DAYS = 365;
export const MAX_KEY_DAYS = 730;

export const apiKeySchema = z.object({
  id: z.string(),
  name: z.string(),
  key_prefix: z.string(),
  scopes: z.array(z.enum(API_KEY_SCOPES)),
  all_bots: z.boolean(),
  bot_ids: z.array(z.string()),
  ip_allowlist: z.array(z.string()),
  rate_limit_per_min: z.number().int(),
  expires_at: z.string(),
  last_used_at: z.string().nullable(),
  previous_valid_until: z.string().nullable(),
  revoked_at: z.string().nullable(),
  created_at: z.string(),
});
export type ApiKey = z.infer<typeof apiKeySchema>;
export const apiKeysSchema = z.object({ items: z.array(apiKeySchema), next_cursor: z.string().nullable() });
/** The plain key comes back once, here only. */
export const apiKeyCreatedSchema = z.object({ api_key: apiKeySchema, key: z.string().startsWith("sk_") });
export type ApiKeyCreated = z.infer<typeof apiKeyCreatedSchema>;
