import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { collectionsSchema, type Collection } from "../api/collections";
import { botSchema, type Institution } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import type { Route } from "../router";
import { botBase, linkTo } from "./Sources";

type Nav = (route: Route) => void;

/** The platform's shared legislation collections and which this bot reads (ING-110, ING-111).
 * Every member reads; editors and owners switch (a hint only: the server decides, API-060). */
export function Collections({ institution, botId, navigate }: { institution: Institution; botId: string; navigate: Nav }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const base = botBase(institution.id, botId);
  const key = ["collections", institution.id, botId];
  const bot = useQuery({ queryKey: ["bot", institution.id, botId], queryFn: ({ signal }) => api.get(base, botSchema, signal) });
  const list = useQuery({ queryKey: key, queryFn: ({ signal }) => api.get(`${base}/collections`, collectionsSchema, signal) });
  const canEdit = institution.role !== "viewer";
  const day = (iso: string) => new Date(iso).toLocaleDateString(lang === "tr" ? "tr-TR" : "en-GB", { timeZone: "UTC" });
  const items = list.data?.items ?? [];
  return (
    <section aria-labelledby="jb-collections-title">
      <p>{linkTo({ name: "bot", institutionId: institution.id, botId }, navigate, bot.data?.name ?? t.backToBot)}</p>
      <h1 id="jb-collections-title">{t.collectionsTitle}</h1>
      <p>{t.collectionsIntro}</p>
      <ErrorText error={list.error} />
      {list.data && items.length === 0 ? <p>{t.collectionNone}</p> : null}
      <ul className="jb-list">
        {items.map((collection) => (
          <CollectionItem
            key={collection.id}
            path={`${base}/collections/${collection.id}`}
            collection={collection}
            canEdit={canEdit}
            day={day}
            onChanged={() => client.invalidateQueries({ queryKey: key })}
          />
        ))}
      </ul>
    </section>
  );
}

function CollectionItem({
  path,
  collection,
  canEdit,
  day,
  onChanged,
}: {
  path: string;
  collection: Collection;
  canEdit: boolean;
  day: (iso: string) => string;
  onChanged: () => void;
}) {
  const { api, t } = usePanel();
  const change = useMutation({ mutationFn: (enabled: boolean) => api.put(path, { enabled }), onSettled: onChanged });
  const official = safeHttps(collection.official_url);
  return (
    <li>
      <h2>{collection.name}</h2>
      {collection.description ? <p>{collection.description}</p> : null}
      <p>
        {official ? (
          <a href={official} rel="noopener noreferrer" target="_blank">
            {t.collectionOfficial}
          </a>
        ) : null}
        {collection.effective_date ? <> · {t.collectionEffective(day(collection.effective_date))}</> : null}
        {collection.enabled ? <> · {t.collectionDocuments(collection.documents)}</> : null}
      </p>
      <label>
        <input
          type="checkbox"
          checked={change.isPending && change.variables !== undefined ? change.variables : collection.enabled}
          disabled={!canEdit || change.isPending}
          onChange={(event) => change.mutate(event.target.checked)}
        />{" "}
        {t.collectionEnabled}
      </label>
      <ErrorText error={change.error} />
    </li>
  );
}

/** Only an https link is followed; anything else is shown as no link at all. */
export function safeHttps(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}
