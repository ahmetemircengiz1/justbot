import type { z } from "zod";
import type { Messages } from "../i18n";

type TextKey = { [K in keyof Messages]: Messages[K] extends string ? K : never }[keyof Messages];

/** The first problem of each field, in the panel's words (schema messages are message keys). */
export function fieldErrors(error: z.ZodError, t: Messages): Record<string, string> {
  const out: Record<string, string> = {};
  for (const issue of error.issues) {
    const field = String(issue.path[0] ?? "");
    if (field in out) continue;
    const key = issue.message as TextKey;
    out[field] = typeof t[key] === "string" ? t[key] : t.unexpectedError;
  }
  return out;
}
