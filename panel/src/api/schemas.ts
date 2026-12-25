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
  // null: published through a passed publish gate (#131), which needs no reason
  reason: z.string().nullable(),
  content_version: z.number().int(),
  actor_id: z.string(),
  created_at: z.string(),
  gate: z.enum(["passed", "overridden"]).nullable().optional(),
});
export type StatusChange = z.infer<typeof statusChangeSchema>;
export const statusChangesSchema = z.object({ items: z.array(statusChangeSchema).max(20) });

// --- sources, documents, jobs, review (#108); shapes only, the server bounds lengths ---------
export const contentTypeSchema = z.enum(["pdf", "docx", "txt", "md", "html", "note"]);
export const warningSchema = z.object({ code: z.literal("personal_data"), kinds: z.array(z.enum(["iban", "tckn"])), message: z.string() });

export const sourceCreatedSchema = z.object({
  id: z.string(),
  kind: z.enum(["file", "note"]),
  title: z.string(),
  document: z.object({ id: z.string(), title: z.string(), filename: z.string().nullable(), content_type: contentTypeSchema, byte_size: z.number().int() }),
  job: z.object({ id: z.string(), state: z.literal("queued") }),
  warnings: z.array(warningSchema),
});
export type SourceCreated = z.infer<typeof sourceCreatedSchema>;

export const versionCreatedSchema = z.object({
  document_id: z.string(),
  version_no: z.number().int(),
  job: z.object({ id: z.string(), state: z.literal("queued") }),
  warnings: z.array(warningSchema),
});

const qualitySchema = z.object({
  pages: z.number().int().nullable(),
  ocr_pages: z.number().int().nullable(),
  ocr_low_confidence_pages: z.number().int().nullable(),
  tables: z.number().int().nullable(),
  articles: z.number().int().nullable(),
  ocr_ratio: z.number().nullable(),
  warnings: z.array(z.object({ code: z.string(), message: z.string() })),
  suggest_restructure: z.boolean(),
  personal_data: warningSchema.nullable(),
});

export const versionSchema = z.object({
  version_no: z.number().int(),
  status: z.enum(["pending", "ready", "failed"]),
  current: z.boolean(),
  error: z.object({ code: z.string(), message: z.string() }).nullable(),
  byte_size: z.number().int(),
  page_count: z.number().int().nullable(),
  quality: qualitySchema,
  created_at: z.string(),
  parsed_at: z.string().nullable(),
});
export type Version = z.infer<typeof versionSchema>;

export const documentSchema = z.object({
  id: z.string(),
  title: z.string(),
  filename: z.string().nullable(),
  content_type: contentTypeSchema,
  pinned: z.boolean(),
  expires_at: z.string().nullable(),
  source_kind: z.enum(["file", "note", "crawl_section", "push"]),
  source_status: z.enum(["pending", "active", "disabled"]),
  current_version: versionSchema.nullable(),
  latest_version: versionSchema.nullable(),
  searchable_chunks: z.number().int(),
  pending_review: z.number().int(),
  created_at: z.string(),
});
export type Document = z.infer<typeof documentSchema>;
export const documentsSchema = z.object({ items: z.array(documentSchema), next_cursor: z.string().nullable() });
export const documentDetailSchema = documentSchema.extend({ versions: z.array(versionSchema) });
export type DocumentDetail = z.infer<typeof documentDetailSchema>;

export const jobStateSchema = z.enum(["queued", "sniffing", "parsing", "chunking", "scanning", "embedding", "indexing", "done", "failed", "crawling"]);
export type JobState = z.infer<typeof jobStateSchema>;
export const jobSchema = z.object({
  id: z.string(),
  kind: z.enum(["ingest", "reembed", "delete", "crawl"]),
  state: jobStateSchema,
  error: z.object({ code: z.string(), message: z.string(), warning: z.boolean() }).nullable(),
  document_id: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Job = z.infer<typeof jobSchema>;
export const jobsSchema = z.object({ items: z.array(jobSchema), next_cursor: z.string().nullable() });

export const reviewStatusSchema = z.enum(["pending", "approved", "rejected"]);
export type ReviewStatus = z.infer<typeof reviewStatusSchema>;
export const reviewItemSchema = z.object({
  document_id: z.string(),
  document_title: z.string(),
  version_no: z.number().int(),
  ordinal: z.number().int(),
  flags: z.array(z.string()),
  status: reviewStatusSchema,
  context_header: z.string(),
  text: z.string(),
  page_from: z.number().int().nullable(),
  page_to: z.number().int().nullable(),
  searchable: z.boolean(),
});
export type ReviewItem = z.infer<typeof reviewItemSchema>;
export const reviewQueueSchema = z.object({ items: z.array(reviewItemSchema), next_cursor: z.string().nullable() });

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

// Notes (services/content/sources.py: MAX_TITLE, NOTE_MAX_CHARS).
export const noteFormSchema = z.object({
  title: z.string().trim().min(1, "titleRequired").pipe(text(300)),
  body_markdown: z
    .string()
    .refine((v) => v.trim().length > 0, { message: "noteRequired" })
    .pipe(text(20_000, "noteTooLong")),
  pinned: z.boolean(),
});

// The test console (#109, Spec 05 section 6.1). Texts carry no length cap here: the server bounds
// them, and a stricter client check would only turn an answer into an error.
const suggestionSchema = z.object({ title: z.string(), document_id: z.string().nullable(), url: z.string().nullable(), excerpt: z.string().nullable() });
export const consoleSchema = z.object({
  answer: z.string(),
  refused: z.boolean(),
  reason: z.string().nullable(),
  refusal: z
    .object({
      message: z.string(),
      contact_heading: z.string().nullable(),
      contact_info: z.string().nullable(),
      suggestions_heading: z.string().nullable(),
      suggestions: z.array(suggestionSchema).max(20),
    })
    .nullable(),
  citations: z
    .array(
      z.object({
        n: z.number().int(),
        id: z.string().nullable(),
        title: z.string().nullable(),
        article_no: z.string().nullable(),
        page: z.number().int().nullable(),
        date: z.string().nullable(),
        url: z.string().nullable(),
        snippet: z.string().nullable(),
      }),
    )
    .max(50),
  pii_masked: z.boolean(),
  language: languageSchema,
  trace: z.object({
    pipeline: z.string().max(16),
    query_class: z.string().max(16).nullable(),
    cache_hit: z.boolean(),
    prompt_version: z.string().max(64).nullable(),
    model_id: z.string().max(128).nullable(),
    tokens_in: z.number().int(),
    tokens_out: z.number().int(),
    ttft_ms: z.number().int().nullable(),
    total_ms: z.number().int(),
    timings_ms: z.record(z.string().max(64), z.number().int()),
    over_budget: z.array(z.string().max(64)).max(50),
    flags: z.array(z.string().max(128)).max(100),
    passages: z
      .array(
        z.object({
          document_id: z.string().nullable(),
          document_title: z.string().nullable(),
          ordinal: z.number().int().nullable(),
          score: z.number().nullable(),
          similarity: z.number().nullable(),
          rerank_score: z.number().nullable(),
        }),
      )
      .max(50),
  }),
});
export type ConsoleAnswer = z.infer<typeof consoleSchema>;

export const MAX_QUESTION = 1000;
export const consoleFormSchema = z.object({
  question: text(MAX_QUESTION, "consoleQuestionTooLong").refine((value) => value.trim().length > 0, "questionRequired"),
});

// Widgets (#110, Spec 05 section 6.1; backend routers/panel_widgets.py, services/widgets/fields.py).
export const widgetSchema = z.object({
  id: z.string(),
  name: z.string(),
  allowed_origins: z.array(z.string()).max(20),
  theme: z.object({ primary_color: z.string(), position: z.enum(["right", "left"]), default_language: languageSchema }),
  usage_limit: z.object({
    question_allowance: z.number().int().nullable(),
    question_window_hours: z.number().int().nullable(),
    max_question_allowance: z.number().int().min(1),
    max_question_window_hours: z.number().int().min(1),
  }),
  privacy_url: z.string(),
  auto_routing: z.boolean(),
  direct_access: z.boolean(),
  human_check_mode: z.enum(["invisible", "always"]),
  status: z.enum(["active", "disabled"]),
  key_prefix: z.string(),
  key_rotated_at: z.string(),
  bot_ids: z.array(z.string()).max(10),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Widget = z.infer<typeof widgetSchema>;
export const widgetsSchema = z.object({ items: z.array(widgetSchema), next_cursor: z.string().nullable() });
export const widgetKeySchema = z.object({ widget: widgetSchema, key: z.string().regex(/^pk_(live|test)_[0-9A-Za-z]{20,40}$/) });
export const embedSchema = z.object({
  widget_id: z.string(),
  key_prefix: z.string(),
  loader: z.object({ version: z.string(), script_url: z.string(), integrity: z.string().regex(/^sha384-[A-Za-z0-9+/]{64}$/) }).nullable(),
  hosted_url: z.string().nullable(),
});
export type Embed = z.infer<typeof embedSchema>;

export const MAX_WIDGET_BOTS = 10;
export const MAX_ORIGINS = 20;
export const MIN_CONTRAST = 4.5; // WCAG 2.1 AA, white text on the color (services/widgets/fields.py)
const HEX = /^#[0-9A-Fa-f]{6}$/;

/** An embedding site as the server stores it (services/widgets/fields.py canonical_origin): https,
 * or http on localhost / 127.0.0.1 only; an ASCII host name or IPv4 address (no IPv6 literal: CSP
 * frame-ancestors cannot name one); scheme and host (and port), nothing else. */
export function siteOrigin(line: string): string | null {
  // A non-ASCII host comes back from URL as punycode, so it never equals the line below.
  if (line.length > 255) return null;
  let url: URL;
  try {
    url = new URL(line);
  } catch {
    return null;
  }
  const local = url.hostname === "localhost" || url.hostname === "127.0.0.1";
  if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) return null;
  if (url.username || url.password || url.search || url.hash || url.hostname.includes("[") || url.hostname.includes(":")) return null;
  const bare = line.endsWith("/") ? line.slice(0, -1) : line;
  return url.origin.toLowerCase() === bare.toLowerCase() ? url.origin : null;
}

/** One site per line; blank lines dropped. */
export function originLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

function channel(c: number): number {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

/** WCAG contrast of white text on a #RRGGBB color (1..21). */
export function contrastOnWhite(color: string): number {
  if (!HEX.test(color)) return 1;
  const [r, g, b] = [1, 3, 5].map((i) => channel(parseInt(color.slice(i, i + 2), 16))) as [number, number, number];
  const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return 1.05 / (lum + 0.05);
}

const optionalCount = (max: number) => z.number({ message: "countRange" }).int("countRange").min(1, "countRange").max(max, "countRange").nullable();

/** The widget form's rules; the limit caps are the server's (they come with the widget). */
export function widgetFormSchema(caps: { allowance: number; hours: number }) {
  return z.object({
  name: z.string().trim().min(1, "nameRequired").pipe(text(120)),
  allowed_origins: z
    .array(z.string())
    .max(MAX_ORIGINS, "tooManyOrigins")
    .refine((lines) => lines.every((line) => siteOrigin(line) !== null), { message: "originFormat" })
    .transform((lines) => lines.map((line) => siteOrigin(line) ?? line))
    .refine((origins) => new Set(origins).size === origins.length, { message: "originDuplicate" }),
  primary_color: z
    .string()
    .regex(HEX, "colorFormat")
    .refine((c) => contrastOnWhite(c) >= MIN_CONTRAST, { message: "colorContrast" })
    .transform((c) => c.toUpperCase()),
  position: z.enum(["right", "left"]),
  default_language: languageSchema,
  question_allowance: optionalCount(caps.allowance),
  question_window_hours: optionalCount(caps.hours),
  // Sent in the URL's encoded form (percent-encoded path, punycode host): the server takes
  // ASCII only, so a Turkish address typed as read must still be saved.
  privacy_url: z
    .string()
    .trim()
    .refine((v) => v === "" || httpsUrl(v), { message: "privacyUrlFormat" })
    .transform((v) => (v === "" ? "" : new URL(v).href))
    .refine((v) => v.length <= 500, { message: "tooLong" }),
  direct_access: z.boolean(),
  status: z.enum(["active", "disabled"]),
  bot_ids: z.array(z.string()).max(MAX_WIDGET_BOTS, "tooManyBots"),
  });
}
export type WidgetForm = z.infer<ReturnType<typeof widgetFormSchema>>;

function httpsUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password;
  } catch {
    return false;
  }
}

// Conversations (#111): masked text only, shaped by routers/panel_conversations.py.
export const conversationSchema = z.object({
  conversation_id: z.string().max(40),
  bot_id: z.string().max(40),
  bot_name: z.string(),
  widget_id: z.string().max(40).nullable(),
  channel: z.string(),
  language: z.string(),
  started_at: z.string(),
  last_activity_at: z.string(),
  message_count: z.number().int().min(0),
  thumbs_down_count: z.number().int().min(0),
  refusal_count: z.number().int().min(0),
  preview: z.string(),
});
export type Conversation = z.infer<typeof conversationSchema>;
export const conversationsSchema = z.object({ items: z.array(conversationSchema), next_cursor: z.string().nullable() });

export const conversationMessageSchema = z.object({
  message_id: z.string().max(40),
  role: z.enum(["user", "assistant"]),
  text: z.string(),
  refusal_reason: z.string().nullable(),
  created_at: z.string(),
  citations: z.array(
    z.object({
      n: z.number().int(),
      title: z.string().nullable(),
      article_no: z.string().nullable(),
      page: z.number().int().nullable(),
      url: z.string().nullable(),
    }),
  ),
  feedback: z
    .object({ rating: z.enum(["up", "down"]), reason_code: z.string().nullable(), comment: z.string().nullable() })
    .nullable(),
});
export type ConversationMessage = z.infer<typeof conversationMessageSchema>;
export const conversationDetailSchema = z.object({
  conversation: conversationSchema,
  messages: z.array(conversationMessageSchema),
  next_cursor: z.string().nullable(),
});

/** The list's query string: only the filters that are set, in a fixed order. */
export function conversationQuery(filters: { botId: string; thumbsDown: boolean; refused: boolean }, cursor: string | null, limit: number): string {
  const params = new URLSearchParams({ order: "newest", limit: String(limit) });
  if (filters.botId) params.set("bot_id", filters.botId);
  if (filters.thumbsDown) params.set("feedback", "down");
  if (filters.refused) params.set("refused", "true");
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}

// --- dashboard (#112) ---

const count = z.number().int().nonnegative();

export const dashboardSchema = z.object({
  days: z.union([z.literal(7), z.literal(30)]),
  first_day: z.string().max(10),
  last_day: z.string().max(10),
  questions: count,
  answered: count,
  refused: count,
  interrupted: count,
  search_only: count,
  thumbs_up: count,
  thumbs_down: count,
  traced: count,
  cache_hits: count,
  tokens_in: count,
  tokens_out: count,
  cost_micro_usd: count.nullable(), // null: no price is set
  daily: z.array(z.object({ day: z.string().max(10), questions: count, answered: count, refused: count })).max(31),
  // The server cuts a title at 200 code points; zod counts code points too (an emoji is one), as
  // the dashboard test locks.
  top_documents: z.array(z.object({ bot_id: z.string().max(40), bot_name: z.string().max(200), title: z.string().max(200), answers: count })).max(5),
  budget: z.object({ period: z.string().max(7), used: count, reserved: count, limit: count }).nullable(),
});
export type Dashboard = z.infer<typeof dashboardSchema>;

// --- usage and cost per bot (#161) ---

const usageFigures = {
  questions: count,
  answered: count,
  refused: count,
  refused_without_llm: count,
  search_only: count,
  cache_hits: count,
  tokens_in: count,
  tokens_out: count,
  cost_micro_usd: count.nullable(), // null: no price was set on a day of it
  cost_per_question_micro_usd: count.nullable(),
};

export const usageSchema = z.object({
  days: z.union([z.literal(7), z.literal(30)]),
  first_day: z.string().max(10),
  last_day: z.string().max(10),
  computed_at: z.string().max(40).nullable(),
  totals: z.object(usageFigures),
  daily: z.array(z.object({ day: z.string().max(10), ...usageFigures })).max(31),
  // A bot deleted since keeps its usage, without an id or a name.
  bots: z.array(z.object({ bot_id: z.string().max(40).nullable(), bot_name: z.string().max(200).nullable(), ...usageFigures })).max(500),
});
export type Usage = z.infer<typeof usageSchema>;

// --- members, invites, audit log (#113) ---

export const memberSchema = z.object({
  id: z.string().max(40),
  email: z.string(),
  role: roleSchema,
  joined_at: z.string(),
  totp_enabled: z.boolean(),
  is_me: z.boolean(),
});
export type Member = z.infer<typeof memberSchema>;
export const membersSchema = z.object({ items: z.array(memberSchema), next_cursor: z.string().nullable() });

export const inviteSchema = z.object({ id: z.string().max(40), email: z.string(), role: roleSchema, expires_at: z.string() });
export type Invite = z.infer<typeof inviteSchema>;
export const invitesSchema = z.object({ items: z.array(inviteSchema), next_cursor: z.string().nullable() });

// The server normalizes and checks the address (services/identity/invites.py); this only stops
// what can never be one.
export const inviteFormSchema = z.object({
  email: z.string().trim().min(1, "emailRequired").max(254, "tooLong").regex(/^[^\s@]+@[^\s@]+$/, "emailFormat"),
  role: roleSchema,
});

export const auditEntrySchema = z.object({
  chain_index: z.number().int(),
  created_at: z.string(),
  actor_type: z.enum(["user", "staff", "system", "api_key"]),
  actor_id: z.string().nullable(),
  action: z.string(),
  target: z.string().nullable(),
  metadata: z.record(z.string(), z.unknown()),
});
export type AuditEntry = z.infer<typeof auditEntrySchema>;
export const auditPageSchema = z.object({ items: z.array(auditEntrySchema), next_cursor: z.string().nullable() });

/** The audit log's action categories (services/audit: the part before the dot). */
export const AUDIT_CATEGORIES = ["member", "invite", "bot", "document", "widget", "support", "audit", "institution", "knowledge_gap"] as const;
export type AuditCategory = (typeof AUDIT_CATEGORIES)[number];

/** Filters as the screen holds them: days are the date inputs' YYYY-MM-DD, in local time. */
export interface AuditFilters {
  category: AuditCategory | "";
  actor: string;
  since: string;
  until: string;
}

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** The instant a local day starts, `offset` days after the given one; null for a malformed day. */
export function localDayStart(day: string, offset = 0): string | null {
  const match = DAY.exec(day);
  if (!match) return null;
  const [year, month, date] = [Number(match[1]), Number(match[2]), Number(match[3])];
  // A day that rolls over (2026-02-31) or a two-digit year (read as 19xx) is not one the input sends.
  const day0 = new Date(year, month - 1, date);
  if (day0.getFullYear() !== year || day0.getMonth() !== month - 1 || day0.getDate() !== date) return null;
  return new Date(year, month - 1, date + offset).toISOString();
}

/** The server's filter fields: `until` is exclusive, so the last chosen day is kept whole. */
export function auditFilterFields(filters: AuditFilters): { action?: string; actor?: string; since?: string; until?: string } {
  const out: { action?: string; actor?: string; since?: string; until?: string } = {};
  if (filters.category) out.action = filters.category;
  if (filters.actor) out.actor = filters.actor;
  const since = filters.since ? localDayStart(filters.since) : null;
  const until = filters.until ? localDayStart(filters.until, 1) : null;
  if (since) out.since = since;
  if (until) out.until = until;
  return out;
}

/** True when both days are set and the range runs backwards (the server would refuse it). */
export function auditRangeReversed(filters: AuditFilters): boolean {
  return Boolean(filters.since && filters.until && filters.since > filters.until);
}

export function auditQuery(filters: AuditFilters, cursor: string | null, limit: number): string {
  const params = new URLSearchParams({ limit: String(limit) });
  for (const [key, value] of Object.entries(auditFilterFields(filters))) params.set(key, value);
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}
