import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { z } from "zod";
import { ApiError } from "../api/client";
import { API_KEY_SCOPES, apiKeyCreatedSchema, apiKeysSchema, DEFAULT_KEY_DAYS, MAX_KEY_DAYS, type ApiKey, type ApiKeyCreated, type ApiKeyScope } from "../api/apiKeys";
import type { Institution } from "../api/schemas";
import { ConfirmName } from "../components/ConfirmName";
import { ErrorText } from "../components/ErrorText";
import { Field, TextAreaField } from "../components/Field";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import type { Messages } from "../i18n";
import { listLines } from "../lib/lists";
import { botsQuery } from "./Bots";

const MAX_IPS = 20;

/** The create form's values, checked before they are sent (the server checks them again). */
export const apiKeyFormSchema = z.object({
  name: z.string().trim().min(1).max(120),
  scopes: z.array(z.enum(API_KEY_SCOPES)).min(1),
  days: z.number().int().min(1).max(MAX_KEY_DAYS),
});

/** Secret API keys (ING-090, Spec 05 section 6.1). Owner only; making or rotating one asks for a
 * fresh TOTP (the step-up dialog), revoking does not, so a leaked key is stopped at once. */
export function ApiKeys({ institution }: { institution: Institution }) {
  const { t } = usePanel();
  if (institution.role !== "owner") {
    return (
      <section aria-labelledby="jb-keys-title">
        <h1 id="jb-keys-title">{t.apiKeys}</h1>
        <p>{t.ownersOnly}</p>
      </section>
    );
  }
  return <KeyList institution={institution} />;
}

function KeyList({ institution }: { institution: Institution }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [secret, setSecret] = useState<ApiKeyCreated | null>(null);
  const path = `/institutions/${institution.id}/api-keys`;
  const key = ["apiKeys", institution.id];
  // Every key must be reachable (a leaked one is revoked here): pages follow the cursor.
  const list = useInfiniteQuery({
    queryKey: key,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      api.get(`${path}?limit=100${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`, apiKeysSchema, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
  const refresh = () => client.invalidateQueries({ queryKey: key });
  const shown = async (created: ApiKeyCreated) => {
    setSecret(created);
    await refresh();
  };
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <section aria-labelledby="jb-keys-title">
      <h1 id="jb-keys-title">{t.apiKeys}</h1>
      <p>{t.apiKeysIntro}</p>
      {/* Keyed by the secret: a new key never inherits the last one's "copied" state. */}
      {secret ? <Secret key={secret.key} created={secret} onHide={() => setSecret(null)} /> : null}
      <ErrorText error={list.error} />
      {list.data && items.length === 0 ? <p>{t.apiKeyNone}</p> : null}
      <ul className="jb-list">
        {items.map((item) => (
          <KeyItem key={item.id} path={`${path}/${item.id}`} item={item} run={run} onRotated={shown} onRevoked={refresh} />
        ))}
      </ul>
      {list.hasNextPage ? (
        <button type="button" onClick={() => list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {t.loadMore}
        </button>
      ) : null}
      <CreateKey institution={institution} path={path} run={run} onCreated={shown} />
      {dialog}
    </section>
  );
}

type StepUp = <T>(action: () => Promise<T>) => Promise<T>;

/** The plain key, once: it is never sent again. */
function Secret({ created, onHide }: { created: ApiKeyCreated; onHide: () => void }) {
  const { t } = usePanel();
  const [copied, setCopied] = useState(false);
  return (
    <div className="jb-notice jb-card" role="status">
      <p>{t.apiKeyCreated}</p>
      <pre className="jb-code">
        <code>{created.key}</code>
      </pre>
      <button
        type="button"
        className="jb-secondary"
        onClick={() => {
          void navigator.clipboard?.writeText(created.key).then(() => setCopied(true), () => setCopied(false));
        }}
      >
        {copied ? t.apiKeyCopied : t.apiKeyCopy}
      </button>{" "}
      <button type="button" className="jb-link" onClick={onHide}>
        {t.apiKeyHide}
      </button>
    </div>
  );
}

function KeyItem({
  path,
  item,
  run,
  onRotated,
  onRevoked,
}: {
  path: string;
  item: ApiKey;
  run: StepUp;
  onRotated: (created: ApiKeyCreated) => Promise<void>;
  onRevoked: () => Promise<void>;
}) {
  const { api, t, lang } = usePanel();
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const rotate = useMutation({ mutationFn: () => run(() => api.post(`${path}/rotate`, apiKeyCreatedSchema, {})), onSuccess: onRotated });
  const revoke = useMutation({ mutationFn: () => api.send(`${path}/revoke`), onSuccess: onRevoked });
  const cancelled = rotate.error instanceof ApiError && rotate.error.code === "step_up_cancelled";
  const scopes = item.scopes.map((s) => t.apiKeyScope[s]).join(", ");
  return (
    <li className="jb-card">
      <h2>{item.name}</h2>
      <p>
        <code>{item.key_prefix}…</code> · {scopes} · {item.all_bots ? t.apiKeyAllBots : item.bot_ids.join(", ")}
      </p>
      <p>
        {item.revoked_at ? <span className="jb-status jb-status-failed">{t.apiKeyRevoked}</span> : t.apiKeyExpires(when(item.expires_at))}
        {" · "}
        {item.last_used_at ? t.apiKeyLastUsed(when(item.last_used_at)) : t.apiKeyNeverUsed}
        {item.previous_valid_until ? ` · ${t.apiKeyOldValid(when(item.previous_valid_until))}` : null}
      </p>
      <ErrorText error={cancelled ? null : (rotate.error ?? revoke.error)} />
      {item.revoked_at ? null : (
        <>
          <button type="button" className="jb-secondary" disabled={rotate.isPending} onClick={() => rotate.mutate()}>
            {t.apiKeyRotate}
          </button>{" "}
          <ConfirmName name={item.name} prompt={t.apiKeyRevokeConfirm(item.name)} action={t.apiKeyRevoke} pending={revoke.isPending} onConfirm={() => revoke.mutate()} />
        </>
      )}
    </li>
  );
}

function listError(error: "too_many" | "too_long", t: Messages): string {
  return error === "too_many" ? t.listTooMany : t.listTooLong;
}

function CreateKey({
  institution,
  path,
  run,
  onCreated,
}: {
  institution: Institution;
  path: string;
  run: StepUp;
  onCreated: (created: ApiKeyCreated) => Promise<void>;
}) {
  const { api, t } = usePanel();
  const bots = useQuery(botsQuery(api, institution.id));
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<ApiKeyScope[]>(["chat"]);
  const [botIds, setBotIds] = useState<string[]>([]);
  const [ips, setIps] = useState("");
  const [days, setDays] = useState(String(DEFAULT_KEY_DAYS));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: (body: unknown) => run(() => api.post(path, apiKeyCreatedSchema, body)),
    onSuccess: async (created) => {
      setName("");
      setIps("");
      await onCreated(created);
    },
  });
  const cancelled = create.error instanceof ApiError && create.error.code === "step_up_cancelled";
  const toggle = <T,>(list: T[], value: T, on: boolean) => (on ? [...list, value] : list.filter((v) => v !== value));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const parsed = apiKeyFormSchema.safeParse({ name, scopes, days: Number(days) });
    const allowed = listLines(ips, MAX_IPS, 64);
    const found: Record<string, string> = {};
    if (!parsed.success) {
      for (const issue of parsed.error.issues) {
        const field = String(issue.path[0]);
        found[field] = field === "scopes" ? t.apiKeyScopeNeeded : t.invalidField;
      }
    }
    if (!allowed.ok) found.ips = listError(allowed.error, t);
    setErrors(found);
    if (!parsed.success || !allowed.ok || create.isPending) return;
    create.mutate({
      name: parsed.data.name,
      scopes: parsed.data.scopes,
      bot_ids: botIds,
      ip_allowlist: allowed.items,
      expires_in_days: parsed.data.days,
    });
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate>
      <h2>{t.apiKeyCreate}</h2>
      <Field label={t.apiKeyName} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} error={errors.name} />
      <fieldset className="jb-fieldset">
        <legend>{t.apiKeyScopes}</legend>
        {API_KEY_SCOPES.map((scope) => (
          <label key={scope} className="jb-check">
            <input type="checkbox" checked={scopes.includes(scope)} onChange={(e) => setScopes(toggle(scopes, scope, e.target.checked))} />{" "}
            {t.apiKeyScope[scope]}
          </label>
        ))}
        {errors.scopes ? <p className="jb-field-error">{errors.scopes}</p> : null}
      </fieldset>
      <fieldset className="jb-fieldset">
        <legend>{t.apiKeyBots}</legend>
        <p className="jb-hint">{botIds.length === 0 ? t.apiKeyAllBots : null}</p>
        {(bots.data?.items ?? []).map((bot) => (
          <label key={bot.id} className="jb-check">
            <input type="checkbox" checked={botIds.includes(bot.id)} onChange={(e) => setBotIds(toggle(botIds, bot.id, e.target.checked))} /> {bot.name}
          </label>
        ))}
      </fieldset>
      <TextAreaField label={t.apiKeyIps} value={ips} rows={3} onChange={(e) => setIps(e.target.value)} error={errors.ips} />
      <Field label={t.apiKeyDays} type="number" min={1} max={MAX_KEY_DAYS} value={days} onChange={(e) => setDays(e.target.value)} error={errors.days} />
      <ErrorText error={cancelled ? null : create.error} />
      <button type="submit" className="jb-primary" disabled={create.isPending}>
        {t.apiKeyCreate}
      </button>
    </form>
  );
}
