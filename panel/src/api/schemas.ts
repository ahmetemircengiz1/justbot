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

export const botStatusSchema = z.enum(["draft", "published", "paused"]);
export type BotStatus = z.infer<typeof botStatusSchema>;
export const languageSchema = z.enum(["tr", "en"]);
export type BotLanguage = z.infer<typeof languageSchema>;

// Response shapes: lengths are the server's to bound (in code points, which zod's .max() does
// not count), so only the shape is checked here.
export const botSchema = z.object({
  id: z.string(),
  name: z.string(),
  slug: z.string(),
  description: z.string(),
  topic_profile: z.string(),
  sample_questions: z.array(z.string()).max(8),
  languages: z.array(languageSchema).max(2),
  status: botStatusSchema,
  content_version: z.number().int(),
  published_version: z.number().int().nullable(),
  settings: z.object({
    announcement_ttl_days: z.number().int(),
    contact_info: z.string(),
    top_k: z.number().int().nullable(),
  }),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Bot = z.infer<typeof botSchema>;
export const botsSchema = z.object({ items: z.array(botSchema), next_cursor: z.string().nullable() });

export const statusChangeSchema = z.object({
  status: z.enum(["published", "paused"]),
  reason: z.string(),
  content_version: z.number().int(),
  actor_id: z.string(),
  created_at: z.string(),
});
export type StatusChange = z.infer<typeof statusChangeSchema>;
export const statusChangesSchema = z.object({ items: z.array(statusChangeSchema).max(20) });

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

// The same bounds as the backend (routers/panel_bots.py, services/content/bots.py).
export const TOP_K_CHOICES = [4, 5, 6, 7, 8, 9, 10] as const;
const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

/** Length in code points, as the backend counts it (an emoji is one, not two UTF-16 units). */
export function codePoints(value: string): number {
  return [...value].length;
}
function text(max: number, message = "tooLong") {
  return z.string().refine((v) => codePoints(v) <= max, { message });
}


export const newBotFormSchema = z.object({ name: z.string().trim().min(1, "nameRequired").pipe(text(120)) });

export const botFormSchema = z.object({
  name: z.string().trim().min(1, "nameRequired").pipe(text(120)),
  slug: z.string().trim().max(63, "tooLong").regex(SLUG, "slugFormat"),
  description: text(2000),
  topic_profile: text(4000),
  sample_questions: z
    .array(
      z
        .string()
        .trim()
        .refine((v) => codePoints(v) >= 3, { message: "questionTooShort" })
        .pipe(text(200, "questionTooLong")),
    )
    .max(8, "tooManyQuestions"),
  languages: z.array(languageSchema).min(1, "languageRequired").max(2),
  contact_info: text(500),
  announcement_ttl_days: z.number({ message: "ttlRange" }).int("ttlRange").min(1, "ttlRange").max(3650, "ttlRange"),
  top_k: z.number().int().min(4).max(10).nullable(),
});
export type BotForm = z.infer<typeof botFormSchema>;

export const reasonFormSchema = z.object({
  reason: z
    .string()
    .trim()
    .refine((v) => codePoints(v) >= 10, { message: "reasonTooShort" })
    .pipe(text(500, "reasonTooLong")),
});

/** One sample question per line; blank lines dropped. */
export function questionLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}
