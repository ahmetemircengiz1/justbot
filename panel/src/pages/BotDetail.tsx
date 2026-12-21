import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { GateRun } from "../api/gate";
import {
  botFormSchema,
  botSchema,
  questionLines,
  reasonFormSchema,
  statusChangesSchema,
  TOP_K_CHOICES,
  type Bot,
  type BotLanguage,
  type Institution,
} from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { GATE_POLL_LIMIT_MS, gateKey, GateSection, useGate } from "../components/GateSection";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import type { Messages } from "../i18n";
import { publishMode } from "../lib/gate";
import { href, type Route } from "../router";


function botPath(institutionId: string, botId: string): string {
  return `/institutions/${institutionId}/bots/${botId}`;
}

/** Where the server said a field was wrong: a 422 names the fields, a taken slug is the slug's.
 * Keys are the form's own field names. */
export function serverFieldErrors(error: unknown, t: Messages): Record<string, string> {
  const out: Record<string, string> = {};
  if (!(error instanceof ApiError)) return out;
  if (error.status === 409 && error.code === "slug_taken") out.slug = error.title ?? t.slugFormat;
  if (error.status === 422) {
    for (const path of error.fields) {
      const parts = path.split(".");
      const field = parts[0] === "settings" ? parts[1] : parts[0];
      if (field && !(field in out)) out[field] = t.invalidField;
    }
  }
  return out;
}

/** Bot detail (Spec 05 section 6.1): settings for owners and editors, publishing and deletion
 * for owners. The role only shapes the screen; the server checks it on every call (API-060). */
export function BotDetail({
  institution,
  botId,
  navigate,
}: {
  institution: Institution;
  botId: string;
  navigate: (route: Route) => void;
}) {
  const { api, t } = usePanel();
  // Kept here: the settings form remounts after a save (it restarts from the saved bot).
  const [saved, setSaved] = useState(false);
  const bot = useQuery({
    queryKey: ["bot", institution.id, botId],
    queryFn: ({ signal }) => api.get(botPath(institution.id, botId), botSchema, signal),
  });
  const back: Route = { name: "bots", institutionId: institution.id };
  const link = (
    <a
      href={href(back)}
      onClick={(event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(back);
      }}
    >
      {t.backToBots}
    </a>
  );
  if (bot.error instanceof ApiError && bot.error.status === 404) {
    return (
      <section>
        <h1>{t.notFound}</h1>
        {link}
      </section>
    );
  }
  if (!bot.data) {
    return (
      <section>
        <ErrorText error={bot.error} />
        {bot.error ? null : <p role="status">{t.loading}</p>}
        {link}
      </section>
    );
  }
  return (
    <section aria-labelledby="jb-bot-title">
      <p>{link}</p>
      <h1 id="jb-bot-title">{bot.data.name}</h1>
      <p>
        {t.botStatusLabel}: <span className={`jb-status jb-status-${bot.data.status}`}>{t.botStatus[bot.data.status]}</span>
      </p>
      <p>
        <a
          href={href({ name: "sources", institutionId: institution.id, botId })}
          onClick={(event) => {
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            navigate({ name: "sources", institutionId: institution.id, botId });
          }}
        >
          {t.sources}
        </a>
        {institution.role !== "viewer" ? (
          <>
            {" · "}
            <a
              href={href({ name: "console", institutionId: institution.id, botId })}
              onClick={(event) => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                navigate({ name: "console", institutionId: institution.id, botId });
              }}
            >
              {t.console}
            </a>
          </>
        ) : null}
        {(["crawl", "conflicts", "collections"] as const).map((name) => (
          <span key={name}>
            {" · "}
            <a
              href={href({ name, institutionId: institution.id, botId })}
              onClick={(event) => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                navigate({ name, institutionId: institution.id, botId });
              }}
            >
              {t.botSection[name]}
            </a>
          </span>
        ))}
      </p>
      {/* Remounted when the saved settings change (a save here or a member's elsewhere), so the
          form starts from what the server holds; a publish or pause leaves a draft alone. */}
      <p role="status" className="jb-notice">
        {saved ? t.saved : null}
      </p>
      <SettingsForm key={settingsKey(bot.data)} institution={institution} bot={bot.data} onEdit={() => setSaved(false)} onSaved={() => setSaved(true)} />
      <StatusSection institution={institution} bot={bot.data} onChanged={() => setSaved(false)} />
      {institution.role === "owner" ? (
        <DeleteSection institution={institution} bot={bot.data} onDeleted={() => navigate(back)} />
      ) : null}
    </section>
  );
}

/** What the settings form shows; status and versions are not part of it. */
export function settingsKey(bot: Bot): string {
  const { name, slug, description, topic_profile, sample_questions, languages, settings } = bot;
  return JSON.stringify([name, slug, description, topic_profile, sample_questions, languages, settings]);
}

function SettingsForm({
  institution,
  bot,
  onEdit,
  onSaved,
}: {
  institution: Institution;
  bot: Bot;
  onEdit: () => void;
  onSaved: () => void;
}) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const canEdit = institution.role !== "viewer";
  const [name, setName] = useState(bot.name);
  const [slug, setSlug] = useState(bot.slug);
  const [description, setDescription] = useState(bot.description);
  const [topicProfile, setTopicProfile] = useState(bot.topic_profile);
  const [questions, setQuestions] = useState(bot.sample_questions.join("\n"));
  const [languages, setLanguages] = useState<BotLanguage[]>(bot.languages);
  const [contact, setContact] = useState(bot.settings.contact_info);
  const [ttl, setTtl] = useState(String(bot.settings.announcement_ttl_days));
  const [topK, setTopK] = useState(bot.settings.top_k === null ? "" : String(bot.settings.top_k));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: (body: unknown) => api.patch(botPath(institution.id, bot.id), botSchema, body),
    onSuccess: (saved) => {
      client.setQueryData(["bot", institution.id, bot.id], saved);
      void client.invalidateQueries({ queryKey: ["bots", institution.id] });
      void client.invalidateQueries({ queryKey: gateKey(institution.id, bot.id) }); // a result holds only for the settings it measured
      onSaved();
    },
    onError: (error) => setErrors(serverFieldErrors(error, t)),
  });

  const toggle = (language: BotLanguage, on: boolean) =>
    setLanguages((current) => (on ? [...current.filter((l) => l !== language), language] : current.filter((l) => l !== language)));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (save.isPending || !canEdit) return;
    onEdit();
    const parsed = botFormSchema.safeParse({
      name,
      slug,
      description,
      topic_profile: topicProfile,
      sample_questions: questionLines(questions),
      languages: (["tr", "en"] as const).filter((l) => languages.includes(l)),
      contact_info: contact,
      announcement_ttl_days: ttl.trim() === "" ? Number.NaN : Number(ttl),
      top_k: topK === "" ? null : Number(topK),
    });
    if (!parsed.success) {
      setErrors(fieldErrors(parsed.error, t));
      return;
    }
    setErrors({});
    const { announcement_ttl_days, contact_info, top_k, ...fields } = parsed.data;
    save.mutate({ ...fields, settings: { announcement_ttl_days, contact_info, top_k } });
  };

  const general = save.error instanceof ApiError && Object.keys(serverFieldErrors(save.error, t)).length > 0 ? null : save.error;
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-settings-title">
      <h2 id="jb-settings-title">{t.settingsTitle}</h2>
      {canEdit ? null : <p>{t.readOnlySettings}</p>}
      <ErrorText error={general} />
      <fieldset disabled={!canEdit} className="jb-fieldset">
        <Field label={t.name} name="name" value={name} onChange={(e) => setName(e.target.value)} error={errors.name} required />
        <Field label={t.slug} name="slug" hint={t.slugHint} value={slug} onChange={(e) => setSlug(e.target.value)} error={errors.slug} required />
        <TextAreaField label={t.description} name="description" rows={3} value={description} onChange={(e) => setDescription(e.target.value)} error={errors.description} />
        <TextAreaField
          label={t.topicProfile}
          name="topic_profile"
          hint={t.topicProfileHint}
          rows={4}
          value={topicProfile}
          onChange={(e) => setTopicProfile(e.target.value)}
          error={errors.topic_profile}
         
        />
        <TextAreaField
          label={t.sampleQuestions}
          name="sample_questions"
          hint={t.sampleQuestionsHint}
          rows={4}
          value={questions}
          onChange={(e) => setQuestions(e.target.value)}
          error={errors.sample_questions}
        />
        <fieldset className="jb-choices" aria-invalid={errors.languages ? true : undefined} aria-describedby={errors.languages ? "jb-languages-error" : undefined}>
          <legend>{t.languages}</legend>
          {(["tr", "en"] as const).map((language) => (
            <label key={language} className="jb-choice">
              <input type="checkbox" checked={languages.includes(language)} onChange={(e) => toggle(language, e.target.checked)} />
              {t.langName[language]}
            </label>
          ))}
          {errors.languages ? (
            <p className="jb-field-error" id="jb-languages-error">
              {errors.languages}
            </p>
          ) : null}
        </fieldset>
        <TextAreaField
          label={t.contactInfo}
          name="contact_info"
          hint={t.contactInfoHint}
          rows={2}
          value={contact}
          onChange={(e) => setContact(e.target.value)}
          error={errors.contact_info}
         
        />
        <Field
          label={t.ttlDays}
          name="announcement_ttl_days"
          hint={t.ttlDaysHint}
          type="number"
          inputMode="numeric"
          min={1}
          max={3650}
          value={ttl}
          onChange={(e) => setTtl(e.target.value)}
          error={errors.announcement_ttl_days}
        />
        <div className="jb-field">
          <label htmlFor="jb-top-k">{t.topK}</label>
          <p className="jb-hint" id="jb-top-k-hint">
            {t.topKHint}
          </p>
          <select
            id="jb-top-k"
            name="top_k"
            value={topK}
            onChange={(e) => setTopK(e.target.value)}
            aria-describedby={errors.top_k ? "jb-top-k-hint jb-top-k-error" : "jb-top-k-hint"}
            aria-invalid={errors.top_k ? true : undefined}
          >
            <option value="">{t.topKDefault}</option>
            {TOP_K_CHOICES.map((n) => (
              <option key={n} value={String(n)}>
                {n}
              </option>
            ))}
          </select>
          {errors.top_k ? (
            <p className="jb-field-error" id="jb-top-k-error">
              {errors.top_k}
            </p>
          ) : null}
        </div>
        {canEdit ? (
          <button type="submit" className="jb-primary" disabled={save.isPending}>
            {t.save}
          </button>
        ) : null}
      </fieldset>
    </form>
  );
}

/** The publish gate and what its result allows: the gate for editors and owners, publishing and
 * pausing for owners. */
function StatusSection({ institution, bot, onChanged }: { institution: Institution; bot: Bot; onChanged: () => void }) {
  const canMeasure = institution.role !== "viewer";
  const [pollUntil, setPollUntil] = useState(() => Date.now() + GATE_POLL_LIMIT_MS);
  const gate = useGate(institution, bot, canMeasure, pollUntil);
  return (
    <>
      {canMeasure ? (
        <GateSection institution={institution} bot={bot} gate={gate} pollUntil={pollUntil} onWatch={() => setPollUntil(Date.now() + GATE_POLL_LIMIT_MS)} />
      ) : null}
      <PublishSection institution={institution} bot={bot} governing={gate.data?.governing} onChanged={onChanged} />
    </>
  );
}

function PublishSection({
  institution,
  bot,
  governing,
  onChanged,
}: {
  institution: Institution;
  bot: Bot;
  governing: GateRun | null | undefined; // undefined: not known yet
  onChanged: () => void;
}) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const isOwner = institution.role === "owner";
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const history = useQuery({
    queryKey: ["botStatus", institution.id, bot.id],
    queryFn: ({ signal }) => api.get(`${botPath(institution.id, bot.id)}/status-changes`, statusChangesSchema, signal),
  });
  const action: "publish" | "pause" = bot.status === "published" ? "pause" : "publish";
  const mode = action === "pause" ? "pause" : governing === undefined ? "unknown" : publishMode(governing);
  const reasonNeeded = mode !== "publish";
  const change = useMutation({
    mutationFn: (body: { reason?: string; override_run_id?: string }) => run(() => api.post(`${botPath(institution.id, bot.id)}/${action}`, botSchema, body)),
    onSuccess: (saved) => {
      client.setQueryData(["bot", institution.id, bot.id], saved);
      void client.invalidateQueries({ queryKey: ["bots", institution.id] });
      void client.invalidateQueries({ queryKey: ["botStatus", institution.id, bot.id] });
      setReason("");
      onChanged();
      setNotice(saved.status === "published" ? t.publishedNotice : t.pausedNotice);
    },
    // A refused publish may mean the result changed meanwhile: read it again.
    onError: () => void client.invalidateQueries({ queryKey: gateKey(institution.id, bot.id) }),
  });
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (change.isPending) return;
    setNotice(null);
    if (!reasonNeeded && reason.trim() === "") {
      setError(null);
      change.mutate({});
      return;
    }
    const parsed = reasonFormSchema.safeParse({ reason });
    if (!parsed.success) {
      setError(fieldErrors(parsed.error, t).reason ?? t.unexpectedError);
      return;
    }
    setError(null);
    // The run on this screen: the server refuses the override if another result counts by now.
    change.mutate(mode === "override" && governing ? { ...parsed.data, override_run_id: governing.id } : parsed.data);
  };
  const cancelled = change.error instanceof ApiError && change.error.code === "step_up_cancelled";

  return (
    <section className="jb-panel-form" aria-labelledby="jb-publish-title">
      <h2 id="jb-publish-title">{t.publishTitle}</h2>
      <p>{t.publishIntro}</p>
      {bot.published_version !== null ? <p>{t.publishedVersion(bot.published_version)}</p> : null}
      <p role="status" className="jb-notice">
        {notice}
      </p>
      {isOwner ? <ErrorText error={cancelled ? null : change.error} /> : <p>{t.ownerOnlyStatus}</p>}
      {isOwner && mode === "needs_gate" ? <p>{t.publishNeedsGate}</p> : null}
      {isOwner && mode === "blocked" ? <p className="jb-warning">{t.publishBlocked}</p> : null}
      {isOwner && (mode === "publish" || mode === "override" || mode === "pause") ? (
        <form onSubmit={submit} noValidate>
          {mode === "publish" ? <p>{t.publishPassed}</p> : null}
          {mode === "override" ? <p className="jb-warning">{t.publishOverride}</p> : null}
          <TextAreaField
            label={reasonNeeded ? t.reason : t.reasonOptional}
            name="reason"
            hint={mode === "publish" ? t.reasonOptionalHint : mode === "override" ? t.overrideHint : t.reasonHint}
            rows={2}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            error={error}
          />
          <button type="submit" className={mode === "publish" ? "jb-primary" : "jb-danger"} disabled={change.isPending}>
            {mode === "publish" ? t.publish : mode === "override" ? t.publishAnyway : t.pause}
          </button>
        </form>
      ) : null}
      {dialog}
      <h3>{t.history}</h3>
      <ErrorText error={history.error} />
      {history.data && history.data.items.length === 0 ? <p>{t.noHistory}</p> : null}
      {history.data && history.data.items.length > 0 ? (
        <ul className="jb-history">
          {history.data.items.map((item) => (
            <li key={`${item.created_at}-${item.status}`}>
              <strong>{t.historyEntry(t.botStatus[item.status], item.content_version)}</strong> · <time dateTime={item.created_at}>{when(item.created_at)}</time>
              {item.gate ? ` · ${t.gateHistory[item.gate]}` : null}
              {item.reason ? <p>{item.reason}</p> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function DeleteSection({ institution, bot, onDeleted }: { institution: Institution; bot: Bot; onDeleted: () => void }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [typed, setTyped] = useState("");
  const remove = useMutation({
    mutationFn: () => run(() => api.send(`${botPath(institution.id, bot.id)}/delete`, { confirm_name: typed })),
    onSuccess: async () => {
      client.removeQueries({ queryKey: ["bot", institution.id, bot.id] });
      await client.invalidateQueries({ queryKey: ["bots", institution.id] });
      onDeleted();
    },
  });
  // API-061: no browser confirm(); the name typed in full is the confirmation.
  const matches = typed.trim() === bot.name;
  const cancelled = remove.error instanceof ApiError && remove.error.code === "step_up_cancelled";
  return (
    <section className="jb-panel-form jb-danger-zone" aria-labelledby="jb-delete-title">
      <h2 id="jb-delete-title">{t.deleteTitle}</h2>
      <p>{t.deleteIntro}</p>
      <ErrorText error={cancelled ? null : remove.error} />
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (matches && !remove.isPending) remove.mutate();
        }}
        noValidate
      >
        <Field label={t.confirmName} name="confirm_name" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        <button type="submit" className="jb-danger" disabled={!matches || remove.isPending}>
          {t.deleteBot}
        </button>
      </form>
      {dialog}
    </section>
  );
}

