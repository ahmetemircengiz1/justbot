import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { conversationQuery, conversationsSchema, type Institution } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import type { Route } from "../router";
import { botsQuery } from "./Bots";
import { linkTo } from "./Sources";

type Nav = (route: Route) => void;
const PAGE = 25;

export interface ConversationFilters {
  botId: string;
  thumbsDown: boolean;
  refused: boolean;
}

// The filters outlive a visit to one conversation: "back" returns to the same list.
const remembered = new Map<string, ConversationFilters>();
const NO_FILTERS: ConversationFilters = { botId: "", thumbsDown: false, refused: false };

/** Forget the remembered filters (sign-out, tests). */
export function forgetConversationFilters(): void {
  remembered.clear();
}

/** The institution's conversations, masked, newest first (Spec 05 section 6.1; every member). */
export function Conversations({ institution, navigate }: { institution: Institution; navigate: Nav }) {
  const { api, t, lang } = usePanel();
  const [filters, setFiltersState] = useState<ConversationFilters>(() => remembered.get(institution.id) ?? NO_FILTERS);
  const setFilters = (next: ConversationFilters) => {
    remembered.set(institution.id, next);
    setFiltersState(next);
  };
  const bots = useQuery(botsQuery(api, institution.id));
  const list = useInfiniteQuery({
    queryKey: ["conversations", institution.id, filters],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      api.get(`/institutions/${institution.id}/conversations?${conversationQuery(filters, pageParam, PAGE)}`, conversationsSchema, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const ids = { bot: useId(), down: useId(), refused: useId() };
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <section aria-labelledby="jb-conversations-title">
      <h1 id="jb-conversations-title">{t.conversations}</h1>
      <p>{t.conversationsIntro}</p>
      <fieldset className="jb-filters">
        <legend>{t.filters}</legend>
        <label htmlFor={ids.bot}>{t.botFilter}</label>
        <select id={ids.bot} value={filters.botId} onChange={(event) => setFilters({ ...filters, botId: event.target.value })}>
          <option value="">{t.allBots}</option>
          {(bots.data?.items ?? []).map((bot) => (
            <option key={bot.id} value={bot.id}>
              {bot.name}
            </option>
          ))}
        </select>
        <span className="jb-check">
          <input
            id={ids.down}
            type="checkbox"
            checked={filters.thumbsDown}
            onChange={(event) => setFilters({ ...filters, thumbsDown: event.target.checked })}
          />
          <label htmlFor={ids.down}>{t.onlyThumbsDown}</label>
        </span>
        <span className="jb-check">
          <input
            id={ids.refused}
            type="checkbox"
            checked={filters.refused}
            onChange={(event) => setFilters({ ...filters, refused: event.target.checked })}
          />
          <label htmlFor={ids.refused}>{t.onlyRefused}</label>
        </span>
      </fieldset>
      <ErrorText error={bots.error ?? list.error} />
      {list.isPending ? <p role="status">{t.loading}</p> : null}
      {list.isSuccess && items.length === 0 ? <p>{t.noConversations}</p> : null}
      {items.length > 0 ? (
        <table className="jb-table">
          <thead>
            <tr>
              <th scope="col">{t.firstQuestion}</th>
              <th scope="col">{t.botFilter}</th>
              <th scope="col">{t.startedAt}</th>
              <th scope="col">{t.messageCount}</th>
              <th scope="col">
                <span aria-hidden="true">{t.thumbsDownCount}</span>
                <span className="jb-visually-hidden">{t.onlyThumbsDown}</span>
              </th>
              <th scope="col">{t.refusalCount}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => (
              <tr key={c.conversation_id}>
                <td>
                  {linkTo(
                    { name: "conversation", institutionId: institution.id, conversationId: c.conversation_id },
                    navigate,
                    c.preview || t.noPreview,
                  )}
                </td>
                <td>{c.bot_name}</td>
                <td>{when(c.started_at)}</td>
                <td>{c.message_count}</td>
                <td>{c.thumbs_down_count}</td>
                <td>{c.refusal_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {list.hasNextPage ? (
        <button type="button" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
    </section>
  );
}
