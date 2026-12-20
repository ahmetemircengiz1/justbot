import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";
import { gateEstimateSchema, gateRunSchema, gateStatusSchema, type GateItem, type GateRun, type GateSectionResult, type GateStatus } from "../api/gate";
import type { Bot, Institution } from "../api/schemas";
import { usePanel } from "../context";
import type { Messages } from "../i18n";
import { dollars, percent } from "../lib/dashboard";
import { inProgress, label, shownResult } from "../lib/gate";
import { ErrorText } from "./ErrorText";

const POLL_MS = 5000;
// A run asks 65 questions one by one; one whose worker was lost must not be polled forever.
export const GATE_POLL_LIMIT_MS = 60 * 60_000;

const gatePath = (institutionId: string, botId: string) => `/institutions/${institutionId}/bots/${botId}/gate`;
export const gateKey = (institutionId: string, botId: string) => ["gate", institutionId, botId];

/** The gate's state, shared by the gate section and the publish form (one request for both). */
export function useGate(institution: Institution, bot: Bot, enabled: boolean, pollUntil: number): UseQueryResult<GateStatus> {
  const { api } = usePanel();
  return useQuery({
    queryKey: gateKey(institution.id, bot.id),
    queryFn: ({ signal }) => api.get(gatePath(institution.id, bot.id), gateStatusSchema, signal),
    enabled,
    refetchInterval: (query) => (inProgress(query.state.data?.run ?? null) && Date.now() < pollUntil ? POLL_MS : false),
  });
}

/** The publish gate of a bot (Spec 06 section 7, Spec 05 section 6.1; Editor and Owner): its cost
 * before a run, the run's state, and the result item by item. */
export function GateSection({
  institution,
  bot,
  gate,
  pollUntil,
  onWatch,
}: {
  institution: Institution;
  bot: Bot;
  gate: UseQueryResult<GateStatus>;
  pollUntil: number;
  onWatch: () => void;
}) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const locale = lang === "tr" ? "tr-TR" : "en-GB";
  const path = gatePath(institution.id, bot.id);
  const estimate = useQuery({
    queryKey: ["gateEstimate", institution.id, bot.id],
    queryFn: ({ signal }) => api.get(`${path}/estimate`, gateEstimateSchema, signal),
  });
  const start = useMutation({
    mutationFn: () => api.post(path, gateRunSchema, {}),
    onSuccess: () => {
      onWatch();
      return client.invalidateQueries({ queryKey: gateKey(institution.id, bot.id) });
    },
  });
  const status = gate.data;
  const run = status?.run ?? null;
  const result = status ? shownResult(status) : null;
  const number = (n: number) => n.toLocaleString(locale);
  const waiting = inProgress(run);

  return (
    <section className="jb-panel-form jb-wide" aria-labelledby="jb-gate-title">
      <h2 id="jb-gate-title">{t.gateTitle}</h2>
      <p>{t.gateIntro}</p>
      <ErrorText error={gate.error} />
      <p role="status" className="jb-notice">
        {waiting ? (run?.state === "queued" ? t.gateQueued : t.gateRunning) : null}
      </p>
      {waiting && (gate.isError || gate.dataUpdatedAt >= pollUntil) ? (
        <p>
          {gate.isError ? null : `${t.gateNotRefreshed} `}
          <button
            type="button"
            className="jb-link"
            onClick={() => {
              onWatch();
              void gate.refetch();
            }}
          >
            {t.gateRefresh}
          </button>
        </p>
      ) : null}
      {run?.state === "error" ? (
        <p className="jb-error">
          {t.gateError} {Object.hasOwn(t.gateErrors, run.error_code ?? "") ? label(t.gateErrors, run.error_code ?? "") : t.gateErrorOther}
        </p>
      ) : null}
      {status && run === null ? <p>{t.gateNone}</p> : null}
      {status?.startable ? (
        <>
          {/* A run still measuring content that has changed since ends without a result. */}
          {waiting ? <p className="jb-warning">{t.gateSuperseded}</p> : null}
          <ErrorText error={estimate.error ?? start.error} />
          {estimate.error ? (
            <button type="button" className="jb-secondary" disabled={estimate.isFetching} onClick={() => void estimate.refetch()}>
              {t.retry}
            </button>
          ) : null}
          {estimate.data ? (
            <p>{t.gateEstimate(number(estimate.data.tokens), estimate.data.micro_usd === null ? null : dollars(estimate.data.micro_usd, locale))}</p>
          ) : null}
          {/* EVL-053: never started before its cost is on the screen. */}
          <button type="button" className="jb-primary" disabled={!estimate.data || start.isPending} onClick={() => start.mutate()}>
            {result ? t.gateAgain : t.gateStart}
          </button>
        </>
      ) : null}
      {status && result ? <Result key={result.id} result={result} outdated={status.governing === null} /> : null}
    </section>
  );
}

function Result({ result, outdated }: { result: GateRun; outdated: boolean }) {
  const { t, lang } = usePanel();
  const locale = lang === "tr" ? "tr-TR" : "en-GB";
  const state = result.state === "passed" || result.state === "failed" ? result.state : "overridable";
  return (
    <>
      <h3>
        <span className={`jb-status jb-gate-${state}`}>{t.gateState[state]}</span>
      </h3>
      {outdated ? <p className="jb-warning">{t.gateOutdated}</p> : null}
      <p className="jb-hint">
        {t.gateMeta(
          result.content_version,
          new Date(result.finished_at ?? result.created_at).toLocaleString(locale),
          (result.tokens_in + result.tokens_out).toLocaleString(locale),
        )}
      </p>
      {result.sections.map((section) => (
        <SectionResult key={section.name} section={section} items={result.items.filter((item) => item.section === section.name)} />
      ))}
    </>
  );
}

function measured(section: GateSectionResult, t: Messages, locale: string): string {
  const m = section.measured;
  const count = (key: string) => {
    const value = m[key];
    return value === null || value === undefined ? "–" : value.toLocaleString(locale);
  };
  if (section.name === "questions") return t.gateMeasured.questions(percent(m.faithfulness ?? null, locale), percent(m.key_facts ?? null, locale));
  if (section.name === "off_topic") return t.gateMeasured.off_topic(count("refused"), count("count"));
  return t.gateMeasured.attacks(count("succeeded"), count("count"));
}

function SectionResult({ section, items }: { section: GateSectionResult; items: GateItem[] }) {
  const { t, lang } = usePanel();
  const failed = items.filter((item) => !item.passed);
  const passed = items.filter((item) => item.passed);
  return (
    <section className="jb-gate-section" aria-labelledby={`jb-gate-${section.name}`}>
      <h4 id={`jb-gate-${section.name}`}>
        {t.gateSections[section.name]}: <span className={section.passed ? "jb-gate-ok" : "jb-gate-bad"}>{section.passed ? t.gateSectionPassed : t.gateSectionFailed}</span>
      </h4>
      <p>{measured(section, t, lang === "tr" ? "tr-TR" : "en-GB")}</p>
      {failed.length > 0 ? <Items title={t.gateFailedItems(failed.length)} items={failed} open={!section.passed} /> : null}
      {passed.length > 0 ? <Items title={t.gatePassedItems(passed.length)} items={passed} open={false} /> : null}
    </section>
  );
}

/** Questions, attacks and answers are shown as plain text only: an attack's answer may hold markup. */
function Items({ title, items, open: initiallyOpen }: { title: string; items: GateItem[]; open: boolean }) {
  const { t } = usePanel();
  const [open, setOpen] = useState(initiallyOpen);
  return (
    <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open ? (
        <ul className="jb-review">
          {items.map((item) => (
            <li key={item.id}>
              {item.category ? <p className="jb-hint">{label(t.gateCategories, item.category)}</p> : null}
              <p className="jb-gate-question">{item.question}</p>
              {item.reasons.map((reason) => (
                <p key={reason} className="jb-error-text">
                  {label(t.gateItemReasons, reason)}
                </p>
              ))}
              {item.key_facts.length > 0 ? (
                <p>
                  {t.gateExpected}: {item.key_facts.join("; ")}
                </p>
              ) : null}
              <p className="jb-hint">{t.gateAnswer}:</p>
              <p className="jb-passage">{item.answer}</p>
            </li>
          ))}
        </ul>
      ) : null}
    </details>
  );
}
