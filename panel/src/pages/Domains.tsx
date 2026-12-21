import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { DOMAIN_METHODS, domainSchema, domainsSchema, MAX_DOMAINS, type Domain, type DomainMethod } from "../api/domains";
import type { Institution } from "../api/schemas";
import { ConfirmName } from "../components/ConfirmName";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import { cleanHostname } from "../lib/lists";

const POLL_MS = 5000;

/** Domains the institution proves to control (ING-080, Spec 05 section 6.1). Owner only; the
 * server checks the role on every call. */
export function Domains({ institution }: { institution: Institution }) {
  const { t } = usePanel();
  if (institution.role !== "owner") {
    return (
      <section aria-labelledby="jb-domains-title">
        <h1 id="jb-domains-title">{t.domains}</h1>
        <p>{t.ownersOnly}</p>
      </section>
    );
  }
  return <DomainList institution={institution} />;
}

function DomainList({ institution }: { institution: Institution }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const path = `/institutions/${institution.id}/domains`;
  const key = ["domains", institution.id];
  const list = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api.get(path, domainsSchema, signal),
    // The worker does the look-up: while one runs the list is read again.
    refetchInterval: (query) => (query.state.data?.items.some((d) => d.checking) ? POLL_MS : false),
  });
  const items = list.data?.items ?? [];
  return (
    <section aria-labelledby="jb-domains-title">
      <h1 id="jb-domains-title">{t.domains}</h1>
      <p>{t.domainsIntro}</p>
      <ErrorText error={list.error} />
      {list.data && items.length === 0 ? <p>{t.domainNone}</p> : null}
      <ul className="jb-list">
        {items.map((domain) => (
          <DomainItem key={domain.id} institution={institution} domain={domain} onChanged={() => client.invalidateQueries({ queryKey: key })} />
        ))}
      </ul>
      {items.length < MAX_DOMAINS ? (
        <AddDomain path={path} onAdded={() => client.invalidateQueries({ queryKey: key })} />
      ) : (
        <p>{t.domainLimit(MAX_DOMAINS)}</p>
      )}
    </section>
  );
}

function DomainItem({ institution, domain, onChanged }: { institution: Institution; domain: Domain; onChanged: () => Promise<void> }) {
  const { api, t, lang } = usePanel();
  const path = `/institutions/${institution.id}/domains/${domain.id}`;
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const check = useMutation({ mutationFn: () => api.post(`${path}/check`, domainSchema, {}), onSuccess: onChanged });
  const remove = useMutation({ mutationFn: () => api.remove(path), onSuccess: onChanged });
  const inUse = remove.error instanceof ApiError && remove.error.code === "domain_in_use";
  return (
    <li className="jb-card">
      <h2>{domain.hostname}</h2>
      <p>
        <span className={`jb-status jb-status-${domain.status}`}>{t.domainStatus[domain.status]}</span>
        {domain.checking ? <span role="status"> {t.domainChecking}</span> : null}
        {domain.verified_at ? ` · ${t.domainVerifiedAt(when(domain.verified_at))}` : null}
        {domain.last_checked_at ? ` · ${t.domainCheckedAt(when(domain.last_checked_at))}` : null}
      </p>
      {domain.last_error && domain.status !== "verified" ? <p className="jb-warning">{t.domainErrors[domain.last_error]}</p> : null}
      {domain.status !== "verified" ? (
        <>
          <p>{t.domainInstruction[domain.method]}</p>
          <pre className="jb-code">
            <code>{domain.record}</code>
          </pre>
        </>
      ) : null}
      {inUse ? <p className="jb-error" role="alert">{t.domainInUse}</p> : <ErrorText error={remove.error} />}
      <ErrorText error={check.error} />
      <p>
        <button type="button" className="jb-secondary" disabled={domain.checking || check.isPending} onClick={() => check.mutate()}>
          {t.domainCheck}
        </button>
      </p>
      <ConfirmName name={domain.hostname} prompt={t.domainRemoveConfirm(domain.hostname)} action={t.domainRemove} pending={remove.isPending} onConfirm={() => remove.mutate()} />
    </li>
  );
}

function AddDomain({ path, onAdded }: { path: string; onAdded: () => Promise<void> }) {
  const { api, t } = usePanel();
  const [hostname, setHostname] = useState("");
  const [method, setMethod] = useState<DomainMethod>("dns_txt");
  const [invalid, setInvalid] = useState(false);
  const methodId = useId();
  const add = useMutation({
    mutationFn: (host: string) => api.post(path, domainSchema, { hostname: host, method }),
    onSuccess: async () => {
      setHostname("");
      await onAdded();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const host = cleanHostname(hostname);
    setInvalid(host === null);
    if (host !== null && !add.isPending) add.mutate(host);
  };
  return (
    <form className="jb-panel-form" onSubmit={submit} noValidate>
      <h2>{t.domainAdd}</h2>
      <Field label={t.domainHostname} value={hostname} maxLength={253} onChange={(e) => setHostname(e.target.value)} error={invalid ? t.domainHostnameInvalid : null} />
      <div className="jb-field">
        <label htmlFor={methodId}>{t.domainMethod}</label>
        <select id={methodId} value={method} onChange={(e) => setMethod(e.target.value as DomainMethod)}>
          {DOMAIN_METHODS.map((m) => (
            <option key={m} value={m}>
              {t.domainMethods[m]}
            </option>
          ))}
        </select>
      </div>
      <ErrorText error={add.error} />
      <button type="submit" className="jb-primary" disabled={add.isPending}>
        {t.domainAdd}
      </button>
    </form>
  );
}
