import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import {
  CONFLICT_STATUSES,
  conflictQuery,
  conflictSchema,
  conflictsSchema,
  type Conflict,
  type ConflictSide,
  type ConflictStatus,
} from "../api/conflicts";
import { botSchema, type Institution } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import type { Route } from "../router";
import { botBase, linkTo } from "./Sources";

type Nav = (route: Route) => void;

/** Conflicts between a bot's passages (ING-061): both sides next to each other, as plain text.
 * Every member reads; editors and owners decide (a hint only: the server decides, API-060). */
export function Conflicts({ institution, botId, navigate }: { institution: Institution; botId: string; navigate: Nav }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const filterId = useId();
  const [status, setStatus] = useState<ConflictStatus>("open");
  const base = botBase(institution.id, botId);
  const bot = useQuery({ queryKey: ["bot", institution.id, botId], queryFn: ({ signal }) => api.get(base, botSchema, signal) });
  const key = ["conflicts", institution.id, botId, status];
  const pages = useInfiniteQuery({
    queryKey: key,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => api.get(`${base}/conflicts?${conflictQuery(status, pageParam)}`, conflictsSchema, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = pages.data?.pages.flatMap((page) => page.items) ?? [];
  const canEdit = institution.role !== "viewer";
  return (
    <section aria-labelledby="jb-conflicts-title">
      <p>{linkTo({ name: "bot", institutionId: institution.id, botId }, navigate, bot.data?.name ?? t.backToBot)}</p>
      <h1 id="jb-conflicts-title">{t.conflictsTitle}</h1>
      <p>{t.conflictsIntro}</p>
      <p>
        <label htmlFor={filterId}>{t.conflictFilter}</label>{" "}
        <select id={filterId} value={status} onChange={(event) => setStatus(event.target.value as ConflictStatus)}>
          {CONFLICT_STATUSES.map((value) => (
            <option key={value} value={value}>
              {t.conflictStatus[value]}
            </option>
          ))}
        </select>
      </p>
      <ErrorText error={pages.error} />
      {pages.data && items.length === 0 ? <p>{t.conflictNone}</p> : null}
      <ul className="jb-list">
        {items.map((conflict) => (
          <ConflictItem
            key={conflict.id}
            path={`${base}/conflicts/${conflict.id}`}
            conflict={conflict}
            canEdit={canEdit}
            onChanged={() => client.invalidateQueries({ queryKey: ["conflicts", institution.id, botId] })}
          />
        ))}
      </ul>
      {pages.hasNextPage ? (
        <button type="button" onClick={() => pages.fetchNextPage()} disabled={pages.isFetchingNextPage}>
          {t.loadMore}
        </button>
      ) : null}
    </section>
  );
}

function ConflictItem({ path, conflict, canEdit, onChanged }: { path: string; conflict: Conflict; canEdit: boolean; onChanged: () => void }) {
  const { api, t } = usePanel();
  const decide = useMutation({
    mutationFn: (status: ConflictStatus) => api.post(path, conflictSchema, { status }),
    onSuccess: onChanged,
  });
  const actions: [ConflictStatus, string][] =
    conflict.status === "open"
      ? [
          ["resolved", t.conflictResolve],
          ["dismissed", t.conflictDismiss],
        ]
      : [["open", t.conflictReopen]];
  return (
    <li>
      <h2>
        {t.conflictKind[conflict.kind]} · {t.conflictTopic}: {conflict.topic}
      </h2>
      <div className="jb-columns">
        <Side side={conflict.a} />
        <Side side={conflict.b} />
      </div>
      {canEdit ? (
        <p>
          {actions.map(([status, label]) => (
            <button key={status} type="button" disabled={decide.isPending} onClick={() => decide.mutate(status)}>
              {label}
            </button>
          ))}
        </p>
      ) : null}
      <ErrorText error={decide.error} />
    </li>
  );
}

function Side({ side }: { side: ConflictSide }) {
  const { t, lang } = usePanel();
  const day = (iso: string) => new Date(iso).toLocaleDateString(lang === "tr" ? "tr-TR" : "en-GB");
  return (
    <div>
      <h3>{t.conflictSide(side.document_title, side.version_no)}</h3>
      {side.published_at ? <p>{t.conflictPublished(day(side.published_at))}</p> : null}
      <p>
        {t.conflictValue}: <strong>{side.value}</strong>
      </p>
      {/* Document text: always plain text, never markup. */}
      <blockquote>{side.excerpt}</blockquote>
    </div>
  );
}
