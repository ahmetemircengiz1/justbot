import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { type Institution } from "../api/schemas";
import {
  formatExample,
  formatProblem,
  grantFormSchema,
  grantSchema,
  grantsSchema,
  settingsChangeSchema,
  settingsFormSchema,
  settingsPatch,
  settingsSchema,
  supportScopeSchema,
  type Grant,
  type InstitutionSettings,
  type SupportScope,
} from "../api/settings";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import { href, type Route } from "../router";

const PAGE = 100;

/** A cancelled step-up dialog is not an error to show. */
function shown(error: unknown): unknown {
  return error instanceof ApiError && error.code === "step_up_cancelled" ? null : error;
}

/** The institution's own settings and support access (Spec 05 section 6.1, SEC-030, SEC-050,
 * SEC-132). Owners only: the server decides; for other roles the screen says so without asking. */
export function Settings({ institution, navigate }: { institution: Institution; navigate: (route: Route) => void }) {
  const { t } = usePanel();
  return (
    <section aria-labelledby="jb-settings-title">
      <h1 id="jb-settings-title">{t.institutionSettings}</h1>
      {institution.role === "owner" ? (
        <>
          <p>{t.settingsIntro}</p>
          <SettingsForm institution={institution} />
          <section className="jb-panel-form" aria-labelledby="jb-privacy-title">
            <h2 id="jb-privacy-title">{t.privacyNoticeTitle}</h2>
            <p>{t.privacyNoticeIntro}</p>
            <a
              href={href({ name: "widgets", institutionId: institution.id })}
              onClick={(event) => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                navigate({ name: "widgets", institutionId: institution.id });
              }}
            >
              {t.widgets}
            </a>
          </section>
          <SupportAccess institution={institution} />
        </>
      ) : (
        <p>{t.ownersOnly}</p>
      )}
    </section>
  );
}

function SettingsForm({ institution }: { institution: Institution }) {
  const { api, t } = usePanel();
  const path = `/institutions/${institution.id}/settings`;
  const current = useQuery({ queryKey: ["settings", institution.id], queryFn: ({ signal }) => api.get(path, settingsSchema, signal) });
  // Held here: the fields below start again from the stored values after a save, the notice stays.
  const [notice, setNotice] = useState<string | null>(null);
  if (current.error) return <ErrorText error={current.error} />;
  if (!current.data) return <p role="status">{t.loading}</p>;
  // Keyed by the stored values: a saved change starts the form again from them.
  return <SettingsFields key={JSON.stringify(current.data)} institution={institution} current={current.data} notice={notice} setNotice={setNotice} />;
}

function SettingsFields({
  institution,
  current,
  notice,
  setNotice,
}: {
  institution: Institution;
  current: InstitutionSettings;
  notice: string | null;
  setNotice: (notice: string | null) => void;
}) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [format, setFormat] = useState(current.student_number_format ?? "");
  const [days, setDays] = useState(String(current.conversation_retention_days));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: (body: ReturnType<typeof settingsPatch>) =>
      run(() => api.patch(`/institutions/${institution.id}/settings`, settingsChangeSchema, body)),
    onSuccess: (changed) => {
      const { conversations_capped: capped, ...stored } = changed;
      setNotice(capped > 0 ? `${t.settingsSaved} ${t.conversationsCapped(capped)}` : t.settingsSaved);
      client.setQueryData(["settings", institution.id], stored);
    },
  });
  const parsedDays = /^\d{1,3}$/.test(days.trim()) ? Number(days.trim()) : Number.NaN;
  const shorter = Number.isInteger(parsedDays) && parsedDays < current.conversation_retention_days;
  const example = format.trim() && formatProblem(format) === null ? formatExample(format) : null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (save.isPending) return;
    setNotice(null);
    const parsed = settingsFormSchema(current.max_retention_days).safeParse({ student_number_format: format, conversation_retention_days: parsedDays });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (!parsed.success) return;
    const patch = settingsPatch(current, parsed.data);
    if (Object.keys(patch).length === 0) {
      setNotice(t.nothingChanged);
      return;
    }
    save.mutate(patch);
  };
  // The step-up dialog holds a form of its own: it sits beside this form, never inside it (a
  // nested form submits the page in a real browser).
  return (
    <>
      <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-settings-form-title">
        <h2 id="jb-settings-form-title">{t.privacySettings}</h2>
        <p role="status" className="jb-notice">
          {notice}
        </p>
        <ErrorText error={shown(save.error)} />
        <Field
          label={t.studentNumberFormat}
          name="student_number_format"
          value={format}
          onChange={(e) => setFormat(e.target.value)}
          hint={example ? `${t.studentNumberFormatHint} ${t.formatExample(example)}` : t.studentNumberFormatHint}
          error={errors.student_number_format}
          autoComplete="off"
          spellCheck={false}
        />
        <Field
          label={t.retentionDays}
          name="conversation_retention_days"
          type="number"
          inputMode="numeric"
          min={1}
          max={current.max_retention_days}
          value={days}
          onChange={(e) => setDays(e.target.value)}
          hint={shorter ? `${t.retentionHint(current.max_retention_days)} ${t.retentionShorterWarning}` : t.retentionHint(current.max_retention_days)}
          error={errors.conversation_retention_days}
        />
        <button type="submit" className="jb-primary" disabled={save.isPending}>
          {t.save}
        </button>
      </form>
      {dialog}
    </>
  );
}

function SupportAccess({ institution }: { institution: Institution }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const base = `/institutions/${institution.id}/support-grants`;
  const [email, setEmail] = useState("");
  const [scope, setScope] = useState<SupportScope>("metadata");
  const [hours, setHours] = useState("24");
  const [reason, setReason] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const scopeId = useId();
  const list = useInfiniteQuery({
    queryKey: ["support-grants", institution.id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const query = new URLSearchParams({ limit: String(PAGE) });
      if (pageParam) query.set("cursor", pageParam);
      return api.get(`${base}?${query.toString()}`, grantsSchema, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
  });
  const grant = useMutation({
    mutationFn: (body: { staff_email: string; scope: SupportScope; hours: number; reason: string }) =>
      run(() => api.post(base, grantSchema, body)),
    onSuccess: async (made) => {
      setEmail("");
      setReason("");
      setNotice(t.grantMade(made.staff_email ?? "", t.supportScopes[made.scope]));
      await client.invalidateQueries({ queryKey: ["support-grants", institution.id] });
    },
  });
  const revoke = useMutation({
    mutationFn: (g: Grant) => api.send(`${base}/${g.id}/revoke`),
    onSuccess: async () => {
      setNotice(t.grantRevoked);
      await client.invalidateQueries({ queryKey: ["support-grants", institution.id] });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (grant.isPending) return;
    setNotice(null);
    const parsed = grantFormSchema.safeParse({
      staff_email: email,
      scope,
      hours: /^\d{1,3}$/.test(hours.trim()) ? Number(hours.trim()) : Number.NaN,
      reason,
    });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (parsed.success) grant.mutate(parsed.data);
  };
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <section className="jb-panel-form" aria-labelledby="jb-support-title">
      <h2 id="jb-support-title">{t.supportAccess}</h2>
      <p>{t.supportIntro}</p>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={list.error ?? revoke.error} />
      {list.isSuccess && items.length === 0 ? <p>{t.noGrants}</p> : null}
      {items.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.staffEmail}</th>
                <th scope="col">{t.supportScope}</th>
                <th scope="col">{t.grantReason}</th>
                <th scope="col">{t.grantUntil}</th>
                <th scope="col">{t.grantState}</th>
                <th scope="col">
                  <span className="jb-visually-hidden">{t.revokeGrant}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((g) => (
                <tr key={g.id}>
                  <td>{g.staff_email ?? t.auditUnknownActor}</td>
                  <td>{t.supportScopes[g.scope]}</td>
                  <td className="jb-audit-meta">{g.reason}</td>
                  <td>{when(g.expires_at)}</td>
                  <td>{g.active ? t.grantActive : g.revoked_at ? t.grantRevokedState : t.grantExpired}</td>
                  <td>
                    {g.active ? (
                      <button
                        type="button"
                        className="jb-secondary"
                        disabled={revoke.isPending}
                        aria-label={t.revokeGrantFor(g.staff_email ?? "")}
                        onClick={() => {
                          setNotice(null);
                          revoke.mutate(g);
                        }}
                      >
                        {t.revokeGrant}
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {list.hasNextPage ? (
        <button type="button" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
      <form onSubmit={submit} noValidate aria-labelledby="jb-grant-title">
        <h3 id="jb-grant-title">{t.newGrant}</h3>
        <ErrorText error={shown(grant.error)} />
        <Field label={t.staffEmail} name="staff_email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} error={errors.staff_email} autoComplete="off" />
        <div className="jb-field">
          <label htmlFor={scopeId}>{t.supportScope}</label>
          <select id={scopeId} value={scope} onChange={(event) => setScope(supportScopeSchema.parse(event.target.value))}>
            {supportScopeSchema.options.map((s) => (
              <option key={s} value={s}>
                {t.supportScopes[s]}
              </option>
            ))}
          </select>
        </div>
        <Field label={t.grantHours} name="hours" type="number" inputMode="numeric" min={1} max={72} value={hours} onChange={(e) => setHours(e.target.value)} error={errors.hours} />
        <TextAreaField label={t.grantReason} name="reason" value={reason} onChange={(e) => setReason(e.target.value)} error={errors.reason} hint={t.grantReasonHint} />
        <button type="submit" className="jb-primary" disabled={grant.isPending}>
          {t.grantAccess}
        </button>
      </form>
      {dialog}
    </section>
  );
}
