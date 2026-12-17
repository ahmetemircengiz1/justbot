import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiError, Upload } from "../api/client";
import { documentDetailSchema, versionCreatedSchema, type Institution, type Version } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { ACCEPTED, FileUpload } from "../components/FileUpload";
import { usePanel } from "../context";
import { href, type Route } from "../router";
import { botBase } from "./Sources";

// A new version keeps the document's type (409 version_type_mismatch otherwise). The type comes
// from the bytes, not the name: a .txt with headings is Markdown. So for the text types any text
// file may go and the server's sniff decides; PDF and DOCX are checked here.
// A large scanned PDF takes minutes; longer than this a pending version is not followed live.
export const POLL_LIMIT_MS = 15 * 60_000;
const TEXT = [".txt", ".md", ".markdown", ".html", ".htm"];
const EXTENSIONS: Record<string, string[]> = { pdf: [".pdf"], docx: [".docx"], txt: TEXT, md: TEXT, html: TEXT };

/** A document's versions and quality report (ING-025), the original, and a new version. */
export function DocumentDetail({
  institution,
  botId,
  documentId,
  navigate,
}: {
  institution: Institution;
  botId: string;
  documentId: string;
  navigate: (route: Route) => void;
}) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const path = `${botBase(institution.id, botId)}/documents/${documentId}`;
  const [notice, setNotice] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const since = useRef(0);
  useEffect(() => {
    since.current = Date.now();
  }, []);
  const doc = useQuery({
    queryKey: ["document", institution.id, botId, documentId],
    queryFn: ({ signal }) => api.get(path, documentDetailSchema, signal),
    // Polled while a version is still being processed, for at most POLL_LIMIT_MS since the page
    // opened or the last upload: a version whose job was lost must not poll forever.
    refetchInterval: (query) =>
      query.state.data?.versions.some((v) => v.status === "pending") && Date.now() - since.current < POLL_LIMIT_MS ? 3000 : false,
  });
  const back: Route = { name: "sources", institutionId: institution.id, botId };
  const backLink = (
    <a
      href={href(back)}
      onClick={(event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(back);
      }}
    >
      {t.sources}
    </a>
  );
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");

  if (doc.error instanceof ApiError && doc.error.status === 404) {
    return (
      <section>
        <h1>{t.notFound}</h1>
        {backLink}
      </section>
    );
  }
  if (!doc.data) {
    return (
      <section>
        <ErrorText error={doc.error} />
        {doc.error ? null : <p role="status">{t.loading}</p>}
        {backLink}
      </section>
    );
  }
  const data = doc.data;
  // Only an uploaded file takes a new version; crawled, pushed and note documents do not.
  const accept = data.source_kind === "file" ? EXTENSIONS[data.content_type] : undefined;
  return (
    <section aria-labelledby="jb-document-title">
      <p>{backLink}</p>
      <h1 id="jb-document-title">{data.title}</h1>
      <dl className="jb-quality">
        <dt>{t.type}</dt>
        <dd>{t.contentType[data.content_type]}</dd>
        <dt>{t.searchable}</dt>
        <dd>{data.searchable_chunks}</dd>
        <dt>{t.inReview}</dt>
        <dd>{data.pending_review}</dd>
      </dl>
      <Download path={`${path}/original`} filename={data.filename ?? `${data.title}.md`} />
      <p role="status" className="jb-notice">
        {notice}
      </p>
      {warnings.map((w) => (
        <p key={w} className="jb-warning">
          <strong>{t.personalDataWarning}:</strong> {w}
        </p>
      ))}
      {institution.role !== "viewer" ? (
        <section className="jb-panel-form" aria-labelledby="jb-new-version-title">
          <h2 id="jb-new-version-title">{t.newVersionTitle}</h2>
          {accept ? (
            <>
              <p>{t.newVersionIntro}</p>
              <FileUpload
                label={t.file}
                button={t.upload}
                accept={accept.filter((ext) => ACCEPTED.includes(ext))}
                typeMessage={t.sameType(t.contentType[data.content_type])}
                send={async (file) => {
                  setNotice(null);
                  const result = await api.post(`${path}/versions`, versionCreatedSchema, new Upload(file, file.name));
                  since.current = Date.now();
                  setNotice(t.versionUploaded(result.version_no));
                  setWarnings(result.warnings.map((w) => w.message));
                  await client.invalidateQueries({ queryKey: ["document", institution.id, botId, documentId] });
                  void client.invalidateQueries({ queryKey: ["documents", institution.id, botId] });
                  void client.invalidateQueries({ queryKey: ["jobs", institution.id, botId] });
                }}
              />
            </>
          ) : (
            <p>{t.noteVersionsHint}</p>
          )}
        </section>
      ) : null}
      <section className="jb-panel-form jb-wide" aria-labelledby="jb-versions-title">
        <h2 id="jb-versions-title">{t.versionsTitle}</h2>
        <ul className="jb-history">
          {data.versions.map((v) => (
            <li key={v.version_no}>
              <h3>
                {t.versionNo(v.version_no)} · {t.versionStatus[v.status]}
                {v.current ? <span className="jb-badge">{t.currentVersion}</span> : null}
              </h3>
              <p className="jb-hint">
                <time dateTime={v.created_at}>{when(v.created_at)}</time>
              </p>
              {v.error ? <p className="jb-error-text">{v.error.message}</p> : null}
              <Quality version={v} />
            </li>
          ))}
        </ul>
      </section>
    </section>
  );
}

/** The original, fetched through the client (session renewal, errors shown) and handed to the
 * browser as a download; never rendered as a page (SEC-072). */
function Download({ path, filename }: { path: string; filename: string }) {
  const { api, t } = usePanel();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const save = async () => {
    if (busy) return;
    setBusy(true);
    setFailure(null);
    try {
      const download = await api.blob(path);
      const url = URL.createObjectURL(download.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = download.filename ?? filename; // the server's name carries the sniffed type's extension
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (error) {
      setFailure(error);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <ErrorText error={failure} />
      <p>
        <button type="button" className="jb-secondary" disabled={busy} aria-busy={busy} onClick={() => void save()}>
          {t.download}
        </button>
      </p>
    </div>
  );
}

function Quality({ version }: { version: Version }) {
  const { t } = usePanel();
  const q = version.quality;
  const rows: [string, number | null][] = [
    [t.qualityPages, q.pages],
    [t.qualityOcr, q.ocr_pages],
    [t.qualityOcrLow, q.ocr_low_confidence_pages],
    [t.qualityTables, q.tables],
    [t.qualityArticles, q.articles],
  ];
  const shown = rows.filter(([, value]) => value !== null);
  if (shown.length === 0 && q.warnings.length === 0 && !q.suggest_restructure && !q.personal_data) return null;
  return (
    <div>
      <h4>{t.quality}</h4>
      {shown.length > 0 ? (
        <dl className="jb-quality">
          {shown.map(([label, value]) => (
            <div key={label} className="jb-contents">
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {q.warnings.length > 0 ? (
        <ul>
          {q.warnings.map((w) => (
            <li key={w.code} className="jb-warning-text">
              {w.message}
            </li>
          ))}
        </ul>
      ) : null}
      {q.suggest_restructure ? <p className="jb-warning-text">{t.suggestRestructure}</p> : null}
      {q.personal_data ? (
        <p className="jb-warning">
          <strong>{t.personalDataWarning}:</strong> {q.personal_data.message}
        </p>
      ) : null}
    </div>
  );
}
