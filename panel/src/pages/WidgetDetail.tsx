import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import {
  contrastOnWhite,
  embedSchema,
  originLines,
  widgetFormSchema,
  widgetKeySchema,
  widgetSchema,
  MAX_WIDGET_BOTS,
  type Bot,
  type Embed,
  type Institution,
  type Widget,
} from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { QrCode } from "../components/QrCode";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import { embedSnippet } from "../lib/embed";
import type { Route } from "../router";
import { botsQuery } from "./Bots";
import { linkTo } from "./Sources";
import { freshKeyQuery, widgetsPath } from "./Widgets";

type Nav = (route: Route) => void;

function widgetPath(institutionId: string, widgetId: string): string {
  return `${widgetsPath(institutionId)}/${widgetId}`;
}

/** Widget detail (Spec 05 section 6.1): settings, bots and their order, theme preview, embed code,
 * direct link and QR, key rotation (step-up) and deletion. Viewers read; the server decides. */
export function WidgetDetail({ institution, widgetId, navigate }: { institution: Institution; widgetId: string; navigate: Nav }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const canEdit = institution.role !== "viewer";
  const [saved, setSaved] = useState(false);
  // A key made a moment ago (create or rotation) is shown once, then forgotten (SEC-090).
  const [freshKey, setFreshKey] = useState<string | null>(() => client.getQueryData<string>(freshKeyQuery(institution.id, widgetId)) ?? null);
  useEffect(() => {
    client.removeQueries({ queryKey: freshKeyQuery(institution.id, widgetId) });
  }, [client, institution.id, widgetId]);
  const widget = useQuery({
    queryKey: ["widget", institution.id, widgetId],
    queryFn: ({ signal }) => api.get(widgetPath(institution.id, widgetId), widgetSchema, signal),
  });
  const bots = useQuery(botsQuery(api, institution.id));
  const back = linkTo({ name: "widgets", institutionId: institution.id }, navigate, t.backToWidgets);

  if (widget.error instanceof ApiError && widget.error.status === 404) {
    return (
      <section>
        <h1>{t.notFound}</h1>
        {back}
      </section>
    );
  }
  if (!widget.data) {
    return (
      <section>
        <ErrorText error={widget.error} />
        {widget.error ? null : <p role="status">{t.loading}</p>}
        {back}
      </section>
    );
  }
  return (
    <section aria-labelledby="jb-widget-title">
      <p>{back}</p>
      <h1 id="jb-widget-title">{widget.data.name}</h1>
      <p>
        {t.widgetStatusLabel}: <span className={`jb-status jb-status-${widget.data.status}`}>{t.widgetStatus[widget.data.status]}</span>
      </p>
      {freshKey ? <KeyReveal keyValue={freshKey} /> : null}
      <p role="status" className="jb-notice">
        {saved ? t.saved : null}
      </p>
      <SettingsForm
        key={settingsKey(widget.data)}
        institution={institution}
        widget={widget.data}
        bots={bots.data?.items ?? null}
        botsError={bots.error}
        canEdit={canEdit}
        onEdit={() => setSaved(false)}
        onSaved={() => setSaved(true)}
      />
      {canEdit ? <EmbedSection institution={institution} widget={widget.data} freshKey={freshKey} /> : null}
      {canEdit ? <RotateSection institution={institution} widget={widget.data} onRotated={setFreshKey} /> : null}
      {canEdit ? (
        <DeleteSection institution={institution} widget={widget.data} onDeleted={() => navigate({ name: "widgets", institutionId: institution.id })} />
      ) : null}
    </section>
  );
}

/** The form restarts only when a setting it edits changes on the server (a save here or a
 * member's elsewhere); a key rotation, which touches only the key, keeps a draft. */
function settingsKey(w: Widget): string {
  return JSON.stringify([w.name, w.allowed_origins, w.theme, w.usage_limit, w.privacy_url, w.direct_access, w.status, w.bot_ids]);
}

function CopyButton({ text }: { text: string }) {
  const { t } = usePanel();
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  return (
    <>
      <button
        type="button"
        onClick={() => {
          const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
          if (!clipboard) {
            setState("failed");
            return;
          }
          clipboard.writeText(text).then(
            () => setState("copied"),
            () => setState("failed"),
          );
        }}
      >
        {t.copy}
      </button>
      <span role="status" className="jb-hint">
        {state === "copied" ? t.copied : state === "failed" ? t.copyFailed : null}
      </span>
    </>
  );
}

function KeyReveal({ keyValue }: { keyValue: string }) {
  const { t } = usePanel();
  const id = useId();
  return (
    <section className="jb-panel-form jb-key" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>{t.keyTitle}</h2>
      <p className="jb-warning">{t.keyOnce}</p>
      <p>
        <span id={`${id}-label`}>{t.keyLabel}</span>: <code aria-labelledby={`${id}-label`}>{keyValue}</code>
      </p>
      <CopyButton text={keyValue} />
    </section>
  );
}

function toText(n: number | null): string {
  return n === null ? "" : String(n);
}
/** Empty is "the platform default"; anything but digits is an error, never a silent default. */
function toNumber(v: string): number | null {
  const trimmed = v.trim();
  if (trimmed === "") return null;
  return /^[0-9]+$/.test(trimmed) ? Number(trimmed) : Number.NaN;
}

function SettingsForm({
  institution,
  widget,
  bots,
  botsError,
  canEdit,
  onEdit,
  onSaved,
}: {
  institution: Institution;
  widget: Widget;
  bots: Bot[] | null;
  botsError: unknown;
  canEdit: boolean;
  onEdit: () => void;
  onSaved: () => void;
}) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [name, setName] = useState(widget.name);
  const [origins, setOrigins] = useState(widget.allowed_origins.join("\n"));
  const [color, setColor] = useState(widget.theme.primary_color);
  const [position, setPosition] = useState(widget.theme.position);
  const [language, setLanguage] = useState(widget.theme.default_language);
  const [allowance, setAllowance] = useState(toText(widget.usage_limit.question_allowance));
  const [hours, setHours] = useState(toText(widget.usage_limit.question_window_hours));
  const [privacy, setPrivacy] = useState(widget.privacy_url);
  const [direct, setDirect] = useState(widget.direct_access);
  const [status, setStatus] = useState(widget.status);
  const [chosen, setChosen] = useState<string[]>(widget.bot_ids);
  const [adding, setAdding] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const edit = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    onEdit();
  };
  const save = useMutation({
    mutationFn: (body: unknown) => api.patch(widgetPath(institution.id, widget.id), widgetSchema, body),
    onSuccess: async (updated) => {
      client.setQueryData(["widget", institution.id, widget.id], updated);
      await client.invalidateQueries({ queryKey: ["widgets", institution.id] });
      await client.invalidateQueries({ queryKey: ["widget-embed", institution.id, widget.id] });
      onSaved();
    },
  });
  // Until the institution's bots are here, a chosen bot is "loading", never "deleted".
  const byId = new Map((bots ?? []).map((b) => [b.id, b]));
  const addable = (bots ?? []).filter((b) => !chosen.includes(b.id));
  const ratio = contrastOnWhite(color);
  const move = (index: number, by: -1 | 1) =>
    edit(setChosen)(
      chosen.map((id, i) => (i === index ? chosen[index + by] : i === index + by ? chosen[index] : id) ?? id),
    );

  const allowanceEdited = allowance.trim() !== toText(widget.usage_limit.question_allowance);
  const hoursEdited = hours.trim() !== toText(widget.usage_limit.question_window_hours);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (save.isPending) return;
    const parsed = widgetFormSchema({ allowance: widget.usage_limit.max_question_allowance, hours: widget.usage_limit.max_question_window_hours }).safeParse({
      name,
      allowed_origins: originLines(origins),
      primary_color: color,
      position,
      default_language: language,
      // A limit is checked and sent only when edited: the server clamps a stored value over a
      // lowered cap by itself, and sending it back unchanged would block every other change.
      question_allowance: allowanceEdited ? toNumber(allowance) : null,
      question_window_hours: hoursEdited ? toNumber(hours) : null,
      privacy_url: privacy,
      direct_access: direct,
      status,
      bot_ids: chosen,
    });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (!parsed.success) return;
    const f = parsed.data;
    // Only what changed goes: a save never writes back a field another member changed meanwhile.
    const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
    const theme = {
      ...(f.primary_color !== widget.theme.primary_color ? { primary_color: f.primary_color } : {}),
      ...(f.position !== widget.theme.position ? { position: f.position } : {}),
      ...(f.default_language !== widget.theme.default_language ? { default_language: f.default_language } : {}),
    };
    save.mutate({
      ...(f.name !== widget.name ? { name: f.name } : {}),
      ...(!same(f.allowed_origins, widget.allowed_origins) ? { allowed_origins: f.allowed_origins } : {}),
      ...(Object.keys(theme).length > 0 ? { theme } : {}),
      ...(allowanceEdited || hoursEdited
        ? {
            usage_limit: {
              ...(allowanceEdited ? { question_allowance: f.question_allowance } : {}),
              ...(hoursEdited ? { question_window_hours: f.question_window_hours } : {}),
            },
          }
        : {}),
      ...(f.privacy_url !== widget.privacy_url ? { privacy_url: f.privacy_url } : {}),
      ...(f.direct_access !== widget.direct_access ? { direct_access: f.direct_access } : {}),
      ...(f.status !== widget.status ? { status: f.status } : {}),
      ...(!same(f.bot_ids, widget.bot_ids) ? { bot_ids: f.bot_ids } : {}),
    });
  };

  return (
    <form className="jb-panel-form jb-wide" onSubmit={submit} noValidate aria-labelledby="jb-widget-settings">
      <h2 id="jb-widget-settings">{t.widgetSettings}</h2>
      <ErrorText error={save.error} />
      <fieldset disabled={!canEdit} className="jb-plain">
        <Field label={t.name} name="name" value={name} onChange={(e) => edit(setName)(e.target.value)} error={errors.name} required />
        <TextAreaField
          label={t.allowedOrigins}
          name="allowed_origins"
          rows={3}
          hint={t.allowedOriginsHint}
          value={origins}
          onChange={(e) => edit(setOrigins)(e.target.value)}
          error={errors.allowed_origins}
        />

        <h3>{t.widgetBots}</h3>
        <p className="jb-hint">{t.widgetBotsIntro}</p>
        {errors.bot_ids ? <p className="jb-field-error">{errors.bot_ids}</p> : null}
        <ErrorText error={botsError} />
        {chosen.length === 0 ? <p>{t.noWidgetBots}</p> : null}
        {chosen.length > 0 ? (
          <ol className="jb-bot-order">
            {chosen.map((id, index) => {
              const bot = byId.get(id);
              const label = bot?.name ?? (bots === null ? (botsError ? id : t.loading) : t.unknownBot);
              return (
                <li key={id}>
                  <span>
                    {label}
                    {bot && bot.status !== "published" ? <span className="jb-hint"> · {t.notPublishedYet}</span> : null}
                  </span>
                  {canEdit ? (
                    <span className="jb-row-actions">
                      <button type="button" aria-label={t.moveUp(label)} disabled={index === 0} onClick={() => move(index, -1)}>
                        ↑
                      </button>
                      <button type="button" aria-label={t.moveDown(label)} disabled={index === chosen.length - 1} onClick={() => move(index, 1)}>
                        ↓
                      </button>
                      <button type="button" aria-label={t.removeBot(label)} onClick={() => edit(setChosen)(chosen.filter((x) => x !== id))}>
                        ✕
                      </button>
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ol>
        ) : null}
        {canEdit && addable.length > 0 && chosen.length < MAX_WIDGET_BOTS ? (
          <div className="jb-field jb-inline">
            <label htmlFor="jb-add-bot">{t.addBot}</label>
            <select id="jb-add-bot" value={adding} onChange={(e) => setAdding(e.target.value)}>
              <option value="">—</option>
              {addable.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={adding === ""}
              onClick={() => {
                edit(setChosen)([...chosen, adding]);
                setAdding("");
              }}
            >
              {t.addBotButton}
            </button>
          </div>
        ) : null}

        <h3>{t.preview}</h3>
        <div className="jb-theme">
          <div>
            <Field
              label={t.primaryColor}
              name="primary_color"
              value={color}
              onChange={(e) => edit(setColor)(e.target.value)}
              error={errors.primary_color}
              hint={t.contrastRatio(ratio.toFixed(2))}
              spellCheck={false}
            />
            <div className="jb-field">
              <label htmlFor="jb-color-picker">{t.colorPicker}</label>
              <input
                id="jb-color-picker"
                type="color"
                value={/^#[0-9A-Fa-f]{6}$/.test(color) ? color.toLowerCase() : "#000000"}
                onChange={(e) => edit(setColor)(e.target.value.toUpperCase())}
              />
            </div>
            <div className="jb-field">
              <label htmlFor="jb-position">{t.position}</label>
              <select id="jb-position" value={position} onChange={(e) => edit(setPosition)(e.target.value as "right" | "left")}>
                <option value="right">{t.positionName.right}</option>
                <option value="left">{t.positionName.left}</option>
              </select>
            </div>
            <div className="jb-field">
              <label htmlFor="jb-default-language">{t.defaultLanguage}</label>
              <select id="jb-default-language" value={language} onChange={(e) => edit(setLanguage)(e.target.value as "tr" | "en")}>
                <option value="tr">{t.langName.tr}</option>
                <option value="en">{t.langName.en}</option>
              </select>
            </div>
          </div>
          {/* A sketch of the page corner the button sits in: its color, its side, its label. */}
          <div className={`jb-preview jb-preview-${position}`} aria-hidden="true">
            <span className="jb-preview-button" style={{ background: /^#[0-9A-Fa-f]{6}$/.test(color) ? color : undefined }}>
              {t.previewButton}
            </span>
          </div>
        </div>

        <h3>{t.questionAllowance}</h3>
        <Field
          label={t.questionAllowance}
          name="question_allowance"
          inputMode="numeric"
          hint={t.questionAllowanceHint(widget.usage_limit.max_question_allowance)}
          value={allowance}
          onChange={(e) => edit(setAllowance)(e.target.value)}
          error={errors.question_allowance}
        />
        <Field
          label={t.questionWindow}
          name="question_window_hours"
          inputMode="numeric"
          hint={t.questionWindowHint(widget.usage_limit.max_question_window_hours)}
          value={hours}
          onChange={(e) => edit(setHours)(e.target.value)}
          error={errors.question_window_hours}
        />
        <Field
          label={t.privacyUrl}
          name="privacy_url"
          type="url"
          hint={t.privacyUrlHint}
          value={privacy}
          onChange={(e) => edit(setPrivacy)(e.target.value)}
          error={errors.privacy_url}
        />
        <div className="jb-check">
          <input id="jb-direct-access" type="checkbox" checked={direct} onChange={(e) => edit(setDirect)(e.target.checked)} />
          <label htmlFor="jb-direct-access">{t.directAccess}</label>
        </div>
        <div className="jb-field">
          <label htmlFor="jb-widget-status">{t.widgetStatusField}</label>
          <select id="jb-widget-status" value={status} onChange={(e) => edit(setStatus)(e.target.value as "active" | "disabled")}>
            <option value="active">{t.widgetStatus.active}</option>
            <option value="disabled">{t.widgetStatus.disabled}</option>
          </select>
        </div>
        <p>
          {t.humanCheck}: {t.humanCheckMode[widget.human_check_mode]} <span className="jb-hint">({t.humanCheckHint})</span>
        </p>
      </fieldset>
      {canEdit ? (
        <button type="submit" className="jb-primary" disabled={save.isPending}>
          {t.save}
        </button>
      ) : null}
    </form>
  );
}

function EmbedSection({ institution, widget, freshKey }: { institution: Institution; widget: Widget; freshKey: string | null }) {
  const { api, t } = usePanel();
  const embed = useQuery({
    queryKey: ["widget-embed", institution.id, widget.id],
    queryFn: ({ signal }) => api.get(`${widgetPath(institution.id, widget.id)}/embed`, embedSchema, signal),
  });
  return (
    <section className="jb-panel-form jb-wide" aria-labelledby="jb-embed-title">
      <h2 id="jb-embed-title">{t.embedTitle}</h2>
      <ErrorText error={embed.error} />
      {embed.data ? <EmbedBody embed={embed.data} freshKey={freshKey} /> : embed.error ? null : <p role="status">{t.loading}</p>}
    </section>
  );
}

function EmbedBody({ embed, freshKey }: { embed: Embed; freshKey: string | null }) {
  const { t } = usePanel();
  // Without the key at hand the snippet carries an obvious placeholder and cannot be copied: the
  // plain key is never stored, and a snippet with a made-up key would fail on the site.
  const key = freshKey ?? t.keyPlaceholder;
  return (
    <>
      {embed.loader ? (
        <>
          <p>{t.embedIntro}</p>
          {freshKey ? null : <p className="jb-warning">{t.keyPlaceholderNote}</p>}
          <TextAreaField label={t.snippetLabel} name="snippet" rows={5} readOnly value={embedSnippet(embed.loader, embed.widget_id, key)} className="jb-code" />
          {freshKey ? <CopyButton text={embedSnippet(embed.loader, embed.widget_id, key)} /> : null}
        </>
      ) : (
        <p className="jb-warning">{t.loaderNotReleased}</p>
      )}
      <h3>{t.directLinkTitle}</h3>
      {embed.hosted_url ? (
        <>
          <p>
            <a href={embed.hosted_url} target="_blank" rel="noopener noreferrer">
              {embed.hosted_url}
            </a>
          </p>
          <QrCode text={embed.hosted_url} label={t.qrLabel} />
        </>
      ) : (
        <p>{t.directAccessOff}</p>
      )}
    </>
  );
}

function RotateSection({ institution, widget, onRotated }: { institution: Institution; widget: Widget; onRotated: (key: string) => void }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [confirming, setConfirming] = useState(false);
  const rotate = useMutation({
    mutationFn: () => run(() => api.post(`${widgetPath(institution.id, widget.id)}/rotate-key`, widgetKeySchema, {})),
    onSuccess: async (rotated) => {
      setConfirming(false);
      onRotated(rotated.key);
      client.setQueryData(["widget", institution.id, widget.id], rotated.widget);
      await client.invalidateQueries({ queryKey: ["widget-embed", institution.id, widget.id] });
      await client.invalidateQueries({ queryKey: ["widgets", institution.id] });
    },
  });
  const cancelled = rotate.error instanceof ApiError && rotate.error.code === "step_up_cancelled";
  return (
    <section className="jb-panel-form" aria-labelledby="jb-rotate-title">
      <h2 id="jb-rotate-title">{t.rotateTitle}</h2>
      <p>
        {t.keyRotatedAt}: <time dateTime={widget.key_rotated_at}>{new Date(widget.key_rotated_at).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB")}</time>
      </p>
      <p>{t.rotateIntro}</p>
      <ErrorText error={cancelled ? null : rotate.error} />
      {confirming ? (
        <p className="jb-row-actions">
          <button type="button" className="jb-danger" disabled={rotate.isPending} onClick={() => rotate.mutate()}>
            {t.rotateConfirm}
          </button>
          <button type="button" onClick={() => setConfirming(false)}>
            {t.cancel}
          </button>
        </p>
      ) : (
        <button type="button" onClick={() => setConfirming(true)}>
          {t.rotateButton}
        </button>
      )}
      {dialog}
    </section>
  );
}

function DeleteSection({ institution, widget, onDeleted }: { institution: Institution; widget: Widget; onDeleted: () => void }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [typed, setTyped] = useState("");
  const remove = useMutation({
    mutationFn: () => api.send(`${widgetPath(institution.id, widget.id)}/delete`, { confirm_name: typed.trim() }),
    onSuccess: async () => {
      client.removeQueries({ queryKey: ["widget", institution.id, widget.id] });
      client.removeQueries({ queryKey: ["widget-embed", institution.id, widget.id] });
      await client.invalidateQueries({ queryKey: ["widgets", institution.id] });
      onDeleted();
    },
  });
  // API-061: no browser confirm(); the name typed in full is the confirmation.
  const matches = typed.trim() === widget.name.trim();
  return (
    <section className="jb-panel-form jb-danger-zone" aria-labelledby="jb-delete-widget-title">
      <h2 id="jb-delete-widget-title">{t.deleteWidgetTitle}</h2>
      <p>{t.deleteWidgetIntro}</p>
      <ErrorText error={remove.error} />
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (matches && !remove.isPending) remove.mutate();
        }}
        noValidate
      >
        <Field label={t.confirmWidgetName} name="confirm_name" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        <button type="submit" className="jb-danger" disabled={!matches || remove.isPending}>
          {t.deleteWidget}
        </button>
      </form>
    </section>
  );
}
