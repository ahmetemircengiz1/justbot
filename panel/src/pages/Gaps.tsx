import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { gapQuery, gapResolvedSchema, gapsSchema, type Gap, type GapResolved, type GapStatus } from "../api/gaps";
import { noteFormSchema, type Institution } from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { NotePreview } from "../components/NotePreview";
import { usePanel } from "../context";
import { noteProblem } from "../lib/safeHtml";
import type { Route } from "../router";
import { botsQuery } from "./Bots";
import { linkTo } from "./Sources";

type Nav = (route: Route) => void;

/** Knowledge gaps (RAG-141, #114): questions the bots could not answer, closed with a note. Editor+. */
export function Gaps({ institution, navigate }: { institution: Institution; navigate: Nav }) {
  const { t } = usePanel();
  if (institution.role === "viewer") {
    return (
      <section aria-labelledby="jb-gaps-title">
        <h1 id="jb-gaps-title">{t.knowledgeGaps}</h1>
        <p>{t.editorsOnly}</p>
      </section>
    );
  }
  return <GapList institution={institution} navigate={navigate} />;
}

function GapList({ institution, navigate }: { institution: Institution; navigate: Nav }) {
  const { api, t, lang } = usePanel();
  const [status, setStatus] = useState<GapStatus>("open");
  const [botId, setBotId] = useState("");
  const [closing, setClosing] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const bots = useQuery(botsQuery(api, institution.id));
  const list = useQuery({
    queryKey: ["gaps", institution.id, status, botId],
    queryFn: ({ signal }) => api.get(`/institutions/${institution.id}/knowledge-gaps?${gapQuery(status, botId)}`, gapsSchema, signal),
  });
  const ids = { bot: useId(), status: useId() };
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const items = list.data?.items ?? [];
  const closed = (result: GapResolved) => {
    setClosing(null);
    setNotice(result.resolved ? t.gapClosed(result.note.title) : t.gapClosedMeanwhile(result.note.title));
  };

  return (
    <section aria-labelledby="jb-gaps-title">
      <h1 id="jb-gaps-title">{t.knowledgeGaps}</h1>
      <p>{t.gapsIntro}</p>
      <fieldset className="jb-filters">
        <legend>{t.filters}</legend>
        <label htmlFor={ids.bot}>{t.botFilter}</label>
        <select id={ids.bot} value={botId} onChange={(event) => setBotId(event.target.value)}>
          <option value="">{t.allBots}</option>
          {(bots.data?.items ?? []).map((bot) => (
            <option key={bot.id} value={bot.id}>
              {bot.name}
            </option>
          ))}
        </select>
        <label htmlFor={ids.status}>{t.gapStatus}</label>
        <select id={ids.status} value={status} onChange={(event) => setStatus(event.target.value === "resolved" ? "resolved" : "open")}>
          <option value="open">{t.gapsOpen}</option>
          <option value="resolved">{t.gapsResolved}</option>
        </select>
      </fieldset>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={bots.error ?? list.error} />
      {list.isPending ? <p role="status">{t.loading}</p> : null}
      {list.isSuccess && items.length === 0 ? <p>{status === "open" ? t.noOpenGaps : t.noResolvedGaps}</p> : null}
      {items.length > 0 ? (
        <ol className="jb-gaps">
          {items.map((gap) => (
            <li key={gap.id}>
              <GapItem
                institution={institution}
                gap={gap}
                when={when}
                navigate={navigate}
                closing={closing === gap.id}
                onToggle={() => {
                  setNotice("");
                  setClosing(closing === gap.id ? null : gap.id);
                }}
                onClosed={closed}
              />
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}

function GapItem({
  institution,
  gap,
  when,
  navigate,
  closing,
  onToggle,
  onClosed,
}: {
  institution: Institution;
  gap: Gap;
  when: (iso: string) => string;
  navigate: Nav;
  closing: boolean;
  onToggle: () => void;
  onClosed: (result: GapResolved) => void;
}) {
  const { t } = usePanel();
  const titleId = useId();
  const formId = useId();
  const [first, ...rest] = gap.questions;
  return (
    <article className="jb-gap" aria-labelledby={titleId}>
      <h2 id={titleId}>{first ?? t.noPreview}</h2>
      {rest.length > 0 ? (
        <ul>
          {rest.map((question, i) => (
            <li key={i}>{question}</li>
          ))}
        </ul>
      ) : null}
      <p className="jb-gap-meta">
        {gap.bot_name} · {t.gapAsked(gap.count)} · {t.gapLastSeen(when(gap.last_seen_at))}
      </p>
      {gap.status === "resolved" ? (
        <p>
          {gap.resolved_at ? t.gapResolvedAt(when(gap.resolved_at)) : null}
          {" · "}
          {gap.note_document_id && gap.note_title ? (
            <>
              {t.gapNote}:{" "}
              {linkTo(
                { name: "document", institutionId: institution.id, botId: gap.bot_id, documentId: gap.note_document_id },
                navigate,
                gap.note_title,
              )}
            </>
          ) : (
            t.gapNoteGone
          )}
        </p>
      ) : (
        <>
          <button type="button" className={closing ? "jb-secondary" : "jb-primary"} aria-expanded={closing} aria-controls={formId} onClick={onToggle}>
            {closing ? t.cancel : t.resolveGap}
          </button>
          <div id={formId}>{closing ? <ResolveForm institution={institution} gap={gap} onClosed={onClosed} /> : null}</div>
        </>
      )}
    </article>
  );
}

function ResolveForm({ institution, gap, onClosed }: { institution: Institution; gap: Gap; onClosed: (result: GapResolved) => void }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const headingId = useId();
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [preview, setPreview] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["gaps", institution.id] });
    void client.invalidateQueries({ queryKey: ["documents", institution.id, gap.bot_id] });
    void client.invalidateQueries({ queryKey: ["jobs", institution.id, gap.bot_id] });
  };
  const resolve = useMutation({
    mutationFn: (payload: { title: string; body_markdown: string }) =>
      api.post(`/institutions/${institution.id}/knowledge-gaps/${gap.id}/resolve`, gapResolvedSchema, payload),
    onSuccess: (result) => {
      refresh();
      onClosed(result);
    },
    onError: (error) => {
      // Closed by someone else meanwhile: the list moves on.
      if (error instanceof ApiError && (error.code === "gap_resolved" || error.code === "not_found")) refresh();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (resolve.isPending) return;
    const parsed = noteFormSchema.safeParse({ title, body_markdown: body, pinned: false });
    const next = parsed.success ? {} : fieldErrors(parsed.error, t);
    const problem = noteProblem(body);
    if (problem && !next.body_markdown) next.body_markdown = t.noteProblem[problem];
    setErrors(next);
    if (!parsed.success || problem) return;
    resolve.mutate({ title: parsed.data.title, body_markdown: parsed.data.body_markdown });
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby={headingId}>
      <h3 id={headingId}>{t.resolveGapTitle}</h3>
      <p>{t.resolveGapIntro}</p>
      <ErrorText error={resolve.error} />
      <Field label={t.title} name="title" value={title} onChange={(e) => setTitle(e.target.value)} error={errors.title} />
      <TextAreaField label={t.noteBody} name="body_markdown" rows={6} value={body} onChange={(e) => setBody(e.target.value)} error={errors.body_markdown} />
      <div className="jb-row">
        <button type="button" className="jb-secondary" aria-pressed={preview} onClick={() => setPreview((p) => !p)}>
          {t.preview}
        </button>
        <button type="submit" className="jb-primary" disabled={resolve.isPending}>
          {t.resolveAndClose}
        </button>
      </div>
      {preview ? body.trim() ? <NotePreview markdown={body} label={t.preview} /> : <p>{t.previewEmpty}</p> : null}
    </form>
  );
}
