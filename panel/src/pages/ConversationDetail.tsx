import { useInfiniteQuery } from "@tanstack/react-query";
import { conversationDetailSchema, type ConversationMessage, type Institution } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import { webAddress } from "../lib/web";
import type { Route } from "../router";
import { linkTo } from "./Sources";

type Nav = (route: Route) => void;
const PAGE = 100;

/** One conversation, masked, oldest message first, with its feedback and refusals (Spec 05 section 6.1). */
export function ConversationDetail({
  institution,
  conversationId,
  navigate,
}: {
  institution: Institution;
  conversationId: string;
  navigate: Nav;
}) {
  const { api, t, lang } = usePanel();
  const detail = useInfiniteQuery({
    queryKey: ["conversation", institution.id, conversationId],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: String(PAGE) });
      if (pageParam) params.set("cursor", pageParam);
      return api.get(`/institutions/${institution.id}/conversations/${conversationId}?${params.toString()}`, conversationDetailSchema, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
  });
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const head = detail.data?.pages[0]?.conversation;
  const messages = detail.data?.pages.flatMap((page) => page.messages) ?? [];

  return (
    <section aria-labelledby="jb-conversation-title">
      <p>{linkTo({ name: "conversations", institutionId: institution.id }, navigate, t.backToConversations)}</p>
      <h1 id="jb-conversation-title">{head ? `${t.conversationTitle}: ${head.bot_name}` : t.conversationTitle}</h1>
      <ErrorText error={detail.error} />
      {detail.isPending ? <p role="status">{t.loading}</p> : null}
      {head ? (
        <dl className="jb-facts">
          <dt>{t.startedAt}</dt>
          <dd>{when(head.started_at)}</dd>
          <dt>{t.lastActivity}</dt>
          <dd>{when(head.last_activity_at)}</dd>
          <dt>{t.channelLabel}</dt>
          <dd>{t.channelName[head.channel] ?? head.channel}</dd>
          <dt>{t.languageLabel}</dt>
          <dd>{t.languageName[head.language] ?? head.language}</dd>
        </dl>
      ) : null}
      {head ? <h2>{t.messagesTitle}</h2> : null}
      {messages.length > 0 ? (
        <ol className="jb-transcript">
          {messages.map((m) => (
            <MessageItem key={m.message_id} message={m} when={when} />
          ))}
        </ol>
      ) : null}
      {detail.hasNextPage ? (
        <button type="button" onClick={() => void detail.fetchNextPage()} disabled={detail.isFetchingNextPage}>
          {detail.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
    </section>
  );
}

function MessageItem({ message: m, when }: { message: ConversationMessage; when: (iso: string) => string }) {
  const { t } = usePanel();
  const reason = m.refusal_reason;
  return (
    <li className={`jb-turn jb-turn-${m.role}`}>
      <p className="jb-turn-head">
        <strong>{t.roleName[m.role] ?? m.role}</strong> · <time dateTime={m.created_at}>{when(m.created_at)}</time>
      </p>
      {reason === "interrupted" ? <p className="jb-warning">{t.interruptedLabel}</p> : null}
      {reason && reason !== "interrupted" ? <p className="jb-warning">{t.refusedLabel(t.refusalReason[reason] ?? reason)}</p> : null}
      {/* Plain text: React escapes it; the stored answer is never rendered as HTML here. */}
      <p className="jb-answer">{m.text || t.emptyMessage}</p>
      {m.citations.length > 0 ? (
        <ol className="jb-citations" aria-label={t.citationsTitle}>
          {m.citations.map((c) => {
            const title = c.title ?? t.notApplicable;
            return (
              <li key={c.n}>
                {webAddress(c.url) ? (
                  <a href={c.url} rel="noopener noreferrer nofollow" target="_blank">
                    {title}
                  </a>
                ) : (
                  title
                )}
                {c.article_no ? ` · ${c.article_no}` : null}
                {c.page !== null ? ` · ${t.citationPage(c.page)}` : null}
              </li>
            );
          })}
        </ol>
      ) : null}
      {m.feedback ? (
        <div className="jb-feedback">
          <p>
            <strong>{t.feedbackLabel}:</strong> {t.rating[m.feedback.rating] ?? m.feedback.rating}
            {m.feedback.reason_code ? ` · ${t.feedbackReason[m.feedback.reason_code] ?? m.feedback.reason_code}` : null}
          </p>
          {m.feedback.comment ? (
            <p>
              <strong>{t.feedbackComment}:</strong> {m.feedback.comment}
            </p>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}
