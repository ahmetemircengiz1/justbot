import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, Upload } from "../api/client";
import {
  botSchema,
  documentsSchema,
  jobsSchema,
  noteFormSchema,
  reviewItemSchema,
  reviewQueueSchema,
  sourceCreatedSchema,
  type Document,
  type Institution,
  type ReviewItem,
  type ReviewStatus,
  type SourceCreated,
} from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { FileUpload } from "../components/FileUpload";
import { NotePreview } from "../components/NotePreview";
import { usePanel } from "../context";
import { noteProblem } from "../lib/safeHtml";
import { href, type Route } from "../router";

const POLL_MS = 3000;
// How long a pending document version alone keeps the polling on: long enough for a job that
// ended before the jobs list was read again, short enough that a version whose job was lost
// does not poll forever.
export const GRACE_MS = 30_000;
const TERMINAL = new Set(["done", "failed"]);
// A bot's documents fit one page for the panel's purpose today; the list says when there are more.
const PAGE = 100;

type Nav = (route: Route) => void;

export function botBase(institutionId: string, botId: string): string {
  return `/institutions/${institutionId}/bots/${botId}`;
}

export function linkTo(route: Route, navigate: Nav, label: string) {
  return (
    <a
      href={href(route)}
      onClick={(event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(route);
      }}
    >
      {label}
    </a>
  );
}

/** A bot's sources (Spec 05 section 6.1): upload, notes, documents, jobs, the review queue. */
export function Sources({ institution, botId, navigate }: { institution: Institution; botId: string; navigate: Nav }) {
  const { api, t } = usePanel();
  const canEdit = institution.role !== "viewer"; // a hint only: the server decides (API-060)
  const base = botBase(institution.id, botId);
  const bot = useQuery({ queryKey: ["bot", institution.id, botId], queryFn: ({ signal }) => api.get(base, botSchema, signal) });
  const [notice, setNotice] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);

  const jobs = useQuery({
    queryKey: ["jobs", institution.id, botId],
    // The newest first: the list of the oldest 20 would never show a new job.
    queryFn: ({ signal }) => api.get(`/institutions/${institution.id}/jobs?bot_id=${botId}&limit=20&order=newest`, jobsSchema, signal),
  });
  const documents = useQuery({
    queryKey: ["documents", institution.id, botId],
    queryFn: ({ signal }) => api.get(`${base}/documents?limit=${PAGE}&order=newest`, documentsSchema, signal),
  });
  // Work is under way while a job runs, or, for a short grace after an upload or after the jobs
  // settle, while a document's latest version is still pending (its job may have ended before
  // the jobs list was read again). Both lists are polled meanwhile (the acceptance: job states
  // update).
  const [grace, setGrace] = useState(false);
  const graceTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const startGrace = useCallback(() => {
    setGrace(true);
    clearTimeout(graceTimer.current);
    graceTimer.current = setTimeout(() => setGrace(false), GRACE_MS);
  }, []);
  useEffect(() => () => clearTimeout(graceTimer.current), []);
  const jobsRunning = jobs.data?.items.some((j) => !TERMINAL.has(j.state)) ?? false;
  const documentsPending = documents.data?.items.some((d) => d.latest_version?.status === "pending") ?? false;
  const running = jobsRunning || (grace && documentsPending);
  const wasJobsRunning = useRef(false);
  useEffect(() => {
    if (wasJobsRunning.current && !jobsRunning) startGrace();
    wasJobsRunning.current = jobsRunning;
  }, [jobsRunning, startGrace]);
  const { refetch: refetchJobs } = jobs;
  const { refetch: refetchDocuments } = documents;
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => {
      void refetchJobs();
      void refetchDocuments();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [running, refetchJobs, refetchDocuments]);
  const client = useQueryClient();
  // When the work settles, read once more what it changed: the last poll may have come a beat
  // before the final state, and new flags reach the review queue.
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) {
      void client.invalidateQueries({ queryKey: ["documents", institution.id, botId] });
      void client.invalidateQueries({ queryKey: ["document", institution.id, botId] });
      void client.invalidateQueries({ queryKey: ["review", institution.id, botId] });
    }
    wasRunning.current = running;
  }, [running, client, institution.id, botId]);
  const created = (result: SourceCreated, message: string) => {
    setNotice(message);
    setWarnings(result.warnings.map((w) => w.message));
    startGrace();
    void client.invalidateQueries({ queryKey: ["jobs", institution.id, botId] });
    void client.invalidateQueries({ queryKey: ["documents", institution.id, botId] });
  };

  if (bot.error instanceof ApiError && bot.error.status === 404) {
    return (
      <section>
        <h1>{t.notFound}</h1>
        {linkTo({ name: "bots", institutionId: institution.id }, navigate, t.backToBots)}
      </section>
    );
  }
  return (
    <section aria-labelledby="jb-sources-title">
      <p>{linkTo({ name: "bot", institutionId: institution.id, botId }, navigate, t.backToBot)}</p>
      <h1 id="jb-sources-title">{bot.data ? t.sourcesOf(bot.data.name) : t.sources}</h1>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      {warnings.map((w) => (
        <p key={w} className="jb-warning">
          <strong>{t.personalDataWarning}:</strong> {w}
        </p>
      ))}
      {canEdit ? (
        <>
          <section className="jb-panel-form" aria-labelledby="jb-upload-title">
            <h2 id="jb-upload-title">{t.uploadTitle}</h2>
            <p>{t.uploadIntro}</p>
            <FileUpload
              label={t.file}
              button={t.upload}
              send={async (file) => {
                setNotice(null);
                const result = await api.post(`${base}/sources/files`, sourceCreatedSchema, new Upload(file, file.name));
                created(result, t.uploaded(result.document.title));
              }}
            />
          </section>
          <NoteForm base={base} onCreated={(result) => created(result, t.noteAdded(result.title))} />
        </>
      ) : null}
      <DocumentsTable institution={institution} botId={botId} documents={documents.data?.items} error={documents.error} more={Boolean(documents.data?.next_cursor)} navigate={navigate} onDeleted={(title) => setNotice(t.docDeleted(title))} />
      <section className="jb-panel-form" aria-labelledby="jb-jobs-title">
        <h2 id="jb-jobs-title">{t.jobsTitle}</h2>
        <ErrorText error={jobs.error} />
        {jobs.data && jobs.data.items.length === 0 ? <p>{t.noJobs}</p> : null}
        {jobs.data && jobs.data.items.length > 0 ? (
          <ul className="jb-history" aria-live="polite">
            {jobs.data.items.map((job) => {
              const title = documents.data?.items.find((d) => d.id === job.document_id)?.title;
              return (
                <li key={job.id}>
                  <strong>{t.jobState[job.state]}</strong> · {t.jobKind[job.kind]}
                  {title ? ` · ${title}` : null}
                  {job.error ? <p className={job.error.warning ? "jb-warning-text" : "jb-error-text"}>{job.error.message}</p> : null}
                </li>
              );
            })}
          </ul>
        ) : null}
      </section>
      {canEdit ? <ReviewQueue base={base} institutionId={institution.id} botId={botId} /> : null}
    </section>
  );
}

function NoteForm({ base, onCreated }: { base: string; onCreated: (result: SourceCreated) => void }) {
  const { api, t } = usePanel();
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [pinned, setPinned] = useState(false);
  const [preview, setPreview] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const add = useMutation({
    mutationFn: (payload: { title: string; body_markdown: string; pinned: boolean }) => api.post(`${base}/sources/notes`, sourceCreatedSchema, payload),
    onSuccess: (result) => {
      setTitle("");
      setBody("");
      setPinned(false);
      setPreview(false);
      onCreated(result);
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (add.isPending) return;
    const parsed = noteFormSchema.safeParse({ title, body_markdown: body, pinned });
    const next = parsed.success ? {} : fieldErrors(parsed.error, t);
    const problem = noteProblem(body);
    if (problem && !next.body_markdown) next.body_markdown = t.noteProblem[problem];
    setErrors(next);
    if (!parsed.success || problem) return;
    add.mutate(parsed.data);
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-note-title">
      <h2 id="jb-note-title">{t.noteTitle}</h2>
      <p>{t.noteIntro}</p>
      <ErrorText error={add.error} />
      <Field label={t.title} name="title" value={title} onChange={(e) => setTitle(e.target.value)} error={errors.title} />
      <TextAreaField label={t.noteBody} name="body_markdown" rows={8} value={body} onChange={(e) => setBody(e.target.value)} error={errors.body_markdown} />
      <label className="jb-choice">
        <input type="checkbox" checked={pinned} onChange={(e) => setPinned(e.target.checked)} />
        {t.pinned}
      </label>
      <div className="jb-row">
        <button type="button" className="jb-secondary" aria-pressed={preview} onClick={() => setPreview((p) => !p)}>
          {t.preview}
        </button>
        <button type="submit" className="jb-primary" disabled={add.isPending}>
          {t.addNote}
        </button>
      </div>
      {preview ? body.trim() ? <NotePreview markdown={body} label={t.preview} /> : <p>{t.previewEmpty}</p> : null}
    </form>
  );
}

function DocumentsTable({
  institution,
  botId,
  documents,
  error,
  more,
  navigate,
  onDeleted,
}: {
  institution: Institution;
  botId: string;
  documents: Document[] | undefined;
  error: unknown;
  more: boolean;
  navigate: Nav;
  onDeleted: (title: string) => void;
}) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const canEdit = institution.role !== "viewer";
  const [target, setTarget] = useState<Document | null>(null);
  const [typed, setTyped] = useState("");
  const remove = useMutation({
    mutationFn: (doc: Document) => api.send(`${botBase(institution.id, botId)}/documents/${doc.id}/delete`),
    onSuccess: (_, doc) => {
      // The Remove buttons are locked while this runs, so no other confirmation can be open.
      setTarget(null);
      setTyped("");
      onDeleted(doc.title);
      void client.invalidateQueries({ queryKey: ["documents", institution.id, botId] });
      void client.invalidateQueries({ queryKey: ["jobs", institution.id, botId] });
    },
  });
  const status = (doc: Document) => {
    const latest = doc.latest_version;
    if (!latest) return t.noVersion;
    return latest.error ? `${t.versionStatus[latest.status]}: ${latest.error.message}` : t.versionStatus[latest.status];
  };
  return (
    <section className="jb-panel-form jb-wide" aria-labelledby="jb-documents-title">
      <h2 id="jb-documents-title">{t.documentsTitle}</h2>
      <ErrorText error={error} />
      {documents && documents.length === 0 ? <p>{t.noDocuments}</p> : null}
      {documents && documents.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.title}</th>
                <th scope="col">{t.type}</th>
                <th scope="col">{t.botStatusLabel}</th>
                <th scope="col">{t.searchable}</th>
                <th scope="col">{t.inReview}</th>
                {canEdit ? (
                  <th scope="col">
                    <span className="jb-visually-hidden">{t.remove}</span>
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {documents.map((doc) => (
                <tr key={doc.id}>
                  <td>{linkTo({ name: "document", institutionId: institution.id, botId, documentId: doc.id }, navigate, doc.title)}</td>
                  <td>{t.contentType[doc.content_type]}</td>
                  <td>{status(doc)}</td>
                  <td>{doc.searchable_chunks}</td>
                  <td>{doc.pending_review}</td>
                  {canEdit ? (
                    <td>
                      <button
                        type="button"
                        className="jb-secondary"
                        aria-label={`${t.remove}: ${doc.title}`}
                        disabled={remove.isPending}
                        onClick={() => {
                          setTarget(doc);
                          setTyped("");
                          remove.reset();
                        }}
                      >
                        {t.remove}
                      </button>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {more ? <p>{t.moreDocuments}</p> : null}
      {target ? (
        <form
          className="jb-danger-zone jb-inline-confirm"
          aria-labelledby="jb-delete-doc-title"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            if (typed.trim() === target.title.trim() && !remove.isPending) remove.mutate(target);
          }}
        >
          <h3 id="jb-delete-doc-title">{t.deleteDocTitle(target.title)}</h3>
          <p>{t.deleteDocIntro}</p>
          <ErrorText error={remove.error} />
          <Field label={t.documentTitleLabel} name="confirm_title" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          <div className="jb-row">
            <button type="submit" className="jb-danger" disabled={typed.trim() !== target.title.trim() || remove.isPending}>
              {t.deleteDoc}
            </button>
            <button type="button" className="jb-link" onClick={() => setTarget(null)}>
              {t.cancel}
            </button>
          </div>
        </form>
      ) : null}
    </section>
  );
}

function ReviewQueue({ base, institutionId, botId }: { base: string; institutionId: string; botId: string }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [status, setStatus] = useState<ReviewStatus>("pending");
  const queue = useQuery({
    queryKey: ["review", institutionId, botId, status],
    queryFn: ({ signal }) => api.get(`${base}/review-queue?status=${status}&limit=50&order=newest`, reviewQueueSchema, signal),
  });
  const decide = useMutation({
    mutationFn: ({ item, decision }: { item: ReviewItem; decision: "approve" | "reject" }) =>
      api.post(`${base}/review-queue/${item.document_id}/versions/${item.version_no}/chunks/${item.ordinal}`, reviewItemSchema, { decision }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["review", institutionId, botId] });
      void client.invalidateQueries({ queryKey: ["documents", institutionId, botId] });
      void client.invalidateQueries({ queryKey: ["document", institutionId, botId] });
    },
  });
  return (
    <section className="jb-panel-form jb-wide" aria-labelledby="jb-review-title">
      <h2 id="jb-review-title">{t.reviewTitle}</h2>
      <p>{t.reviewIntro}</p>
      <div className="jb-field">
        <label htmlFor="jb-review-status">{t.reviewFilter}</label>
        <select id="jb-review-status" value={status} onChange={(e) => setStatus(e.target.value as ReviewStatus)}>
          {(["pending", "approved", "rejected"] as const).map((s) => (
            <option key={s} value={s}>
              {t.reviewStatus[s]}
            </option>
          ))}
        </select>
      </div>
      <ErrorText error={queue.error ?? decide.error} />
      {queue.data && queue.data.items.length === 0 ? <p>{t.noReview}</p> : null}
      {queue.data && queue.data.items.length > 0 ? (
        <ul className="jb-review">
          {queue.data.items.map((item) => (
            <li key={`${item.document_id}/${item.version_no}/${item.ordinal}`}>
              <p>
                <strong>{item.document_title}</strong>
                {item.page_from !== null ? ` · ${t.pageRange(item.page_from, item.page_to ?? item.page_from)}` : null} · {t.reviewStatus[item.status]}
              </p>
              <p className="jb-flags">{item.flags.map((f) => t.flag[f] ?? t.unknownFlag).join(", ")}</p>
              {item.context_header ? <p className="jb-hint">{item.context_header}</p> : null}
              <blockquote className="jb-passage">{item.text}</blockquote>
              <div className="jb-row">
                <button type="button" className="jb-primary" disabled={decide.isPending || item.status === "approved"} onClick={() => decide.mutate({ item, decision: "approve" })}>
                  {t.approve}
                </button>
                <button type="button" className="jb-danger" disabled={decide.isPending || item.status === "rejected"} onClick={() => decide.mutate({ item, decision: "reject" })}>
                  {t.reject}
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
