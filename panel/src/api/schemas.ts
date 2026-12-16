// The shapes the panel expects from /admin/api (backend routers/panel_*.py).
import { z } from "zod";

export const roleSchema = z.enum(["owner", "editor", "viewer"]);
export type Role = z.infer<typeof roleSchema>;

export const loginSchema = z.object({ mfa: z.enum(["verify", "enroll"]) });

export const enrollmentSchema = z.object({ secret: z.string().min(16).max(128), otpauth_uri: z.string().max(1024) });
export const recoveryCodesSchema = z.object({ recovery_codes: z.array(z.string().max(64)).max(32) });
export const recoveryUsedSchema = z.object({ remaining_recovery_codes: z.number().int().min(0) });

export const institutionSchema = z.object({
  id: z.string().max(40),
  name: z.string().max(300),
  status: z.enum(["pending", "active", "suspended"]),
  role: roleSchema,
});
export type Institution = z.infer<typeof institutionSchema>;
export const institutionsSchema = z.object({ items: z.array(institutionSchema), next_cursor: z.string().nullable() });

export const sessionSchema = z.object({
  id: z.string().max(40),
  started_at: z.string(),
  last_used_at: z.string(),
  expires_at: z.string(),
  user_agent: z.string().nullable(),
  current: z.boolean(),
});
export type Session = z.infer<typeof sessionSchema>;
export const sessionsSchema = z.object({ items: z.array(sessionSchema) });

/** Form inputs, checked before anything is sent. */
export const loginFormSchema = z.object({
  email: z.string().trim().min(1, "emailRequired").max(254, "tooLong"),
  password: z.string().min(1, "passwordRequired").max(1024, "tooLong"),
});
export const totpFormSchema = z.object({ code: z.string().regex(/^[0-9]{6}$/, "codeFormat") });
export const recoveryFormSchema = z.object({ code: z.string().trim().min(1, "recoveryRequired").max(32, "tooLong") });

/** A 6-digit code typed with spaces or dashes ("123 456") is still the code. */
export function normalizeCode(raw: string): string {
  return raw.replace(/[\s-]/g, "");
}
