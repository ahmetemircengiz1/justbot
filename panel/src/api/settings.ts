// Institution settings and support access (#113; backend routers/panel_settings.py, panel_support.py).
import { z } from "zod";

export const settingsSchema = z.object({
  student_number_format: z.string().nullable(),
  conversation_retention_days: z.number().int(),
  max_retention_days: z.number().int(),
});
export type InstitutionSettings = z.infer<typeof settingsSchema>;
export const settingsChangeSchema = settingsSchema.extend({ conversations_capped: z.number().int().nonnegative() });

// The template the server compiles (services/privacy/pii.py): `#` a digit, `A` a letter, others
// themselves; at most 32 characters, at least six `#`.
const FORMAT = /^[#A-Za-z0-9./-]{1,32}$/;
export const MIN_FORMAT_DIGITS = 6;

export function formatProblem(value: string): "formatShape" | "formatDigits" | null {
  const spec = value.trim();
  if (spec === "") return null; // clears the format
  if (!FORMAT.test(spec)) return "formatShape";
  if ([...spec].filter((c) => c === "#").length < MIN_FORMAT_DIGITS) return "formatDigits";
  return null;
}

/** An example number the template matches, to show what will be masked. */
export function formatExample(spec: string): string {
  let digit = 0;
  return [...spec.trim()].map((c) => (c === "#" ? String((digit++ * 3 + 2) % 10) : c === "A" ? "K" : c)).join("");
}

export const settingsFormSchema = (max: number) =>
  z.object({
    student_number_format: z.string().superRefine((value, ctx) => {
      const problem = formatProblem(value);
      if (problem) ctx.addIssue({ code: "custom", message: problem });
    }),
    conversation_retention_days: z.number({ message: "retentionRange" }).int("retentionRange").min(1, "retentionRange").max(max, "retentionRange"),
  });

/** Only what changed goes to the server; an empty format clears it. */
export function settingsPatch(
  current: InstitutionSettings,
  form: { student_number_format: string; conversation_retention_days: number },
): Partial<Pick<InstitutionSettings, "student_number_format" | "conversation_retention_days">> {
  const out: Partial<Pick<InstitutionSettings, "student_number_format" | "conversation_retention_days">> = {};
  const format = form.student_number_format.trim() || null;
  if (format !== current.student_number_format) out.student_number_format = format;
  if (form.conversation_retention_days !== current.conversation_retention_days) out.conversation_retention_days = form.conversation_retention_days;
  return out;
}

export const supportScopeSchema = z.enum(["metadata", "content"]);
export type SupportScope = z.infer<typeof supportScopeSchema>;
export const grantSchema = z.object({
  id: z.string().max(40),
  staff_email: z.string().nullable(),
  scope: supportScopeSchema,
  reason: z.string(),
  created_at: z.string(),
  expires_at: z.string(),
  revoked_at: z.string().nullable(),
  active: z.boolean(),
});
export type Grant = z.infer<typeof grantSchema>;
export const grantsSchema = z.object({ items: z.array(grantSchema), next_cursor: z.string().nullable() });

const codePoints = (value: string) => [...value].length;
export const grantFormSchema = z.object({
  staff_email: z.string().trim().min(1, "emailRequired").max(254, "tooLong").regex(/^[^\s@]+@[^\s@]+$/, "emailFormat"),
  scope: supportScopeSchema,
  hours: z.number({ message: "hoursRange" }).int("hoursRange").min(1, "hoursRange").max(72, "hoursRange"),
  reason: z
    .string()
    .trim()
    .refine((v) => codePoints(v) >= 10, { message: "reasonTooShort" })
    .refine((v) => codePoints(v) <= 1000, { message: "grantReasonTooLong" }),
});
