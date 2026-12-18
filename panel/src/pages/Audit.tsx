import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { ApiError } from "../api/client";
import {
  AUDIT_CATEGORIES,
  auditFilterFields,
  auditPageSchema,
  auditQuery,
  auditRangeReversed,
  membersSchema,
  type AuditCategory,
  type AuditEntry,
  type AuditFilters,
  type Institution,
} from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import { saveDownload } from "../lib/download";
import { membersPath } from "./Members";

const PAGE = 50;
const NO_FILTERS: AuditFilters = { category: "", actor: "", since: "", until: "" };

/** Metadata as one line of text (rendered as text, never as markup). */
export function metadataLine(metadata: Record<string, unknown>): string {
  return Object.keys(metadata)
    .sort()
    .map((key) => {
      const value = metadata[key];
      return `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`;
    })
    .join(", ");
}

/** The action's name in the panel's words; an action the panel does not know shows as recorded. */
export function actionLabel(action: string, labels: Readonly<Record<string, string>>): string {
  return Object.hasOwn(labels, action) ? (labels[action] ?? action) : action;
}

function isCategory(value: string): value is AuditCategory {
  return (AUDIT_CATEGORIES as readonly string[]).includes(value);
}

/** The institution's audit log: filtered, paged, exported (ARC-030, API-006, Spec 05 section 6.1).
 * Owners only; the export asks for a fresh code (SEC-045) and is itself recorded. */
export function Audit({ institution }: { institution: Institution }) {
  const { t } = usePanel();
  return (
    <section aria-labelledby="jb-audit-title">
      <h1 id="jb-audit-title">{t.auditLog}</h1>
      {institution.role === "owner" ? <AuditLog institution={institution} /> : <p>{t.ownersOnly}</p>}
    </section>
  );
}

function AuditLog({ institution }: { institution: Institution }) {
  const { api, t, lang } = usePanel();
  const [filters, setFilters] = useState<AuditFilters>(NO_FILTERS);
  const reversed = auditRangeReversed(filters);
  const base = membersPath(institution.id);
  // Actor ids are member ids: the list names them by e-mail.
  const members = useQuery({
    queryKey: ["member-names", institution.id],
    queryFn: ({ signal }) => api.get(`${base}/members?limit=100`, membersSchema, signal),
  });
  const names = new Map((members.data?.items ?? []).map((m) => [m.id, m.email]));
  const list = useInfiniteQuery({
    queryKey: ["audit", institution.id, filters],
    enabled: !reversed,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => api.get(`${base}/audit?${auditQuery(filters, pageParam, PAGE)}`, auditPageSchema, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const ids = { category: useId(), actor: useId(), since: useId(), until: useId(), range: useId() };
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const items = reversed ? [] : (list.data?.pages.flatMap((page) => page.items) ?? []);
  const actorName = (entry: AuditEntry) => {
    if (entry.actor_type === "system") return t.auditSystem;
    const name = entry.actor_id ? names.get(entry.actor_id) : undefined;
    return name ?? entry.actor_id ?? t.auditUnknownActor;
  };

  return (
    <>
      <p>{t.auditIntro}</p>
      <fieldset className="jb-filters">
        <legend>{t.filters}</legend>
        <label htmlFor={ids.category}>{t.auditCategory}</label>
        <select
          id={ids.category}
          value={filters.category}
          onChange={(event) => setFilters({ ...filters, category: isCategory(event.target.value) ? event.target.value : "" })}
        >
          <option value="">{t.auditAllCategories}</option>
          {AUDIT_CATEGORIES.map((c) => (
            <option key={c} value={c}>
              {t.auditCategories[c]}
            </option>
          ))}
        </select>
        <label htmlFor={ids.actor}>{t.auditActor}</label>
        <select id={ids.actor} value={filters.actor} onChange={(event) => setFilters({ ...filters, actor: event.target.value })}>
          <option value="">{t.auditAllActors}</option>
          {(members.data?.items ?? []).map((m) => (
            <option key={m.id} value={m.id}>
              {m.email}
            </option>
          ))}
        </select>
        <label htmlFor={ids.since}>{t.auditSince}</label>
        <input
          id={ids.since}
          type="date"
          value={filters.since}
          aria-invalid={reversed || undefined}
          aria-describedby={reversed ? ids.range : undefined}
          onChange={(event) => setFilters({ ...filters, since: event.target.value })}
        />
        <label htmlFor={ids.until}>{t.auditUntil}</label>
        <input
          id={ids.until}
          type="date"
          value={filters.until}
          aria-invalid={reversed || undefined}
          aria-describedby={reversed ? ids.range : undefined}
          onChange={(event) => setFilters({ ...filters, until: event.target.value })}
        />
      </fieldset>
      {reversed ? (
        <p className="jb-field-error" id={ids.range} role="alert">
          {t.auditRangeReversed}
        </p>
      ) : null}
      <ErrorText error={members.error ?? list.error} />
      {!reversed && list.isPending ? <p role="status">{t.loading}</p> : null}
      {!reversed && list.isSuccess && items.length === 0 ? <p>{t.auditEmpty}</p> : null}
      {items.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.auditWhen}</th>
                <th scope="col">{t.auditActor}</th>
                <th scope="col">{t.auditAction}</th>
                <th scope="col">{t.auditTarget}</th>
                <th scope="col">{t.auditDetails}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((entry) => (
                <tr key={entry.chain_index}>
                  <td>
                    <time dateTime={entry.created_at}>{when(entry.created_at)}</time>
                  </td>
                  <td>{actorName(entry)}</td>
                  <td>{actionLabel(entry.action, t.auditActions)}</td>
                  <td>{entry.target ? <code>{entry.target}</code> : null}</td>
                  <td className="jb-audit-meta">{metadataLine(entry.metadata)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {!reversed && list.hasNextPage ? (
        <button type="button" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
      <Export institution={institution} filters={filters} disabled={reversed} />
    </>
  );
}

function Export({ institution, filters, disabled }: { institution: Institution; filters: AuditFilters; disabled: boolean }) {
  const { api, t } = usePanel();
  const [run, dialog] = useStepUp();
  const [format, setFormat] = useState<"csv" | "jsonl">("csv");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const formatId = useId();
  const save = async () => {
    if (busy || disabled) return;
    setBusy(true);
    setFailure(null);
    setNotice(null);
    try {
      const body = { format, ...auditFilterFields(filters) };
      const download = await run(() => api.postBlob(`${membersPath(institution.id)}/audit/export`, body));
      saveDownload(download, `audit.${format}`);
      setNotice(t.auditExported);
    } catch (error) {
      if (!(error instanceof ApiError && error.code === "step_up_cancelled")) setFailure(error);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="jb-panel-form" aria-labelledby="jb-audit-export-title">
      <h2 id="jb-audit-export-title">{t.auditExport}</h2>
      <p>{t.auditExportIntro}</p>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={failure} />
      <div className="jb-field">
        <label htmlFor={formatId}>{t.auditFormat}</label>
        <select id={formatId} value={format} onChange={(event) => setFormat(event.target.value === "jsonl" ? "jsonl" : "csv")}>
          <option value="csv">CSV</option>
          <option value="jsonl">JSON Lines</option>
        </select>
      </div>
      <button type="button" className="jb-primary" disabled={busy || disabled} aria-busy={busy} onClick={() => void save()}>
        {t.auditExportButton}
      </button>
      {dialog}
    </section>
  );
}
