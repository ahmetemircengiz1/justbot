import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { crawlTargetSchema, crawlTargetsSchema, MAX_PAGES, MAX_PATTERNS, MAX_START_URLS, type CrawlSummary, type CrawlTarget } from "../api/crawl";
import { botSchema, type Institution } from "../api/schemas";
import { ConfirmName } from "../components/ConfirmName";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { usePanel } from "../context";
import { listLines, type ListResult } from "../lib/lists";
import type { Route } from "../router";
import { botBase, linkTo } from "./Sources";

type Nav = (route: Route) => void;
const POLL_MS = 5000;
const MAX_URL = 2000;
const MAX_PATTERN = 200;
const TERMINAL = new Set(["done", "failed"]);

/** A bot's crawl targets and what the last crawl changed (ING-081, ING-090, ING-094). Every
 * member reads; editors and owners change (a hint only: the server decides, API-060). */
export function Crawl({ institution, botId, navigate }: { institution: Institution; botId: string; navigate: Nav }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const base = botBase(institution.id, botId);
  const key = ["crawl", institution.id, botId];
  const bot = useQuery({ queryKey: ["bot", institution.id, botId], queryFn: ({ signal }) => api.get(base, botSchema, signal) });
  const list = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api.get(`${base}/crawl-targets`, crawlTargetsSchema, signal),
    // A crawl runs in the worker: while one does, the list is read again.
    refetchInterval: (query) => (query.state.data?.items.some((x) => x.job_state !== null && !TERMINAL.has(x.job_state)) ? POLL_MS : false),
  });
  const canEdit = institution.role !== "viewer";
  const items = list.data?.items ?? [];
  const changed = () => client.invalidateQueries({ queryKey: key });
  return (
    <section aria-labelledby="jb-crawl-title">
      <p>{linkTo({ name: "bot", institutionId: institution.id, botId }, navigate, bot.data?.name ?? t.backToBot)}</p>
      <h1 id="jb-crawl-title">{t.crawlTitle}</h1>
      <p>{t.crawlIntro}</p>
      <ErrorText error={list.error} />
      {list.data && items.length === 0 ? <p>{t.crawlNone}</p> : null}
      <ul className="jb-list">
        {items.map((target) => (
          <TargetItem key={target.id} path={`${base}/crawl-targets/${target.id}`} target={target} canEdit={canEdit} onChanged={changed} />
        ))}
      </ul>
      {canEdit ? <AddTarget path={`${base}/crawl-targets`} onAdded={changed} /> : null}
    </section>
  );
}

function TargetItem({ path, target, canEdit, onChanged }: { path: string; target: CrawlTarget; canEdit: boolean; onChanged: () => Promise<void> }) {
  const { api, t, lang } = usePanel();
  const [editing, setEditing] = useState(false);
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const run = useMutation({ mutationFn: () => api.post(`${path}/run`, crawlTargetSchema), onSuccess: onChanged });
  const toggle = useMutation({ mutationFn: (enabled: boolean) => api.patch(path, crawlTargetSchema, { enabled }), onSuccess: onChanged });
  const remove = useMutation({ mutationFn: () => api.remove(path), onSuccess: onChanged });
  const running = target.job_state !== null && !TERMINAL.has(target.job_state);
  return (
    <li>
      <h2>{target.name}</h2>
      <p>
        {target.domain}
        {!target.domain_verified ? <> · {t.crawlUnverified}</> : null}
        {target.awaiting_approval ? <> · {t.crawlAwaiting}</> : null} · {t.crawlPages(target.pages)}
        {target.flagged_chunks > 0 ? <> · {t.crawlFlagged(target.flagged_chunks)}</> : null}
      </p>
      <p>
        {target.last_run_at ? t.crawlLast(when(target.last_run_at)) : null}
        {target.next_run_at ? <> · {t.crawlNext(when(target.next_run_at))}</> : null}
        {target.job_state ? <> · {t.jobState[target.job_state]}</> : null}
      </p>
      {target.job_error ? <p className={target.job_error.warning ? "jb-warning" : "jb-error"}>{target.job_error.message}</p> : null}
      {target.last_summary ? <Changes summary={target.last_summary} /> : null}
      {canEdit ? (
        <>
          <p>
            <label>
              <input type="checkbox" checked={target.enabled} disabled={toggle.isPending} onChange={(e) => toggle.mutate(e.target.checked)} /> {t.crawlEnabled}
            </label>{" "}
            <button type="button" disabled={run.isPending || running || !target.enabled} onClick={() => run.mutate()}>
              {t.crawlRun}
            </button>{" "}
            <button type="button" aria-expanded={editing} onClick={() => setEditing(!editing)}>
              {t.crawlEdit}
            </button>
          </p>
          <ErrorText error={run.error ?? toggle.error} />
          {editing ? (
            <EditTarget
              path={path}
              target={target}
              onSaved={async () => {
                setEditing(false);
                await onChanged();
              }}
            />
          ) : null}
          <ConfirmName name={target.name} prompt={t.crawlRemoveConfirm(target.name)} action={t.crawlRemove} pending={remove.isPending} onConfirm={() => remove.mutate()} />
          <ErrorText error={remove.error} />
        </>
      ) : null}
    </li>
  );
}

/** What the last crawl changed ("Son taramada degisenler", ING-094); addresses as plain text. */
function Changes({ summary }: { summary: CrawlSummary }) {
  const { t } = usePanel();
  return (
    <details>
      <summary>{t.crawlChangesTitle}</summary>
      <p>{t.crawlSummary(summary)}</p>
      {summary.stopped ? <p>{t.crawlStopped[summary.stopped]}</p> : null}
      {summary.changes.length === 0 ? (
        <p>{t.crawlNoChanges}</p>
      ) : (
        <ul>
          {summary.changes.map((item) => (
            <li key={`${item.change}:${item.url}`}>
              {t.crawlChange[item.change]}: <span className="jb-url">{item.url}</span>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

function listError(result: ListResult, t: { listTooMany: string; listTooLong: string }): string | null {
  return result.ok ? null : result.error === "too_many" ? t.listTooMany : t.listTooLong;
}

function AddTarget({ path, onAdded }: { path: string; onAdded: () => Promise<void> }) {
  const { api, t } = usePanel();
  const [name, setName] = useState("");
  const [starts, setStarts] = useState("");
  const [include, setInclude] = useState("");
  const [exclude, setExclude] = useState("");
  const [announcement, setAnnouncement] = useState(false);
  const [maxPages, setMaxPages] = useState(String(MAX_PAGES));
  const [checked, setChecked] = useState(false);
  const startList = listLines(starts, MAX_START_URLS, MAX_URL);
  const includeList = listLines(include, MAX_PATTERNS, MAX_PATTERN);
  const excludeList = listLines(exclude, MAX_PATTERNS, MAX_PATTERN);
  const pages = Number(maxPages);
  const pagesOk = Number.isInteger(pages) && pages >= 1 && pages <= MAX_PAGES;
  const add = useMutation({
    mutationFn: (body: object) => api.post(path, crawlTargetSchema, body),
    onSuccess: async () => {
      setName("");
      setStarts("");
      setInclude("");
      setExclude("");
      setChecked(false);
      await onAdded();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (!startList.ok || !includeList.ok || !excludeList.ok || startList.items.length === 0 || !name.trim() || !pagesOk || add.isPending) return;
    add.mutate({
      name: name.trim(),
      start_urls: startList.items,
      include_patterns: includeList.items,
      exclude_patterns: excludeList.items,
      is_announcement: announcement,
      max_pages: pages,
    });
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate>
      <h2>{t.crawlCreate}</h2>
      <Field label={t.crawlName} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} error={checked && !name.trim() ? t.required : null} />
      <TextAreaField
        label={t.crawlStartUrls}
        value={starts}
        onChange={(e) => setStarts(e.target.value)}
        error={checked ? (listError(startList, t) ?? (startList.ok && startList.items.length === 0 ? t.required : null)) : null}
      />
      <TextAreaField label={t.crawlInclude} value={include} onChange={(e) => setInclude(e.target.value)} error={checked ? listError(includeList, t) : null} />
      <TextAreaField label={t.crawlExclude} value={exclude} onChange={(e) => setExclude(e.target.value)} error={checked ? listError(excludeList, t) : null} />
      <Field
        label={t.crawlMaxPages}
        type="number"
        min={1}
        max={MAX_PAGES}
        value={maxPages}
        onChange={(e) => setMaxPages(e.target.value)}
        error={checked && !pagesOk ? t.crawlMaxPagesInvalid(MAX_PAGES) : null}
      />
      <label>
        <input type="checkbox" checked={announcement} onChange={(e) => setAnnouncement(e.target.checked)} /> {t.crawlAnnouncement}
      </label>
      <ErrorText error={add.error} />
      <button type="submit" className="jb-primary" disabled={add.isPending}>
        {t.crawlCreate}
      </button>
    </form>
  );
}

/** Name and exclusions; the server refuses dropping an exclusion (it would widen the crawl). */
function EditTarget({ path, target, onSaved }: { path: string; target: CrawlTarget; onSaved: () => Promise<void> }) {
  const { api, t } = usePanel();
  const [name, setName] = useState(target.name);
  const [exclude, setExclude] = useState(target.exclude_patterns.join("\n"));
  const excludeList = listLines(exclude, MAX_PATTERNS, MAX_PATTERN);
  const save = useMutation({ mutationFn: (body: object) => api.patch(path, crawlTargetSchema, body), onSuccess: onSaved });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!excludeList.ok || !name.trim() || save.isPending) return;
    const body: { name?: string; exclude_patterns?: string[] } = {};
    if (name.trim() !== target.name) body.name = name.trim();
    if (excludeList.items.join("\n") !== target.exclude_patterns.join("\n")) body.exclude_patterns = excludeList.items;
    save.mutate(body);
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate>
      <Field label={t.crawlName} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} error={!name.trim() ? t.required : null} />
      <TextAreaField label={t.crawlExclude} value={exclude} onChange={(e) => setExclude(e.target.value)} error={listError(excludeList, t)} />
      <p>{t.crawlExcludeOnlyAdd}</p>
      <ErrorText error={save.error} />
      <button type="submit" className="jb-primary" disabled={save.isPending}>
        {t.crawlSave}
      </button>
    </form>
  );
}
