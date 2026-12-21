import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Api, ApiError, type FetchLike, type LockManagerLike } from "./api/client";
import { type Institution } from "./api/schemas";
import { allInstitutions } from "./api/institutions";
import { MfaEnroll } from "./auth/MfaEnroll";
import { MfaVerify } from "./auth/MfaVerify";
import { SignIn } from "./auth/SignIn";
import { ErrorText } from "./components/ErrorText";
import { Ctx, usePanel } from "./context";
import { initialLang, messages, saveLang, type Lang } from "./i18n";
import { Audit } from "./pages/Audit";
import { BotDetail } from "./pages/BotDetail";
import { Bots } from "./pages/Bots";
import { Console } from "./pages/Console";
import { DocumentDetail } from "./pages/DocumentDetail";
import { Members } from "./pages/Members";
import { forgetDashboardWindow, Overview } from "./pages/Overview";
import { Sources } from "./pages/Sources";
import { Sessions } from "./pages/Sessions";
import { Gaps } from "./pages/Gaps";
import { Settings } from "./pages/Settings";
import { ApiKeys } from "./pages/ApiKeys";
import { Collections } from "./pages/Collections";
import { Conflicts } from "./pages/Conflicts";
import { Crawl } from "./pages/Crawl";
import { Domains } from "./pages/Domains";
import { WidgetDetail } from "./pages/WidgetDetail";
import { ConversationDetail } from "./pages/ConversationDetail";
import { Conversations, forgetConversationFilters } from "./pages/Conversations";
import { Widgets } from "./pages/Widgets";
import { href, useRoute, type Route } from "./router";

// "probe": the institutions call decides (signed in, or not). Its outcome is derived, not stored.
type Gate = { kind: "probe" } | { kind: "signedOut" } | { kind: "mfa"; step: "verify" | "enroll" };

export interface AppProps {
  fetch: FetchLike;
  locks?: LockManagerLike | null;
  storage: Storage | null;
  languages: readonly string[];
  win?: Window;
}

export function App({ fetch, locks = null, storage, languages, win = window }: AppProps) {
  const [lang, setLangState] = useState<Lang>(() => initialLang(storage, languages));
  const [gate, setGate] = useState<Gate>({ kind: "probe" });
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { retry: (count, error) => !(error instanceof ApiError && error.status > 0 && error.status < 500) && count < 2, refetchOnWindowFocus: false },
          mutations: { retry: false },
        },
      }),
  );
  const signedOut = useCallback(() => {
    queryClient.clear();
    forgetConversationFilters(); // the next account starts from an unfiltered list
    forgetDashboardWindow();
    setGate({ kind: "signedOut" });
  }, [queryClient]);
  const [api] = useState(() => new Api({ fetch, lang, onSignedOut: signedOut, locks }));
  const setLang = useCallback(
    (next: Lang) => {
      saveLang(storage, next);
      api.setLang(next);
      setLangState(next);
    },
    [storage, api],
  );
  useEffect(() => {
    win.document.documentElement.setAttribute("lang", lang);
  }, [lang, win]);
  const context = useMemo(() => ({ api, t: messages[lang], lang, setLang }), [api, lang, setLang]);

  return (
    <Ctx.Provider value={context}>
      <QueryClientProvider client={queryClient}>
        <Door gate={gate} setGate={setGate} signedOut={signedOut} win={win} />
      </QueryClientProvider>
    </Ctx.Provider>
  );
}

/** The panel's entrance: one probe of the institutions list tells signed in from signed out. A
 * session whose second step is still open (an earlier visit) is ended there: which step it was is
 * not known, so sign-in simply starts again. */
function useProbe(enabled: boolean) {
  const { api } = usePanel();
  return useQuery(institutionsQuery(api, enabled));
}

function institutionsQuery(api: Api, enabled: boolean) {
  return {
    queryKey: ["institutions"],
    enabled,
    queryFn: async ({ signal }: { signal: AbortSignal }) => {
      // A 403 "forbidden" here means the browser's session has its second step still open: it
      // is shared by every tab, and another tab may be finishing it. Nothing is ended from here.
      return allInstitutions(api, signal);
    },
  };
}

function Door({ gate, setGate, signedOut, win }: { gate: Gate; setGate: (g: Gate) => void; signedOut: () => void; win: Window }) {
  const { api, t } = usePanel();
  const client = useQueryClient();
  const probe = useProbe(gate.kind === "probe");

  // Signing out counts only once the server ended the session (204) or had none (401). On any
  // other failure the visitor stays signed in and is told: a sign-in screen over a live session
  // would let the next person at a shared computer reload straight into the account.
  const [signOutError, setSignOutError] = useState<unknown>(null);
  const [signingOut, setSigningOut] = useState(false);
  const startOver = useCallback(() => {
    setSignOutError(null);
    setSigningOut(true);
    api
      .send("/auth/logout")
      .then(
        () => signedOut(),
        (error: unknown) => {
          if (error instanceof ApiError && error.status === 401) signedOut();
          else setSignOutError(error);
        },
      )
      .finally(() => setSigningOut(false));
  }, [api, signedOut]);
  // A sign-in with a recovery code reports how many are left: the panel says so once it opens.
  const [recoveryLeft, setRecoveryLeft] = useState<number | null>(null);
  const verified = useCallback(
    (left: number | null = null) => {
      setRecoveryLeft(left);
      client.removeQueries({ queryKey: ["institutions"] });
      setGate({ kind: "probe" });
    },
    [client, setGate],
  );

  const probedOut = gate.kind === "probe" && probe.error instanceof ApiError && probe.error.status === 401;
  if (gate.kind === "signedOut" || probedOut) {
    return (
      <Frame>
        <SignIn onSignedIn={(step) => setGate({ kind: "mfa", step })} />
      </Frame>
    );
  }
  const pendingElsewhere =
    gate.kind === "probe" && probe.error instanceof ApiError && probe.error.status === 403 && probe.error.code === "forbidden";
  if (pendingElsewhere) {
    return (
      <Frame>
        <section className="jb-card" aria-labelledby="jb-pending-title">
          <h1 id="jb-pending-title">{t.verifyTitle}</h1>
          <p>{t.pendingElsewhere}</p>
          <ErrorText error={signOutError} />
          <div className="jb-row">
            <button type="button" className="jb-primary" onClick={() => void probe.refetch()}>
              {t.retry}
            </button>
            <button type="button" className="jb-link" disabled={signingOut} onClick={startOver}>
              {t.startOver}
            </button>
          </div>
        </section>
      </Frame>
    );
  }
  if (gate.kind === "mfa") {
    return (
      <Frame>
        <ErrorText error={signOutError} />
        {gate.step === "verify" ? (
          <MfaVerify onVerified={verified} onStartOver={startOver} />
        ) : (
          <MfaEnroll onDone={() => verified(null)} onStartOver={startOver} />
        )}
      </Frame>
    );
  }
  // Once the list has loaded the panel stays: a failed refetch is shown inside it, not instead of it.
  if (probe.data) return <Shell signOut={startOver} signOutError={signOutError} signingOut={signingOut} win={win} recoveryLeft={recoveryLeft} />;
  return (
    <Frame>
      {probe.error ? (
        <div className="jb-card">
          <ErrorText error={probe.error} />
          <button type="button" className="jb-primary" onClick={() => void probe.refetch()}>
            {t.retry}
          </button>
        </div>
      ) : (
        <p role="status">{t.loading}</p>
      )}
    </Frame>
  );
}

function Frame({ children }: { children: React.ReactNode }) {
  const { t } = usePanel();
  return (
    <div className="jb-door">
      <header className="jb-door-header">
        <span className="jb-brand">{t.appName}</span>
        <LangSwitch />
      </header>
      <main id="jb-main">{children}</main>
    </div>
  );
}

function LangSwitch() {
  const { t, lang, setLang } = usePanel();
  return (
    <label className="jb-lang">
      <span>{t.language}</span>
      <select value={lang} onChange={(e) => setLang(e.target.value === "en" ? "en" : "tr")}>
        <option value="tr">Türkçe</option>
        <option value="en">English</option>
      </select>
    </label>
  );
}

function Shell({
  signOut,
  signOutError,
  signingOut,
  win,
  recoveryLeft,
}: {
  signOut: () => void;
  signOutError: unknown;
  signingOut: boolean;
  win: Window;
  recoveryLeft: number | null;
}) {
  const { t } = usePanel();
  const [route, navigate] = useRoute(win);
  // The same query as the entrance's probe (one key, one function): a half-open session found
  // on a later refetch also ends and returns to sign-in.
  const institutions = useProbe(true);
  const items = institutions.data?.items ?? [];
  const current: Institution | undefined =
    "institutionId" in route ? items.find((i) => i.id === route.institutionId) : undefined;
  const first = items[0];

  useEffect(() => {
    if (route.name === "home" && first) navigate({ name: "institution", institutionId: first.id }, true);
  }, [route.name, first, navigate]);

  const mainRef = useRef<HTMLElement>(null);
  const go = (next: Route) => (event: React.MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(next);
    mainRef.current?.focus();
  };
  const lastInstitution = current ?? first;

  return (
    <div className="jb-shell">
      <a className="jb-skip" href="#jb-main">
        {t.skipToContent}
      </a>
      <header className="jb-top">
        <span className="jb-brand">{t.appName}</span>
        {items.length > 0 ? (
          <label className="jb-switch">
            <span>{t.institution}</span>
            <select
              value={current?.id ?? ""}
              onChange={(e) => {
                const id = e.target.value;
                if (id) navigate({ name: "institution", institutionId: id });
              }}
            >
              {current ? null : <option value="">—</option>}
              {items.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.name}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <LangSwitch />
        <button type="button" className="jb-secondary" onClick={signOut} disabled={signingOut} aria-busy={signingOut}>
          {t.signOut}
        </button>
      </header>
      <nav aria-label={t.navigation} className="jb-nav">
        <ul>
          {lastInstitution ? (
            <li>
              <a
                href={href({ name: "institution", institutionId: lastInstitution.id })}
                aria-current={route.name === "institution" ? "page" : undefined}
                onClick={go({ name: "institution", institutionId: lastInstitution.id })}
              >
                {t.overview}
              </a>
            </li>
          ) : null}
          {lastInstitution ? (
            <li>
              <a
                href={href({ name: "bots", institutionId: lastInstitution.id })}
                aria-current={route.name === "bots" ? "page" : ["bot", "sources", "document", "console"].includes(route.name) ? "true" : undefined}
                onClick={go({ name: "bots", institutionId: lastInstitution.id })}
              >
                {t.bots}
              </a>
            </li>
          ) : null}
          {lastInstitution ? (
            <li>
              <a
                href={href({ name: "widgets", institutionId: lastInstitution.id })}
                aria-current={route.name === "widgets" ? "page" : route.name === "widget" ? "true" : undefined}
                onClick={go({ name: "widgets", institutionId: lastInstitution.id })}
              >
                {t.widgets}
              </a>
            </li>
          ) : null}
          {lastInstitution ? (
            <li>
              <a
                href={href({ name: "conversations", institutionId: lastInstitution.id })}
                aria-current={route.name === "conversations" ? "page" : route.name === "conversation" ? "true" : undefined}
                onClick={go({ name: "conversations", institutionId: lastInstitution.id })}
              >
                {t.conversations}
              </a>
            </li>
          ) : null}
          {lastInstitution && lastInstitution.role !== "viewer" ? (
            <li>
              <a
                href={href({ name: "gaps", institutionId: lastInstitution.id })}
                aria-current={route.name === "gaps" ? "page" : undefined}
                onClick={go({ name: "gaps", institutionId: lastInstitution.id })}
              >
                {t.knowledgeGaps}
              </a>
            </li>
          ) : null}
          {lastInstitution?.role === "owner" ? (
            <li>
              <a
                href={href({ name: "members", institutionId: lastInstitution.id })}
                aria-current={route.name === "members" ? "page" : undefined}
                onClick={go({ name: "members", institutionId: lastInstitution.id })}
              >
                {t.members}
              </a>
            </li>
          ) : null}
          {lastInstitution?.role === "owner" ? (
            <li>
              <a
                href={href({ name: "audit", institutionId: lastInstitution.id })}
                aria-current={route.name === "audit" ? "page" : undefined}
                onClick={go({ name: "audit", institutionId: lastInstitution.id })}
              >
                {t.auditLog}
              </a>
            </li>
          ) : null}
          {lastInstitution?.role === "owner"
            ? (["domains", "apiKeys"] as const).map((name) => (
                <li key={name}>
                  <a
                    href={href({ name, institutionId: lastInstitution.id })}
                    aria-current={route.name === name ? "page" : undefined}
                    onClick={go({ name, institutionId: lastInstitution.id })}
                  >
                    {name === "domains" ? t.domains : t.apiKeys}
                  </a>
                </li>
              ))
            : null}
          {lastInstitution?.role === "owner" ? (
            <li>
              <a
                href={href({ name: "settings", institutionId: lastInstitution.id })}
                aria-current={route.name === "settings" ? "page" : undefined}
                onClick={go({ name: "settings", institutionId: lastInstitution.id })}
              >
                {t.institutionSettings}
              </a>
            </li>
          ) : null}
          <li>
            <a href={href({ name: "sessions" })} aria-current={route.name === "sessions" ? "page" : undefined} onClick={go({ name: "sessions" })}>
              {t.mySessions}
            </a>
          </li>
        </ul>
      </nav>
      <main id="jb-main" ref={mainRef} tabIndex={-1}>
        {recoveryLeft !== null ? (
          <p role="status" className="jb-warning">
            {t.recoveryLeft(recoveryLeft)}
          </p>
        ) : null}
        <ErrorText error={signOutError ?? institutions.error} />
        <Screen
          route={route}
          current={current}
          institutions={items}
          loaded={institutions.data !== undefined}
          signOut={signOut}
          navigate={(next) => {
            navigate(next);
            mainRef.current?.focus();
          }}
        />
      </main>
    </div>
  );
}

function Screen({
  route,
  current,
  institutions,
  loaded,
  signOut,
  navigate,
}: {
  route: Route;
  current: Institution | undefined;
  institutions: Institution[];
  loaded: boolean;
  signOut: () => void;
  navigate: (route: Route) => void;
}) {
  const { t } = usePanel();
  if (route.name === "sessions") return <Sessions onSignedOut={signOut} />;
  if (!loaded) return <p role="status">{t.loading}</p>;
  if (route.name === "home") return institutions.length === 0 ? <p>{t.noInstitution}</p> : <p role="status">{t.loading}</p>;
  if (route.name === "institution" && current) return <Overview key={current.id} institution={current} />;
  if (route.name === "bots" && current) return <Bots key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "widgets" && current) return <Widgets key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "widget" && current) {
    return <WidgetDetail key={`${current.id}/${route.widgetId}`} institution={current} widgetId={route.widgetId} navigate={navigate} />;
  }
  if (route.name === "members" && current) return <Members key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "audit" && current) return <Audit key={current.id} institution={current} />;
  if (route.name === "settings" && current) return <Settings key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "gaps" && current) return <Gaps key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "domains" && current) return <Domains key={current.id} institution={current} />;
  if (route.name === "apiKeys" && current) return <ApiKeys key={current.id} institution={current} />;
  if (route.name === "crawl" && current) {
    return <Crawl key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "conflicts" && current) {
    return <Conflicts key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "collections" && current) {
    return <Collections key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "conversations" && current) return <Conversations key={current.id} institution={current} navigate={navigate} />;
  if (route.name === "conversation" && current) {
    return (
      <ConversationDetail
        key={`${current.id}/${route.conversationId}`}
        institution={current}
        conversationId={route.conversationId}
        navigate={navigate}
      />
    );
  }
  if (route.name === "bot" && current) {
    return <BotDetail key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "sources" && current) {
    return <Sources key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "console" && current) {
    return <Console key={`${current.id}/${route.botId}`} institution={current} botId={route.botId} navigate={navigate} />;
  }
  if (route.name === "document" && current) {
    return (
      <DocumentDetail
        key={`${current.id}/${route.documentId}`}
        institution={current}
        botId={route.botId}
        documentId={route.documentId}
        navigate={navigate}
      />
    );
  }
  // An unknown path, or an institution the caller is not a member of: the same answer (SEC-002).
  return (
    <section>
      <h1>{t.notFound}</h1>
      <a href={href({ name: "home" })}>{t.backHome}</a>
    </section>
  );
}
